"""Unit tests for RollingHistogram merging, scaling efficiency math, and bottleneck diagnostics."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
from types import ModuleType


def _load_module(unique_name: str, file_path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(unique_name, file_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[unique_name] = mod
    spec.loader.exec_module(mod)
    return mod


REPO_ROOT = Path(__file__).resolve().parents[2]
hist_mod = _load_module(
    "rating_api_histogram",
    REPO_ROOT / "services" / "rating-api" / "app" / "histogram.py",
)
diag_mod = _load_module(
    "control_plane_diagnostics",
    REPO_ROOT / "services" / "control-plane" / "app" / "diagnostics.py",
)

NUM_BUCKETS = hist_mod.NUM_BUCKETS
RollingHistogram = hist_mod.RollingHistogram
summarize_histogram = hist_mod.summarize_histogram
ScalingComparisonTracker = diag_mod.ScalingComparisonTracker
evaluate_bottlenecks_and_failures = diag_mod.evaluate_bottlenecks_and_failures


def test_rolling_histogram_percentiles_and_multi_worker_merge() -> None:
    h1 = RollingHistogram(window_sec=30)
    h2 = RollingHistogram(window_sec=30)

    now = 1000.0
    for _ in range(90):
        h1.observe(5.0, now_mono=now)
    for _ in range(9):
        h2.observe(50.0, now_mono=now)
    h2.observe(400.0, now_mono=now)

    w1 = h1.export_window(now)
    w2 = h2.export_window(now)
    merged_counts = [
        int(w1["counts"][i]) + int(w2["counts"][i])
        for i in range(NUM_BUCKETS)
    ]
    summary = summarize_histogram(
        counts=merged_counts,
        total_count=int(w1["total_count"]) + int(w2["total_count"]),
        total_sum_ms=float(w1["total_sum_ms"]) + float(w2["total_sum_ms"]),
        max_ms=max(float(w1["max_ms"]), float(w2["max_ms"])),
    )

    assert summary["count"] == 100
    assert 4.5 <= summary["p50_ms"] <= 6.0
    assert 40.0 <= summary["p95_ms"] <= 60.0
    assert summary["max_ms"] == 400.0

    expired = h1.summary(now_mono=now + 45.0)
    assert expired["count"] == 0
    assert expired["p99_ms"] == 0.0


def test_scaling_comparison_math_and_warnings() -> None:
    tracker = ScalingComparisonTracker(warmup_sec=0, window_sec=2)
    for _ in range(2):
        tracker.on_tick(
            {
                "healthy_instances": 1,
                "target_rps": 500.0,
                "actual_dispatched_rps": 500.0,
                "successful_rps": 250.0,
                "failed_rps": 250.0,
                "error_percentage": 50.0,
                "p50_latency_ms": 100.0,
                "p95_latency_ms": 400.0,
                "p99_latency_ms": 800.0,
                "total_app_cpu_cores": 0.5,
                "per_instance_cpu_cores": 0.5,
                "total_app_memory_mib": 90.0,
                "per_instance_memory_mib": 90.0,
                "database_cpu_pct": 25.0,
                "database_connections": 20,
                "database_inserts_per_sec": 250.0,
                "host_cpu_utilization_pct": 30.0,
            }
        )

    tracker.begin_scaling_event(
        action="SCALE_OUT", instance_id="api-2", expected_healthy_count=2
    )
    after_frame = {
        "healthy_instances": 2,
        "target_rps": 500.0,
        "actual_dispatched_rps": 500.0,
        "successful_rps": 480.0,
        "failed_rps": 20.0,
        "error_percentage": 4.0,
        "p50_latency_ms": 25.0,
        "p95_latency_ms": 80.0,
        "p99_latency_ms": 150.0,
        "total_app_cpu_cores": 0.9,
        "per_instance_cpu_cores": 0.45,
        "total_app_memory_mib": 180.0,
        "per_instance_memory_mib": 90.0,
        "database_cpu_pct": 42.0,
        "database_connections": 40,
        "database_inserts_per_sec": 480.0,
        "host_cpu_utilization_pct": 52.0,
    }
    tracker.on_tick(after_frame)  # WAITING_FOR_HEALTH -> WARMING_UP
    tracker.on_tick(after_frame)  # WARMING_UP -> COLLECTING_AFTER
    tracker.on_tick(after_frame)  # after frame 1
    tracker.on_tick(after_frame)  # after frame 2 -> finalize

    snap = tracker.snapshot()
    latest = snap["latest"]
    assert latest is not None
    calc = latest["calculations"]
    assert calc["throughput_improvement_pct"] == 92.0
    assert calc["p95_latency_improvement_pct"] == 80.0
    assert calc["scaling_efficiency_pct"] == 96.0


def test_bottleneck_detector_identifies_cpu_and_db_outage() -> None:
    res_cpu = evaluate_bottlenecks_and_failures(
        host={
            "logical_cpus": 8,
            "host_cpu_utilization_pct": 35.0,
            "host_memory_utilization_pct": 40.0,
        },
        load={"status": "RUNNING", "actual_dispatched_rps": 600.0, "failed_rps": 0.0},
        haproxy={"active_backends": 1},
        instances=[
            {
                "instance_id": "api-1",
                "running": True,
                "ready": True,
                "allocated_cpu_cores": 0.5,
                "raw_cpu_cores": 0.49,
                "cpu_quota_utilization_pct": 98.0,
                "throttled_periods_delta": 8,
                "throttled_time_ms_delta": 320.0,
                "memory_utilization_pct": 35.0,
                "app_metrics": {
                    "event_loop_lag_ms": 40.0,
                    "db_pool": {"total_pool_max": 20, "in_use": 4, "waiting": 0},
                },
            }
        ],
        database={
            "available": True,
            "container": {"cpu_quota_utilization_pct": 18.0},
            "latencies": {"avg_insert_latency_ms": 3.0},
            "connections": {"active": 4, "idle": 2, "max_connections": 150},
        },
    )
    assert res_cpu["hypothesis"]["constrained_by"] == "Application CPU"
    codes = {a["code"] for a in res_cpu["anomalies"]}
    assert "CPU_SATURATION" in codes and "CPU_THROTTLING" in codes

    res_db_down = evaluate_bottlenecks_and_failures(
        host={},
        load={"status": "RUNNING", "actual_dispatched_rps": 50.0},
        haproxy={"active_backends": 0},
        instances=[],
        database={"available": False, "reason": "ConnectionRefusedError"},
    )
    assert "Database availability" in res_db_down["hypothesis"]["constrained_by"]
