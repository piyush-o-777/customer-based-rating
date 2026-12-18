"""Per-worker and multi-worker aggregated telemetry for FastAPI Rating instances."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
from pathlib import Path
import time
from typing import Any

from .config import settings
from .histogram import NUM_BUCKETS, RollingHistogram, summarize_histogram
from .logging_utils import SampledLogBuffer


class WorkerMetrics:
    """Tracks exact counters, rolling latency histograms, and event loop lag for one worker PID."""

    def __init__(self) -> None:
        self.pid = os.getpid()
        self.started_mono = time.monotonic()
        self.started_epoch = time.time()

        self.active_requests = 0
        self.total_incoming = 0
        self.total_completed = 0
        self.total_success = 0  # 2xx (201 CREATED + 200 EXISTING)
        self.total_created = 0
        self.total_idempotent_replays = 0
        self.total_conflicts = 0
        self.total_validation_errors = 0
        self.total_failed = 0  # 5xx / DB failures / timeouts
        self.status_2xx = 0
        self.status_4xx = 0
        self.status_5xx = 0

        self.request_latency = RollingHistogram(window_sec=settings.rolling_window_sec)
        self.db_acquire_latency = RollingHistogram(window_sec=settings.rolling_window_sec)
        self.db_insert_latency = RollingHistogram(window_sec=settings.rolling_window_sec)

        self.event_loop_lag_ms: float = 0.0
        self.max_event_loop_lag_ms_window: float = 0.0

        self.cpu_burn_ms: float = settings.initial_cpu_burn_ms
        self.draining: bool = False
        self.logs = SampledLogBuffer(
            instance_id=settings.instance_id,
            max_entries=150,
            sample_rate=settings.log_sample_rate,
        )

        self._pool_stats_fn: Any = None
        self._bg_tasks: list[asyncio.Task[None]] = []

    def bind_pool_stats(self, fn: Any) -> None:
        self._pool_stats_fn = fn

    def start_background_tasks(self) -> None:
        Path(settings.metrics_dir).mkdir(parents=True, exist_ok=True)
        self._bg_tasks = [
            asyncio.create_task(self._measure_event_loop_lag()),
            asyncio.create_task(self._publish_worker_snapshot_loop()),
        ]

    async def stop_background_tasks(self) -> None:
        for task in self._bg_tasks:
            task.cancel()
        for task in self._bg_tasks:
            try:
                await task
            except asyncio.CancelledError:
                pass
        worker_file = Path(settings.metrics_dir) / f"worker_{self.pid}.json"
        try:
            worker_file.unlink(missing_ok=True)
        except OSError:
            pass

    async def _measure_event_loop_lag(self) -> None:
        interval = 0.1
        decay = 0.92
        while True:
            t0 = time.monotonic()
            await asyncio.sleep(interval)
            elapsed = time.monotonic() - t0
            lag_ms = max(0.0, (elapsed - interval) * 1000.0)
            self.event_loop_lag_ms = round(lag_ms, 2)
            self.max_event_loop_lag_ms_window = round(
                max(lag_ms, self.max_event_loop_lag_ms_window * decay), 2
            )

    def _sync_runtime_config(self) -> None:
        cfg_file = Path(settings.metrics_dir) / "runtime_config.json"
        if not cfg_file.exists():
            return
        try:
            data = json.loads(cfg_file.read_text(encoding="utf-8"))
            self.cpu_burn_ms = max(0.0, float(data.get("cpu_burn_ms", self.cpu_burn_ms)))
            self.draining = bool(data.get("draining", self.draining))
            if "log_sample_rate" in data:
                self.logs.sample_rate = min(1.0, max(0.0, float(data["log_sample_rate"])))
        except (OSError, ValueError, json.JSONDecodeError):
            pass

    def write_runtime_config(
        self,
        *,
        cpu_burn_ms: float | None = None,
        draining: bool | None = None,
        log_sample_rate: float | None = None,
    ) -> dict[str, Any]:
        Path(settings.metrics_dir).mkdir(parents=True, exist_ok=True)
        if cpu_burn_ms is not None:
            self.cpu_burn_ms = max(0.0, min(2000.0, cpu_burn_ms))
        if draining is not None:
            self.draining = draining
        if log_sample_rate is not None:
            self.logs.sample_rate = min(1.0, max(0.0, log_sample_rate))

        payload = {
            "cpu_burn_ms": self.cpu_burn_ms,
            "draining": self.draining,
            "log_sample_rate": self.logs.sample_rate,
            "updated_at": time.time(),
        }
        cfg_path = Path(settings.metrics_dir) / "runtime_config.json"
        tmp_path = Path(settings.metrics_dir) / f"runtime_config.{self.pid}.tmp"
        tmp_path.write_text(json.dumps(payload), encoding="utf-8")
        os.replace(tmp_path, cfg_path)
        return payload

    def build_local_snapshot(self) -> dict[str, Any]:
        now_mono = time.monotonic()
        pool_info = (
            self._pool_stats_fn()
            if self._pool_stats_fn is not None
            else {
                "pool_min": settings.db_pool_min_size,
                "pool_max": settings.db_pool_max_size,
                "pool_size": 0,
                "in_use": 0,
                "available": 0,
                "waiting": 0,
                "ready": False,
            }
        )
        return {
            "pid": self.pid,
            "updated_epoch": time.time(),
            "uptime_sec": round(now_mono - self.started_mono, 2),
            "active_requests": self.active_requests,
            "total_incoming": self.total_incoming,
            "total_completed": self.total_completed,
            "total_success": self.total_success,
            "total_created": self.total_created,
            "total_idempotent_replays": self.total_idempotent_replays,
            "total_conflicts": self.total_conflicts,
            "total_validation_errors": self.total_validation_errors,
            "total_failed": self.total_failed,
            "status_2xx": self.status_2xx,
            "status_4xx": self.status_4xx,
            "status_5xx": self.status_5xx,
            "event_loop_lag_ms": self.event_loop_lag_ms,
            "max_event_loop_lag_ms": self.max_event_loop_lag_ms_window,
            "cpu_burn_ms": self.cpu_burn_ms,
            "draining": self.draining,
            "log_sample_rate": self.logs.sample_rate,
            "pool": pool_info,
            "req_hist": self.request_latency.export_window(now_mono),
            "acq_hist": self.db_acquire_latency.export_window(now_mono),
            "ins_hist": self.db_insert_latency.export_window(now_mono),
            "recent_logs": self.logs.recent(60),
        }

    async def _publish_worker_snapshot_loop(self) -> None:
        metrics_path = Path(settings.metrics_dir)
        while True:
            self._sync_runtime_config()
            snap = self.build_local_snapshot()
            tmp = metrics_path / f"worker_{self.pid}.tmp"
            dst = metrics_path / f"worker_{self.pid}.json"
            try:
                tmp.write_text(json.dumps(snap, separators=(",", ":")), encoding="utf-8")
                os.replace(tmp, dst)
            except OSError:
                pass
            await asyncio.sleep(0.5)

    def execute_optional_cpu_burn(self, seed_text: str) -> float:
        """Optional bounded CPU-intensive SHA-256 workload when enabled for CPU experiments."""
        if self.cpu_burn_ms <= 0.0:
            return 0.0
        t0 = time.perf_counter()
        deadline = t0 + (self.cpu_burn_ms / 1000.0)
        digest = seed_text.encode("utf-8")
        while time.perf_counter() < deadline:
            for _ in range(150):
                digest = hashlib.sha256(digest).digest()
        return (time.perf_counter() - t0) * 1000.0

    def aggregate_all_workers(self) -> dict[str, Any]:
        """Aggregate metrics across all live Uvicorn worker processes in this container."""
        self._sync_runtime_config()
        now_epoch = time.time()
        snapshots: list[dict[str, Any]] = []
        metrics_path = Path(settings.metrics_dir)

        if metrics_path.exists():
            for fp in metrics_path.glob("worker_*.json"):
                try:
                    pid_str = fp.stem.split("_", 1)[1]
                    pid = int(pid_str)
                    if pid == self.pid:
                        continue
                    data = json.loads(fp.read_text(encoding="utf-8"))
                    if now_epoch - float(data.get("updated_epoch", 0.0)) <= 5.0:
                        snapshots.append(data)
                except (OSError, ValueError, IndexError, json.JSONDecodeError):
                    continue

        snapshots.append(self.build_local_snapshot())

        def merge_hist(key: str) -> dict[str, float]:
            counts = [0] * NUM_BUCKETS
            tot_cnt = 0
            tot_sum = 0.0
            mx = 0.0
            for s in snapshots:
                h = s.get(key) or {}
                c_list = h.get("counts") or []
                for idx, val in enumerate(c_list):
                    if idx < NUM_BUCKETS and val:
                        counts[idx] += int(val)
                tot_cnt += int(h.get("total_count", 0))
                tot_sum += float(h.get("total_sum_ms", 0.0))
                mx = max(mx, float(h.get("max_ms", 0.0)))
            return summarize_histogram(
                counts=counts,
                total_count=tot_cnt,
                total_sum_ms=tot_sum,
                max_ms=mx,
            )

        pool_min = sum(int(s["pool"]["pool_min"]) for s in snapshots)
        pool_max = sum(int(s["pool"]["pool_max"]) for s in snapshots)
        pool_size = sum(int(s["pool"]["pool_size"]) for s in snapshots)
        pool_in_use = sum(int(s["pool"]["in_use"]) for s in snapshots)
        pool_avail = sum(int(s["pool"]["available"]) for s in snapshots)
        pool_waiting = sum(int(s["pool"]["waiting"]) for s in snapshots)
        pool_ready = all(bool(s["pool"]["ready"]) for s in snapshots)

        return {
            "instance_id": settings.instance_id,
            "worker_count_configured": settings.uvicorn_workers,
            "worker_count_reporting": len(snapshots),
            "uptime_sec": max(float(s["uptime_sec"]) for s in snapshots),
            "draining": any(bool(s["draining"]) for s in snapshots),
            "experimental_cpu_burn_ms": max(float(s["cpu_burn_ms"]) for s in snapshots),
            "experimental_cpu_workload_enabled": any(
                float(s["cpu_burn_ms"]) > 0.0 for s in snapshots
            ),
            "log_sample_rate": self.logs.sample_rate,
            "active_requests": sum(int(s["active_requests"]) for s in snapshots),
            "total_incoming": sum(int(s["total_incoming"]) for s in snapshots),
            "total_completed": sum(int(s["total_completed"]) for s in snapshots),
            "total_success": sum(int(s["total_success"]) for s in snapshots),
            "total_created": sum(int(s["total_created"]) for s in snapshots),
            "total_idempotent_replays": sum(
                int(s["total_idempotent_replays"]) for s in snapshots
            ),
            "total_conflicts": sum(int(s["total_conflicts"]) for s in snapshots),
            "total_validation_errors": sum(
                int(s["total_validation_errors"]) for s in snapshots
            ),
            "total_failed": sum(int(s["total_failed"]) for s in snapshots),
            "status_2xx": sum(int(s["status_2xx"]) for s in snapshots),
            "status_4xx": sum(int(s["status_4xx"]) for s in snapshots),
            "status_5xx": sum(int(s["status_5xx"]) for s in snapshots),
            "response_latency": merge_hist("req_hist"),
            "db_acquire_latency": merge_hist("acq_hist"),
            "db_insert_latency": merge_hist("ins_hist"),
            "db_pool": {
                "ready": pool_ready,
                "per_worker_min": settings.db_pool_min_size,
                "per_worker_max": settings.db_pool_max_size,
                "total_pool_min": pool_min,
                "total_pool_max": pool_max,
                "pool_size": pool_size,
                "in_use": pool_in_use,
                "available": pool_avail,
                "waiting": pool_waiting,
                "acquire_timeout_sec": settings.db_pool_acquire_timeout_sec,
                "statement_timeout_ms": settings.db_statement_timeout_ms,
            },
            "event_loop_lag_ms": round(
                max(float(s["event_loop_lag_ms"]) for s in snapshots), 2
            ),
            "max_event_loop_lag_ms": round(
                max(float(s["max_event_loop_lag_ms"]) for s in snapshots), 2
            ),
            "configuration": {
                "instance_id": settings.instance_id,
                "uvicorn_workers": settings.uvicorn_workers,
                "db_pool_min_size": settings.db_pool_min_size,
                "db_pool_max_size": settings.db_pool_max_size,
                "db_pool_acquire_timeout_sec": settings.db_pool_acquire_timeout_sec,
                "db_statement_timeout_ms": settings.db_statement_timeout_ms,
                "rolling_window_sec": settings.rolling_window_sec,
            },
        }

    def aggregate_recent_logs(self, limit: int = 100) -> list[dict[str, Any]]:
        now_epoch = time.time()
        all_logs: list[dict[str, Any]] = list(self.logs.recent(limit))
        metrics_path = Path(settings.metrics_dir)
        if metrics_path.exists():
            for fp in metrics_path.glob("worker_*.json"):
                try:
                    pid = int(fp.stem.split("_", 1)[1])
                    if pid == self.pid:
                        continue
                    data = json.loads(fp.read_text(encoding="utf-8"))
                    if now_epoch - float(data.get("updated_epoch", 0.0)) <= 10.0:
                        all_logs.extend(data.get("recent_logs", []))
                except (OSError, ValueError, IndexError, json.JSONDecodeError):
                    continue
        all_logs.sort(key=lambda entry: str(entry.get("timestamp", "")))
        return all_logs[-limit:]


worker_metrics = WorkerMetrics()
