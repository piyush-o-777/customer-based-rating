"""Deterministic bottleneck hypothesis detector, before/after scaling comparison, and guided learning engine."""

from __future__ import annotations

from collections import deque
from datetime import datetime, timezone
import time
from typing import Any
import uuid


def evaluate_bottlenecks_and_failures(
    *,
    host: dict[str, Any],
    load: dict[str, Any],
    haproxy: dict[str, Any],
    instances: list[dict[str, Any]],
    database: dict[str, Any],
) -> dict[str, Any]:
    """Produce deterministic, evidence-backed bottleneck hypotheses and failure alerts."""
    anomalies: list[dict[str, Any]] = []
    running_apis = [i for i in instances if i.get("running")]
    healthy_apis = [i for i in running_apis if i.get("ready")]

    # 1. Container crashes / OOM kills
    for inst in instances:
        iid = inst["instance_id"]
        if inst.get("oom_killed"):
            anomalies.append(
                {
                    "code": "OOM_KILLED",
                    "severity": "critical",
                    "component": iid,
                    "message": f"{iid} was terminated by the Linux kernel OOM killer (memory limit {inst.get('allocated_memory_mib')} MiB exceeded).",
                }
            )
        elif not inst.get("running") and int(inst.get("exit_code") or 0) != 0:
            anomalies.append(
                {
                    "code": "CONTAINER_CRASH",
                    "severity": "critical",
                    "component": iid,
                    "message": f"{iid} exited abnormally with exit_code={inst.get('exit_code')}.",
                }
            )

    # 2. Database availability
    db_online = bool(database.get("available", False))
    if not db_online:
        anomalies.append(
            {
                "code": "DATABASE_UNAVAILABLE",
                "severity": "critical",
                "component": "postgres",
                "message": f"PostgreSQL is unreachable ({database.get('reason', 'connection refused')}). API readiness probes return HTTP 503.",
            }
        )

    # 3. CPU saturation, CFS throttling, Memory pressure, Event loop lag, Pool exhaustion per API instance
    max_api_cpu_quota = 0.0
    total_throttled_delta = 0
    max_api_mem_pct = 0.0
    total_pool_waiting = 0
    max_pool_util_pct = 0.0
    max_loop_lag_ms = 0.0

    for inst in running_apis:
        iid = inst["instance_id"]
        cpu_q = float(inst.get("cpu_quota_utilization_pct") or 0.0)
        thr_d = int(inst.get("throttled_periods_delta") or 0)
        mem_p = float(inst.get("memory_utilization_pct") or 0.0)
        app_m = inst.get("app_metrics") or {}
        loop_lag = float(app_m.get("event_loop_lag_ms") or 0.0)
        pool = app_m.get("db_pool") or {}
        p_max = max(1, int(pool.get("total_pool_max") or 20))
        p_in_use = int(pool.get("in_use") or 0)
        p_wait = int(pool.get("waiting") or 0)
        p_util = (p_in_use / p_max) * 100.0

        max_api_cpu_quota = max(max_api_cpu_quota, cpu_q)
        total_throttled_delta += thr_d
        max_api_mem_pct = max(max_api_mem_pct, mem_p)
        total_pool_waiting += p_wait
        max_pool_util_pct = max(max_pool_util_pct, p_util)
        max_loop_lag_ms = max(max_loop_lag_ms, loop_lag)

        if cpu_q >= 85.0:
            anomalies.append(
                {
                    "code": "CPU_SATURATION",
                    "severity": "warning" if cpu_q < 95.0 else "critical",
                    "component": iid,
                    "message": f"{iid} is consuming {cpu_q:.1f}% of its {inst.get('allocated_cpu_cores')} vCPU quota ({inst.get('raw_cpu_cores')} raw cores).",
                }
            )
        if thr_d > 0:
            anomalies.append(
                {
                    "code": "CPU_THROTTLING",
                    "severity": "warning",
                    "component": iid,
                    "message": f"{iid} experienced {thr_d} Linux CFS throttled periods ({inst.get('throttled_time_ms_delta')} ms paused) in the last second.",
                }
            )
        if mem_p >= 85.0:
            anomalies.append(
                {
                    "code": "MEMORY_PRESSURE",
                    "severity": "warning" if mem_p < 95.0 else "critical",
                    "component": iid,
                    "message": f"{iid} memory usage is at {mem_p:.1f}% ({inst.get('memory_usage_mib')} / {inst.get('allocated_memory_mib')} MiB).",
                }
            )
        if p_wait > 0 or p_util >= 90.0:
            anomalies.append(
                {
                    "code": "DB_POOL_EXHAUSTION",
                    "severity": "critical" if p_wait > 0 else "warning",
                    "component": iid,
                    "message": f"{iid} asyncpg pool is {p_util:.0f}% utilized ({p_in_use}/{p_max} in use, {p_wait} requests waiting).",
                }
            )
        if loop_lag >= 25.0:
            anomalies.append(
                {
                    "code": "EVENT_LOOP_DELAY",
                    "severity": "warning" if loop_lag < 100.0 else "critical",
                    "component": iid,
                    "message": f"{iid} asyncio event loop lag reached {loop_lag:.1f} ms.",
                }
            )

    # 4. HTTP 502 / 503 / 504 / Timeouts / Generator saturation
    failed_rps = float(load.get("failed_rps") or 0.0)
    dropped_rps = float(load.get("dropped_scheduled_rps") or 0.0)
    gen_cpu = float(load.get("generator_cpu_pct") or 0.0)
    sched_lag = float(load.get("scheduler_lag_ms") or 0.0)
    pool_util_gen = float(load.get("connection_pool_utilization_pct") or 0.0)
    http_5xx = int(load.get("http_5xx") or 0)
    timeouts = int(load.get("total_timeouts") or 0)

    if failed_rps > 0:
        anomalies.append(
            {
                "code": "ELEVATED_ERROR_RATE",
                "severity": "critical",
                "component": "haproxy/api",
                "message": f"Active request failures at {failed_rps:.1f} req/s (cumulative 5xx={http_5xx}, timeouts={timeouts}).",
            }
        )
    if dropped_rps > 0 or gen_cpu >= 85.0 or sched_lag >= 25.0:
        anomalies.append(
            {
                "code": "LOAD_GENERATOR_SATURATION",
                "severity": "warning",
                "component": "load-generator",
                "message": (
                    f"Load generator dropping {dropped_rps:.1f} scheduled req/s "
                    f"(in-flight pool {pool_util_gen:.0f}%, generator CPU {gen_cpu:.1f}%, scheduler lag {sched_lag:.1f} ms)."
                ),
            }
        )

    # 5. Database CPU & slow inserts & Host CPU
    pg_cpu = float(((database.get("container") or {}).get("cpu_quota_utilization_pct")) or 0.0)
    db_ins_ms = float(((database.get("latencies") or {}).get("avg_insert_latency_ms")) or 0.0)
    db_conns = database.get("connections") or {}
    db_total_conns = int(db_conns.get("active") or 0) + int(db_conns.get("idle") or 0)
    db_max_conns = max(1, int(db_conns.get("max_connections") or 100))
    db_conn_pct = (db_total_conns / db_max_conns) * 100.0

    if db_online and db_ins_ms >= 30.0:
        anomalies.append(
            {
                "code": "SLOW_DATABASE_WRITES",
                "severity": "warning",
                "component": "postgres",
                "message": f"Average PostgreSQL transaction commit latency is elevated at {db_ins_ms:.1f} ms.",
            }
        )

    host_cpu = float(host.get("host_cpu_utilization_pct") or 0.0)
    host_mem = float(host.get("host_memory_utilization_pct") or 0.0)
    if host_cpu >= 85.0 or host_mem >= 90.0:
        anomalies.append(
            {
                "code": "HOST_RESOURCE_SATURATION",
                "severity": "critical",
                "component": "docker-host",
                "message": f"Docker host VM is saturated (Host CPU={host_cpu:.1f}%, Host RAM={host_mem:.1f}%).",
            }
        )

    # Determine Primary Evidence-Based Bottleneck Hypothesis (Section 18)
    load_status = str(load.get("status", "IDLE"))
    dispatched_rps = float(load.get("actual_dispatched_rps") or 0.0)

    if not db_online:
        hypothesis = {
            "constrained_by": "Database availability (PostgreSQL offline)",
            "confidence": "HIGH",
            "evidence": [
                f"PostgreSQL connection status is OFFLINE ({database.get('reason')}).",
                f"Healthy ready API instances: {len(healthy_apis)} / {len(instances)}.",
            ],
            "explanation": "Every rating write requires an ACID commit before returning HTTP 201. With PostgreSQL unavailable, readiness probes fail and HAProxy returns HTTP 503.",
        }
    elif len(healthy_apis) == 0:
        hypothesis = {
            "constrained_by": "Application availability (0 healthy replicas)",
            "confidence": "HIGH",
            "evidence": [
                f"0 of {len(instances)} FastAPI containers are currently passing /health/ready.",
                f"HAProxy active UP backends: {haproxy.get('active_backends', 0)}.",
            ],
            "explanation": "No healthy backend servers are registered in HAProxy, causing immediate HTTP 503 Service Unavailable responses.",
        }
    elif load_status != "RUNNING" or dispatched_rps < 1.0:
        hypothesis = {
            "constrained_by": "Insufficient evidence (system idle / no active load)",
            "confidence": "N/A",
            "evidence": [
                f"Load generator is {load_status} (dispatched {dispatched_rps:.1f} RPS).",
                f"{len(healthy_apis)} healthy API instance(s) online; max API CPU quota usage is {max_api_cpu_quota:.1f}%.",
            ],
            "explanation": "Start traffic generation and increase RPS until latency climbs or a resource exceeds 75-85% utilization to identify the active system bottleneck.",
        }
    elif host_cpu >= 85.0:
        hypothesis = {
            "constrained_by": "Host CPU",
            "confidence": "HIGH",
            "evidence": [
                f"Docker host logical CPU utilization is {host_cpu:.1f}% across {host.get('logical_cpus')} logical cores.",
                f"Sum of allocated API CPU quotas: {host.get('sum_app_cpu_quotas')} vCPU.",
            ],
            "explanation": "The underlying Docker Linux VM / physical machine CPUs are saturated. Launching more containers on this same host will compete for CPU time slices rather than adding true hardware capacity.",
        }
    elif max_api_cpu_quota >= 80.0 or total_throttled_delta > 2:
        hypothesis = {
            "constrained_by": "Application CPU",
            "confidence": "HIGH",
            "evidence": [
                f"Peak API container CPU quota utilization is {max_api_cpu_quota:.1f}%.",
                f"Linux CFS CPU throttled periods/sec across replicas: {total_throttled_delta}.",
                f"Peak asyncio event loop lag: {max_loop_lag_ms:.1f} ms.",
            ],
            "explanation": "FastAPI/Uvicorn workers are hitting their Docker vCPU quota ceiling, causing CFS throttling and queuing in-flight requests. Horizontal scale-out (launching another API replica) will relieve this bottleneck if host CPU and PostgreSQL have headroom.",
        }
    elif total_pool_waiting > 0 or max_pool_util_pct >= 88.0 or db_conn_pct >= 85.0:
        hypothesis = {
            "constrained_by": "Database connections",
            "confidence": "HIGH",
            "evidence": [
                f"Peak API asyncpg pool utilization: {max_pool_util_pct:.1f}% ({total_pool_waiting} coroutines waiting for a connection).",
                f"PostgreSQL server connections: {db_total_conns}/{db_max_conns} ({db_conn_pct:.1f}%).",
            ],
            "explanation": "Requests are queuing inside the application waiting to acquire a database connection from asyncpg, or approaching PostgreSQL max_connections.",
        }
    elif pg_cpu >= 75.0 or (db_ins_ms >= 25.0 and max_api_cpu_quota < 70.0):
        hypothesis = {
            "constrained_by": "Database CPU / Write I/O",
            "confidence": "MEDIUM" if pg_cpu < 75.0 else "HIGH",
            "evidence": [
                f"PostgreSQL container CPU utilization: {pg_cpu:.1f}%.",
                f"Average synchronous transaction insert+commit latency: {db_ins_ms:.2f} ms.",
                f"PostgreSQL commits/sec: {((database.get('transactions') or {}).get('commits_per_sec', 0))}.",
            ],
            "explanation": "Each POST commits an individual WAL transaction and updates unique + agent_id B-tree indexes. Adding stateless API replicas cannot bypass a single-primary database write bottleneck.",
        }
    elif max_api_mem_pct >= 85.0:
        hypothesis = {
            "constrained_by": "Application memory",
            "confidence": "HIGH",
            "evidence": [
                f"Peak API container memory utilization is {max_api_mem_pct:.1f}% with swap disabled.",
            ],
            "explanation": "Container working-set memory is approaching its hard cgroup limit; exceeding 100% triggers an immediate kernel OOM kill (SIGKILL, exit code 137).",
        }
    elif gen_cpu >= 85.0 or (dropped_rps > 0 and max_api_cpu_quota < 60.0 and db_ins_ms < 15.0):
        hypothesis = {
            "constrained_by": "Load generator capacity",
            "confidence": "HIGH",
            "evidence": [
                f"Load generator CPU: {gen_cpu:.1f}%, scheduler lag: {sched_lag:.1f} ms.",
                f"Dropped scheduled requests/sec: {dropped_rps:.1f} (concurrency pool {pool_util_gen:.1f}% used).",
            ],
            "explanation": "The client load generator or its configured max_concurrency limit is saturating before the backend service. Increase max_concurrency if latency is high, or note client CPU saturation.",
        }
    else:
        p95 = float(((load.get("latency") or {}).get("p95_ms")) or 0.0)
        err_pct = float(load.get("error_percentage") or 0.0)
        hypothesis = {
            "constrained_by": "Insufficient evidence (operating within capacity)",
            "confidence": "LOW",
            "evidence": [
                f"Dispatched {dispatched_rps:.1f} RPS with {err_pct:.2f}% error rate and P95={p95:.1f} ms.",
                f"Peak API CPU quota={max_api_cpu_quota:.1f}%, Pool utilization={max_pool_util_pct:.1f}%, Host CPU={host_cpu:.1f}%.",
            ],
            "explanation": "All measured tiers currently have sufficient headroom at this offered load. Increase target RPS to discover the first saturation boundary.",
        }

    return {
        "hypothesis": hypothesis,
        "anomalies": anomalies,
    }


def _avg_frames(frames: list[dict[str, Any]]) -> dict[str, float]:
    if not frames:
        return {}
    n = len(frames)

    def mean(key: str) -> float:
        return round(sum(float(f.get(key, 0.0)) for f in frames) / n, 2)

    return {
        "sample_seconds": n,
        "healthy_instances": round(mean("healthy_instances"), 1),
        "target_rps": mean("target_rps"),
        "actual_dispatched_rps": mean("actual_dispatched_rps"),
        "successful_rps": mean("successful_rps"),
        "failed_rps": mean("failed_rps"),
        "error_percentage": mean("error_percentage"),
        "p50_latency_ms": mean("p50_latency_ms"),
        "p95_latency_ms": mean("p95_latency_ms"),
        "p99_latency_ms": mean("p99_latency_ms"),
        "total_app_cpu_cores": round(
            sum(float(f.get("total_app_cpu_cores", 0.0)) for f in frames) / n, 3
        ),
        "per_instance_cpu_cores": round(
            sum(float(f.get("per_instance_cpu_cores", 0.0)) for f in frames) / n, 3
        ),
        "total_app_memory_mib": mean("total_app_memory_mib"),
        "per_instance_memory_mib": mean("per_instance_memory_mib"),
        "database_cpu_pct": mean("database_cpu_pct"),
        "database_connections": round(mean("database_connections"), 1),
        "database_inserts_per_sec": mean("database_inserts_per_sec"),
        "host_cpu_utilization_pct": mean("host_cpu_utilization_pct"),
    }


class ScalingComparisonTracker:
    """Captures stable pre-scaling baseline and post-warmup measurement windows automatically."""

    def __init__(self, warmup_sec: int = 6, window_sec: int = 8) -> None:
        self.warmup_sec = warmup_sec
        self.window_sec = window_sec
        self._recent_frames: deque[dict[str, Any]] = deque(maxlen=15)
        self._active_capture: dict[str, Any] | None = None
        self._completed_comparisons: deque[dict[str, Any]] = deque(maxlen=10)

    def extract_frame(
        self,
        *,
        host: dict[str, Any],
        load: dict[str, Any],
        instances: list[dict[str, Any]],
        database: dict[str, Any],
    ) -> dict[str, Any]:
        running = [i for i in instances if i.get("running")]
        healthy = [i for i in running if i.get("ready")]
        total_cpu = sum(float(i.get("raw_cpu_cores") or 0.0) for i in running)
        total_mem = sum(float(i.get("memory_usage_mib") or 0.0) for i in running)
        cnt = max(1, len(running))
        lat = load.get("latency") or {}
        db_conns = database.get("connections") or {}
        return {
            "mono": time.monotonic(),
            "healthy_instances": len(healthy),
            "target_rps": float(load.get("configured_target_rps") or 0.0),
            "actual_dispatched_rps": float(load.get("actual_dispatched_rps") or 0.0),
            "successful_rps": float(load.get("successful_rps") or 0.0),
            "failed_rps": float(load.get("failed_rps") or 0.0),
            "error_percentage": float(load.get("error_percentage") or 0.0),
            "p50_latency_ms": float(lat.get("p50_ms") or 0.0),
            "p95_latency_ms": float(lat.get("p95_ms") or 0.0),
            "p99_latency_ms": float(lat.get("p99_ms") or 0.0),
            "total_app_cpu_cores": total_cpu,
            "per_instance_cpu_cores": total_cpu / cnt,
            "total_app_memory_mib": total_mem,
            "per_instance_memory_mib": total_mem / cnt,
            "database_cpu_pct": float(
                ((database.get("container") or {}).get("cpu_quota_utilization_pct")) or 0.0
            ),
            "database_connections": int(db_conns.get("active") or 0) + int(db_conns.get("idle") or 0),
            "database_inserts_per_sec": float(database.get("records_inserted_per_sec") or 0.0),
            "host_cpu_utilization_pct": float(host.get("host_cpu_utilization_pct") or 0.0),
        }

    def begin_scaling_event(
        self, *, action: str, instance_id: str, expected_healthy_count: int
    ) -> None:
        baseline_frames = list(self._recent_frames)[-self.window_sec :]
        if not baseline_frames:
            return
        self._active_capture = {
            "id": str(uuid.uuid4())[:8],
            "action": action,
            "instance_id": instance_id,
            "started_at": datetime.now(timezone.utc).isoformat(),
            "started_mono": time.monotonic(),
            "expected_healthy_count": max(0, expected_healthy_count),
            "phase": "WAITING_FOR_HEALTH",
            "ready_since_mono": None,
            "before": _avg_frames(baseline_frames),
            "after_frames": [],
        }

    def on_tick(self, frame: dict[str, Any]) -> None:
        self._recent_frames.append(frame)
        cap = self._active_capture
        if cap is None:
            return

        now = time.monotonic()
        phase = cap["phase"]
        if phase == "WAITING_FOR_HEALTH":
            if (
                int(frame["healthy_instances"]) == cap["expected_healthy_count"]
                or (now - cap["started_mono"]) >= 12.0
            ):
                cap["phase"] = "WARMING_UP"
                cap["ready_since_mono"] = now
        elif phase == "WARMING_UP":
            if (now - float(cap["ready_since_mono"])) >= self.warmup_sec:
                cap["phase"] = "COLLECTING_AFTER"
        elif phase == "COLLECTING_AFTER":
            cap["after_frames"].append(frame)
            if len(cap["after_frames"]) >= self.window_sec:
                completed = self._finalize_comparison(cap)
                self._completed_comparisons.appendleft(completed)
                self._active_capture = None

    def _finalize_comparison(self, cap: dict[str, Any]) -> dict[str, Any]:
        before = cap["before"]
        after = _avg_frames(cap["after_frames"])

        b_tput = float(before.get("successful_rps", 0.0))
        a_tput = float(after.get("successful_rps", 0.0))
        b_p95 = float(before.get("p95_latency_ms", 0.0))
        a_p95 = float(after.get("p95_latency_ms", 0.0))
        b_p99 = float(before.get("p99_latency_ms", 0.0))
        a_p99 = float(after.get("p99_latency_ms", 0.0))
        b_inst = float(before.get("healthy_instances", 0.0))
        a_inst = float(after.get("healthy_instances", 0.0))

        tput_imp_pct = (
            round(((a_tput - b_tput) / b_tput) * 100.0, 2) if b_tput > 0.0 else None
        )
        p95_imp_pct = (
            round(((b_p95 - a_p95) / b_p95) * 100.0, 2) if b_p95 > 0.0 else None
        )
        p99_imp_pct = (
            round(((b_p99 - a_p99) / b_p99) * 100.0, 2) if b_p99 > 0.0 else None
        )

        scaling_eff_pct: float | None = None
        if b_tput > 0.0 and b_inst > 0.0 and a_inst > 0.0:
            inst_ratio = a_inst / b_inst
            if inst_ratio > 0:
                scaling_eff_pct = round(((a_tput / b_tput) / inst_ratio) * 100.0, 2)

        warnings: list[str] = []
        b_target = float(before.get("target_rps", 0.0))
        a_target = float(after.get("target_rps", 0.0))
        if b_target > 0 and abs(a_target - b_target) / b_target > 0.05:
            warnings.append(
                f"Configured target RPS changed during comparison ({b_target:.1f} -> {a_target:.1f} RPS), confounding isolated scaling effects."
            )
        if b_target < 5.0 and a_target < 5.0:
            warnings.append(
                "Traffic was idle during this scaling operation; run active load to measure throughput and latency impact."
            )
        elif (
            b_inst > 0
            and a_inst > b_inst
            and b_target > 0
            and b_tput >= b_target * 0.96
            and float(before.get("error_percentage", 0.0)) < 0.5
        ):
            warnings.append(
                "Offered traffic before scaling was already below 1-instance saturation (~100% of requested load succeeded). "
                "At fixed sub-capacity load, Successful RPS stays equal to Target RPS (giving ~50% apparent scaling efficiency when doubling replicas) "
                "even though maximum system capacity increased — inspect P95/P99 latency reduction or push RPS above single-node capacity!"
            )

        return {
            "id": cap["id"],
            "action": cap["action"],
            "instance_id": cap["instance_id"],
            "started_at": cap["started_at"],
            "completed_at": datetime.now(timezone.utc).isoformat(),
            "before": before,
            "after": after,
            "calculations": {
                "throughput_improvement_pct": tput_imp_pct,
                "p95_latency_improvement_pct": p95_imp_pct,
                "p99_latency_improvement_pct": p99_imp_pct,
                "scaling_efficiency_pct": scaling_eff_pct,
            },
            "warnings": warnings,
            "methodology_note": (
                "Fixed-load throughput improvement measures how much previously failing/queued load recovers at a constant target RPS, "
                "whereas maximum capacity improvement requires driving both configurations to their saturation knee."
            ),
        }

    def snapshot(self) -> dict[str, Any]:
        active = None
        if self._active_capture is not None:
            active = {
                "id": self._active_capture["id"],
                "action": self._active_capture["action"],
                "instance_id": self._active_capture["instance_id"],
                "phase": self._active_capture["phase"],
                "collected_after_seconds": len(self._active_capture["after_frames"]),
                "required_window_seconds": self.window_sec,
                "before": self._active_capture["before"],
            }
        return {
            "active_capture": active,
            "latest": self._completed_comparisons[0] if self._completed_comparisons else None,
            "history": list(self._completed_comparisons),
        }


METRIC_ENCYCLOPEDIA: list[dict[str, str]] = [
    {
        "question": "What is RPS (Requests Per Second) — and why track Target, Dispatched, Completed, and Committed separately?",
        "answer": "Target RPS is what the open-loop timer schedules. Dispatched RPS is how many HTTP requests left the client socket. Completed RPS includes both successes and errors. Committed Writes/sec counts only HTTP 201 responses after PostgreSQL WAL commit. Under overload, these four numbers diverge sharply!",
    },
    {
        "question": "What is an in-flight request?",
        "answer": "An request sent over the network whose HTTP response has not yet finished arriving. By Little's Law (L = λ × W), at 500 RPS with 200 ms average latency, 100 requests are simultaneously in-flight holding sockets, coroutines, or DB connections.",
    },
    {
        "question": "What is Linux CFS CPU throttling?",
        "answer": "Docker enforces `0.5 vCPU` via Linux Completely Fair Scheduler (CFS) quotas (e.g., 50 ms of CPU time allowed per 100 ms period). Once a container burns 50 ms within the window, the kernel freezes all its threads until the next 100 ms period begins — inflating tail latency even without errors.",
    },
    {
        "question": "What is connection pool exhaustion?",
        "answer": "Each API replica maintains a bounded pool (default 20) of persistent PostgreSQL connections. When >20 requests concurrently await SQL execution, subsequent requests queue in memory waiting for a free connection; if wait exceeds `acquire_timeout`, the API returns HTTP 503.",
    },
    {
        "question": "What is P99 latency, and why never average instance P99s?",
        "answer": "P99 means 99% of requests finished faster than this value and the slowest 1% took at least this long. Averaging P99 across replicas is mathematically invalid (if api-1 handles 990 fast requests and api-2 stalls on 10 slow requests, global tail behavior depends on the combined distribution, which must be computed from merged histogram buckets or end-to-end client observations).",
    },
    {
        "question": "Why can latency increase dramatically before any errors appear?",
        "answer": "Queueing theory (Kingman's formula): as utilization ρ approaches 100%, wait time grows proportionally to ρ / (1 - ρ). Requests spend dozens or hundreds of milliseconds waiting in OS socket buffers, asyncio queues, or DB connection pools while still succeeding within the timeout threshold.",
    },
    {
        "question": "Why does adding a container sometimes fail to improve throughput?",
        "answer": "Amdahl's Law & shared bottlenecks: (1) PostgreSQL single-primary disk/CPU/lock contention may already be the bottleneck; (2) the Docker Desktop WSL2 host VM's physical CPU cores may already be 100% utilized; or (3) offered traffic was already below 1-instance capacity.",
    },
    {
        "question": "Why does PostgreSQL container memory differ from database disk size?",
        "answer": "Database disk size (`pg_database_size`) measures persistent heap and B-tree index files on disk, which grow monotonically with inserts. Container runtime memory measures active RAM (`shared_buffers`, backend process work_mem, OS page cache), bounded by the container's cgroup RAM limit.",
    },
    {
        "question": "Why can a client request time out even after PostgreSQL commits the row?",
        "answer": "If a request spends 4.9s queued + committing in PostgreSQL and the client's timeout is 5.0s, the client socket closes right as PostgreSQL finishes `COMMIT`. The row is durably stored! Without a unique `request_id` idempotency key, a client retry would insert a duplicate rating.",
    },
]


def build_learning_mode_payload(
    *,
    host: dict[str, Any],
    load: dict[str, Any],
    haproxy: dict[str, Any],
    instances: list[dict[str, Any]],
    database: dict[str, Any],
    diagnostics: dict[str, Any],
) -> dict[str, Any]:
    running_apis = [i for i in instances if i.get("running")]
    healthy_apis = [i for i in running_apis if i.get("ready")]
    lat = load.get("latency") or {}
    dispatched = float(load.get("actual_dispatched_rps") or 0.0)
    succ = float(load.get("successful_rps") or 0.0)
    err_pct = float(load.get("error_percentage") or 0.0)
    p95 = float(lat.get("p95_ms") or 0.0)
    p99 = float(lat.get("p99_ms") or 0.0)
    max_cpu_q = max(
        (float(i.get("cpu_quota_utilization_pct") or 0.0) for i in running_apis), default=0.0
    )
    hyp = (diagnostics.get("hypothesis") or {}).get("constrained_by", "Unknown")
    db_online = bool(database.get("available", False))
    db_ins_rate = float(database.get("records_inserted_per_sec") or 0.0)
    mode = str((load.get("config") or {}).get("mode", "constant"))

    live_summary = (
        f"Observed now: {len(healthy_apis)} healthy API replica(s), PostgreSQL={'ONLINE' if db_online else 'OFFLINE'}, "
        f"Mode={mode}, Dispatched={dispatched:.1f} RPS, Successful={succ:.1f} RPS, Errors={err_pct:.2f}%, "
        f"P95={p95:.1f} ms, P99={p99:.1f} ms, Peak API CPU Quota={max_cpu_q:.1f}%, DB Inserts={db_ins_rate:.1f}/s. "
        f"Active hypothesis: {hyp}."
    )

    steps: list[dict[str, Any]] = [
        {
            "step": 1,
            "title": "Single-Request End-to-End Lifecycle & ACID Baseline",
            "objective": "Trace one rating request across HAProxy, FastAPI validation, asyncpg pool acquisition, SQL INSERT, WAL commit, and DB verification before generating bulk load.",
            "current_architecture": f"Browser/Tracer -> HAProxy -> {len(healthy_apis)} FastAPI Replica(s) -> PostgreSQL",
            "configuration": "1 API instance (0.5 vCPU, 256 MiB, pool max 20), Load Generator IDLE.",
            "action_to_perform": "Scroll to Section F (Record Explorer) and click 'Generate Single Request'.",
            "metrics_to_observe": "9-stage lifecycle breakdown (ms per stage), Record ID, and X-Instance-ID.",
            "expected_behavior": "Total latency ~3–25 ms; HTTP 201 returned strictly after stage 7 (Transaction Committed).",
            "actual_observed_behavior": live_summary,
            "explanation": "Understanding single-request service time W_0 establishes the theoretical minimum latency and per-connection throughput ceiling (1000 ms / db_time_ms per connection).",
            "interview_question": "Why must HTTP 201 be returned only after the database transaction commits, and what happens if the process crashes right after COMMIT before sending the HTTP response?",
            "trade_offs": "Synchronous WAL commit guarantees durability (zero acknowledged data loss) at the cost of coupling write latency to disk fsync.",
        },
        {
            "step": 2,
            "title": "Baseline Steady-State Traffic (100 RPS on 1 Replica)",
            "objective": "Verify sustainable open-loop ingestion, HAProxy routing, and PostgreSQL disk growth under moderate load.",
            "current_architecture": f"Load Generator -> HAProxy -> {len(healthy_apis)} FastAPI Replica(s) -> PostgreSQL",
            "configuration": "Mode: Constant, Target RPS: 100, Max Concurrency: 200.",
            "action_to_perform": "Select the 100 RPS preset in Section B and click 'Start Experiment'.",
            "metrics_to_observe": "Dispatched vs Successful RPS, api-1 CPU quota %, asyncpg in-use connections, Postgres commits/sec.",
            "expected_behavior": "Successful RPS matches ~100 RPS with 0% errors and low P95 latency.",
            "actual_observed_behavior": live_summary,
            "explanation": (
                f"At {dispatched:.1f} RPS across {len(healthy_apis)} replica(s), peak API CPU quota is {max_cpu_q:.1f}% and P95 latency is {p95:.1f} ms."
            ),
            "interview_question": "How do you estimate daily storage growth for 9,000 writes/sec, and why do PostgreSQL heap + B-tree indexes consume more disk space than raw 50-byte payloads?",
            "trade_offs": "Indexing `request_id` (UNIQUE) and `agent_id` accelerates idempotency and per-agent reads, but every INSERT updates two B-tree indexes plus the primary key.",
        },
        {
            "step": 3,
            "title": "Discovering the First Single-Instance Bottleneck (500 -> 1,500+ RPS)",
            "objective": "Push a single 0.5 vCPU FastAPI container past its saturation knee and observe queueing latency before and during failure.",
            "current_architecture": f"Load Generator -> HAProxy -> {len(healthy_apis)} FastAPI Replica(s) (0.5 vCPU limit) -> PostgreSQL",
            "configuration": "Keep traffic running; step Target RPS to 500, then 1,000+ RPS (or toggle Experimental CPU Workload in Section D).",
            "action_to_perform": "Click 500 RPS -> Apply, observe 10s, then click 1,000 RPS -> Apply while watching api-1 CPU Quota % and P99 latency.",
            "metrics_to_observe": "api-1 CPU quota % (~100%), CFS throttled periods, Event loop lag, In-flight requests, P95/P99 latency.",
            "expected_behavior": "api-1 hits ~100% of its 0.5 vCPU quota; CFS throttling pauses the worker, in-flight requests climb, and P99 spikes before timeouts/503s appear.",
            "actual_observed_behavior": live_summary,
            "explanation": f"Current bottleneck detector reports: {hyp} (Peak API CPU Quota: {max_cpu_q:.1f}%, P99: {p99:.1f} ms).",
            "interview_question": "Why does tail latency (P99) explode non-linearly when CPU utilization crosses 85–95%?",
            "trade_offs": "Running servers at 95% CPU maximizes raw utilization per dollar but leaves zero burst headroom, causing catastrophic queueing delays.",
        },
        {
            "step": 4,
            "title": "Live Horizontal Scale-Out (1 -> 2 -> 3 Replicas)",
            "objective": "Add stateless FastAPI containers under active load, register them dynamically with HAProxy, and measure Scaling Efficiency.",
            "current_architecture": f"Load Generator -> HAProxy (Round-Robin, http-reuse safe) -> {len(healthy_apis)} Active Replica(s) -> Shared PostgreSQL",
            "configuration": "Keep overload traffic running continuously; launch api-2 (0.5 vCPU, 256 MiB) and optionally api-3.",
            "action_to_perform": "In Section D, click 'Launch New Instance' (or 'Clone') while traffic is active, then inspect the Before & After Comparison table.",
            "metrics_to_observe": "HAProxy per-instance traffic share %, Successful RPS delta, P95 improvement %, Scaling Efficiency %, Host CPU %.",
            "expected_behavior": "Once /health/ready passes, HAProxy splits HTTP requests across replicas even over persistent keep-alive connections; application CPU pressure drops unless Host CPU or PostgreSQL saturates.",
            "actual_observed_behavior": live_summary,
            "explanation": (
                f"Currently {len(healthy_apis)} healthy replica(s) active; Host CPU is {float(host.get('host_cpu_utilization_pct') or 0.0):.1f}% across {host.get('logical_cpus')} logical cores."
            ),
            "interview_question": "Why can persistent HTTP/1.1 keep-alive connections break load balancing if misconfigured, and how does HAProxy `http-reuse safe` avoid pinning all traffic to api-1?",
            "trade_offs": "More API replicas multiply total database connections (`N_replicas × pool_max`), eventually shifting the bottleneck to PostgreSQL connection/lock contention.",
        },
        {
            "step": 5,
            "title": "Idempotency Under Duplicate Retries (Mode 5)",
            "objective": "Verify that duplicate `request_id` submissions return existing records without inflating database counts.",
            "current_architecture": f"Load Generator (Duplicate Mode) -> HAProxy -> {len(healthy_apis)} Replica(s) -> PostgreSQL UNIQUE(request_id)",
            "configuration": "Mode: Duplicate Requests (50% duplicates), Target RPS: 250.",
            "action_to_perform": "Switch Load Generator Mode to 'Duplicate Requests' -> Apply, run 20s, Stop, and click 'Exact DB Reconcile' in Section E.",
            "metrics_to_observe": "Total Successful (2xx) vs Committed Writes (201) vs Idempotent Replays (200) vs Reconciled Unique Request IDs.",
            "expected_behavior": "HTTP 200 replays + HTTP 201 writes equal total 2xx, while PostgreSQL `exact_total_records == exact_unique_request_ids` (0 duplicates).",
            "actual_observed_behavior": live_summary,
            "explanation": "PostgreSQL enforces uniqueness atomically at the B-tree index level (`INSERT ... ON CONFLICT (request_id) DO NOTHING`), eliminating race conditions even when duplicate retries hit two different API containers simultaneously.",
            "interview_question": "Why is an application-level `SELECT` followed by `INSERT` unsafe for idempotency across multiple stateless API replicas?",
            "trade_offs": "A unique UUID index guarantees strict idempotency across replicas, at the cost of random B-tree page writes (mitigable with UUIDv7 in high-write systems).",
        },
        {
            "step": 6,
            "title": "Hot-Spot Skew (Mode 4 — Hot Agent)",
            "objective": "Send 90% of ratings to a single popular support agent (`agent_id=100`) and observe index/row behavior.",
            "current_architecture": f"Load Generator (90% agent_id=100) -> HAProxy -> {len(healthy_apis)} Replica(s) -> PostgreSQL",
            "configuration": "Mode: Hot Agent (agent_id=100, 90%), Target RPS: 500.",
            "action_to_perform": "Switch mode to 'Hot Agent' -> Apply, then filter Section F Record Explorer by `agent_id = 100`.",
            "metrics_to_observe": "PostgreSQL lock_waits, inserts/sec, and `GET /api/v1/agents/100/ratings/summary` response latency.",
            "expected_behavior": "Append-only `INSERT` rows avoid row-level UPDATE lock contention on `agent_id=100`, whereas an eager `UPDATE agent_totals SET count=count+1 WHERE agent_id=100` table would serialize every transaction on one row lock!",
            "actual_observed_behavior": live_summary,
            "explanation": "Notice why baseline event-log inserts survive write skew well on writes, while read-time `AVG(rating) WHERE agent_id=100` grows linearly slower as `agent_id=100` accumulates tens of thousands of rows.",
            "interview_question": "How would you design a hot-agent leaderboard counter if a single agent receives 10,000 ratings/sec?",
            "trade_offs": "Append-only inserts maximize write concurrency under hot keys but shift cost to read aggregation; sharded/sub-bucketed counters balance both.",
        },
        {
            "step": 7,
            "title": "Graceful Drain vs Hard Crash (`SIGKILL`) Under Active Traffic",
            "objective": "Compare graceful connection draining against sudden container failure while load is actively flowing.",
            "current_architecture": f"Load Generator -> HAProxy (`check inter 1s fall 2`) -> {len(healthy_apis)} Replica(s) -> PostgreSQL",
            "configuration": "2+ running API replicas, Constant 250 RPS active.",
            "action_to_perform": "First click 'Drain' on api-2 and observe 0 dropped requests. Next re-enable/launch api-2, then click 'Kill' (`SIGKILL`) on api-2 under load.",
            "metrics_to_observe": "HAProxy 502/503 count during the ~1–2s failure detection window, surviving instance RPS jump, exit_code=137.",
            "expected_behavior": "Graceful drain yields 0 errors; hard SIGKILL causes a brief burst of 502/connection resets on in-flight requests until HAProxy health checks mark the slot DOWN (since `retries 0` is configured for non-idempotent safety awareness).",
            "actual_observed_behavior": live_summary,
            "explanation": "Health checks have a finite detection window (`inter × fall`). Any requests routed to a dead container before detection fail unless clients perform idempotent retries using `request_id`.",
            "interview_question": "Why did we configure `retries 0` on HAProxy for POST requests initially, and when IS it safe for a load balancer or client to retry a POST?",
            "trade_offs": "Fast health-check intervals (`100ms`) detect crashes sooner but amplify probe load across hundreds of backends.",
        },
        {
            "step": 8,
            "title": "Database Outage & Recovery Resilience",
            "objective": "Observe cascading failure when PostgreSQL stops, verify control-plane survival, and observe automatic readiness recovery.",
            "current_architecture": "Control Plane (independent) | Load Generator -> HAProxy -> FastAPI Replicas -X-> PostgreSQL (STOPPED)",
            "configuration": "Constant 100 RPS running.",
            "action_to_perform": "In Section D/E Fault Injection, click 'Stop Lab Database', observe 10 seconds, then click 'Start/Restart Lab Database'.",
            "metrics_to_observe": "Control plane responsiveness, API `/health/ready` transition to 503, HAProxy HTTP 503 rate, automatic recovery once Postgres restarts.",
            "expected_behavior": "Monitoring dashboard stays 100% live; API instances mark themselves NOT READY; HAProxy returns 503 immediately; restarting PostgreSQL restores `/health/ready` and commits automatically.",
            "actual_observed_behavior": live_summary,
            "explanation": f"PostgreSQL is currently {'ONLINE' if db_online else 'OFFLINE'}. Separating `/health/live` from `/health/ready` prevents orchestrators from needlessly killing healthy API processes when a downstream dependency has a transient outage.",
            "interview_question": "What happens if `/health/live` checks PostgreSQL connectivity in Kubernetes or Docker?",
            "trade_offs": "Coupling liveness probes to database health triggers thundering-herd container restarts across the entire fleet during a brief DB failover!",
        },
    ]

    return {
        "steps": steps,
        "encyclopedia": METRIC_ENCYCLOPEDIA,
    }
