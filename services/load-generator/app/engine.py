"""Open-loop asynchronous load generation engine with 5 traffic modes."""

from __future__ import annotations

import asyncio
from collections import Counter, deque
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import random
import sys
import time
from typing import Any, Literal
import uuid

import aiohttp

from .histogram import RollingHistogram

LoadMode = Literal["constant", "ramp_up", "spike", "hot_agent", "duplicate"]
GeneratorStatus = Literal["IDLE", "RUNNING", "PAUSED", "STOPPED", "COMPLETED"]

TRAFFIC_PRESETS_RPS: list[int] = [10, 50, 100, 250, 500, 1000, 2000, 5000, 10000]


def utc_iso_ms() -> str:
    now = datetime.now(timezone.utc)
    return now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond // 1000:03d}Z"


def _read_rss_mib() -> float:
    status_file = Path("/proc/self/status")
    if status_file.exists():
        try:
            for line in status_file.read_text(encoding="utf-8").splitlines():
                if line.startswith("VmRSS:"):
                    kb = int(line.split()[1])
                    return round(kb / 1024.0, 2)
        except (OSError, ValueError, IndexError):
            pass
    return 0.0


@dataclass(slots=True)
class LoadConfig:
    mode: LoadMode = "constant"
    target_rps: float = 100.0
    max_concurrency: int = 200
    request_timeout_sec: float = 5.0
    duration_sec: int = 0  # 0 = continuous up to max_safe_duration_sec

    # Mode 2: Ramp Up
    ramp_start_rps: float = 100.0
    ramp_step_rps: float = 100.0
    ramp_step_interval_sec: float = 15.0
    ramp_max_rps: float = 1000.0

    # Mode 3: Spike
    spike_base_rps: float = 100.0
    spike_base_duration_sec: float = 30.0
    spike_peak_rps: float = 2000.0
    spike_peak_duration_sec: float = 15.0

    # Mode 4: Hot Agent
    hot_agent_id: int = 100
    hot_agent_percentage: float = 90.0

    # Mode 5: Duplicate Requests
    duplicate_percentage: float = 50.0
    conflict_percentage: float = 0.0

    # Log sampling
    log_sample_rate: float = 0.05


class OpenLoopLoadEngine:
    """Monotonic open-loop HTTP load generator with bounded concurrency and queues."""

    def __init__(self) -> None:
        # Fixed internal HAProxy target — never modifiable via API
        self.target_url: str = os.getenv(
            "TARGET_URL", "http://haproxy:8080/api/v1/ratings"
        )
        self.max_safe_rps: float = float(os.getenv("MAX_SAFE_RPS", "10000"))
        self.max_safe_concurrency: int = int(os.getenv("MAX_SAFE_CONCURRENCY", "2000"))
        self.max_safe_duration_sec: int = int(os.getenv("MAX_SAFE_DURATION_SEC", "3600"))
        self.max_customer_id: int = int(os.getenv("MAX_CUSTOMER_ID", "1000000"))
        self.max_agent_id: int = int(os.getenv("MAX_AGENT_ID", "100000"))
        self.rolling_window_sec: int = int(os.getenv("ROLLING_WINDOW_SEC", "30"))

        self.config = LoadConfig()
        self.status: GeneratorStatus = "IDLE"

        self._started_mono: float | None = None
        self._paused_at_mono: float | None = None
        self._accumulated_paused_sec: float = 0.0
        self._stopped_elapsed_sec: float = 0.0

        # Cumulative counters
        self.total_scheduled: int = 0
        self.total_dispatched: int = 0
        self.total_completed: int = 0
        self.total_successful: int = 0
        self.total_created_201: int = 0
        self.total_existing_200: int = 0
        self.total_failed: int = 0
        self.total_dropped_scheduled: int = 0
        self.total_timeouts: int = 0
        self.http_2xx: int = 0
        self.http_4xx: int = 0
        self.http_5xx: int = 0
        self.connection_errors: int = 0
        self.in_flight_requests: int = 0

        self.instance_distribution: Counter[str] = Counter()
        self.latency_histogram = RollingHistogram(window_sec=self.rolling_window_sec)
        self._recent_payloads: deque[dict[str, Any]] = deque(maxlen=5000)

        # Sampled logs ring buffer
        self._log_seq: int = 0
        self._logs: deque[dict[str, Any]] = deque(maxlen=300)

        # Live 1s derived rates
        self._rate_prev_mono: float = time.monotonic()
        self._rate_prev_cpu: float = time.process_time()
        self._rate_prev_counters: dict[str, int] = self._counter_snapshot()
        self.actual_dispatched_rps: float = 0.0
        self.completed_rps: float = 0.0
        self.successful_rps: float = 0.0
        self.created_rps: float = 0.0
        self.failed_rps: float = 0.0
        self.dropped_scheduled_rps: float = 0.0
        self.generator_cpu_pct: float = 0.0
        self.generator_memory_mib: float = 0.0
        self.scheduler_lag_ms: float = 0.0
        self.max_scheduler_lag_ms: float = 0.0

        # Async runtime state
        self._queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=4096)
        self._session: aiohttp.ClientSession | None = None
        self._connector: aiohttp.TCPConnector | None = None
        self._scheduler_task: asyncio.Task[None] | None = None
        self._rate_sampler_task: asyncio.Task[None] | None = None
        self._workers: list[asyncio.Task[None]] = []
        self._control_lock = asyncio.Lock()

    def _counter_snapshot(self) -> dict[str, int]:
        return {
            "dispatched": self.total_dispatched,
            "completed": self.total_completed,
            "successful": self.total_successful,
            "created": self.total_created_201,
            "failed": self.total_failed,
            "dropped": self.total_dropped_scheduled,
        }

    def _emit_log(
        self,
        *,
        event_type: str,
        message: str,
        request_id: str | None = None,
        instance_id: str | None = None,
        http_status: int | None = None,
        processing_duration_ms: float | None = None,
        error_type: str | None = None,
        force: bool = False,
    ) -> None:
        is_error = bool(error_type) or (http_status is not None and http_status >= 400)
        if not force and not is_error and self.config.log_sample_rate < 1.0:
            if random.random() > self.config.log_sample_rate:
                return
        self._log_seq += 1
        entry = {
            "id": f"lg-{self._log_seq}",
            "timestamp": utc_iso_ms(),
            "source": "load-generator",
            "instance_id": instance_id or "load-gen",
            "request_id": request_id,
            "event_type": event_type,
            "http_method": "POST" if request_id else None,
            "http_status": http_status,
            "processing_duration_ms": (
                round(processing_duration_ms, 2) if processing_duration_ms is not None else None
            ),
            "db_duration_ms": None,
            "error_type": error_type,
            "level": "ERROR" if is_error else "INFO",
            "message": message,
        }
        self._logs.append(entry)
        if force or is_error:
            sys.stdout.write(json.dumps(entry, separators=(",", ":")) + "\n")
            sys.stdout.flush()

    async def startup(self) -> None:
        await self._rebuild_http_pool()
        self._rate_sampler_task = asyncio.create_task(self._rate_sampler_loop())

    async def shutdown(self) -> None:
        await self.stop()
        if self._rate_sampler_task is not None:
            self._rate_sampler_task.cancel()
            try:
                await self._rate_sampler_task
            except asyncio.CancelledError:
                pass
        await self._close_http_pool()

    async def _rebuild_http_pool(self) -> None:
        old_session = self._session
        self._connector = aiohttp.TCPConnector(
            limit=self.max_safe_concurrency,
            limit_per_host=self.max_safe_concurrency,
            keepalive_timeout=30.0,
            enable_cleanup_closed=True,
            ttl_dns_cache=2,
        )
        self._session = aiohttp.ClientSession(connector=self._connector)
        if old_session is not None:
            await old_session.close()

    async def _close_http_pool(self) -> None:
        if self._session is not None:
            await self._session.close()
            self._session = None
            self._connector = None

    def active_elapsed_sec(self) -> float:
        if self._started_mono is None:
            return 0.0
        if self.status in ("STOPPED", "COMPLETED", "IDLE"):
            return round(self._stopped_elapsed_sec, 2)
        now = self._paused_at_mono if self.status == "PAUSED" and self._paused_at_mono else time.monotonic()
        return round(max(0.0, now - self._started_mono - self._accumulated_paused_sec), 2)

    def current_effective_target_rps(self) -> float:
        if self.status != "RUNNING":
            return 0.0
        elapsed = self.active_elapsed_sec()
        cfg = self.config
        if cfg.mode == "constant":
            rps = cfg.target_rps
        elif cfg.mode == "ramp_up":
            steps = int(elapsed // max(1.0, cfg.ramp_step_interval_sec))
            rps = min(cfg.ramp_max_rps, cfg.ramp_start_rps + steps * cfg.ramp_step_rps)
        elif cfg.mode == "spike":
            cycle = max(1.0, cfg.spike_base_duration_sec + cfg.spike_peak_duration_sec)
            pos = elapsed % cycle
            rps = (
                cfg.spike_base_rps if pos < cfg.spike_base_duration_sec else cfg.spike_peak_rps
            )
        else:
            # hot_agent and duplicate modes run at configured target_rps
            rps = cfg.target_rps
        return min(self.max_safe_rps, max(0.0, round(rps, 2)))

    def _build_request_payload(self) -> dict[str, Any]:
        cfg = self.config
        if cfg.mode == "duplicate" and self._recent_payloads:
            if random.random() * 100.0 < cfg.duplicate_percentage:
                orig = random.choice(self._recent_payloads)
                if cfg.conflict_percentage > 0.0 and (random.random() * 100.0 < cfg.conflict_percentage):
                    mutated_rating = (int(orig["rating"]) % 5) + 1
                    return {
                        "request_id": orig["request_id"],
                        "customer_id": orig["customer_id"],
                        "agent_id": orig["agent_id"],
                        "rating": mutated_rating,
                    }
                return dict(orig)

        if cfg.mode == "hot_agent" and (random.random() * 100.0 < cfg.hot_agent_percentage):
            agent_id = min(self.max_agent_id, max(1, cfg.hot_agent_id))
        else:
            agent_id = random.randint(1, self.max_agent_id)

        payload = {
            "request_id": str(uuid.uuid4()),
            "customer_id": random.randint(1, self.max_customer_id),
            "agent_id": agent_id,
            "rating": random.randint(1, 5),
        }
        self._recent_payloads.append(payload)
        return payload

    def _ensure_worker_count(self) -> None:
        # Prune finished workers
        self._workers = [w for w in self._workers if not w.done()]
        desired = min(self.max_safe_concurrency, max(1, self.config.max_concurrency))
        while len(self._workers) < desired:
            worker_idx = len(self._workers)
            self._workers.append(asyncio.create_task(self._worker_loop(worker_idx)))

    async def _worker_loop(self, worker_idx: int) -> None:
        while True:
            # Dynamic scale-down when max_concurrency is reduced at runtime
            if worker_idx >= self.config.max_concurrency and self._queue.empty():
                return
            try:
                item = await asyncio.wait_for(self._queue.get(), timeout=0.5)
            except asyncio.TimeoutError:
                if self.status not in ("RUNNING", "PAUSED"):
                    return
                continue

            try:
                if self.status not in ("RUNNING", "PAUSED"):
                    continue
                await self._execute_single_request(item)
            finally:
                self._queue.task_done()

    async def _execute_single_request(self, payload: dict[str, Any]) -> None:
        session = self._session
        if session is None:
            return

        self.in_flight_requests += 1
        self.total_dispatched += 1
        t0 = time.perf_counter()
        req_id = str(payload["request_id"])
        timeout = aiohttp.ClientTimeout(total=self.config.request_timeout_sec)

        try:
            async with session.post(self.target_url, json=payload, timeout=timeout) as resp:
                body_bytes = await resp.read()
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                self.total_completed += 1
                self.latency_histogram.observe(elapsed_ms)

                inst_id = resp.headers.get("X-Instance-ID", "unknown")
                if inst_id and inst_id != "unknown":
                    self.instance_distribution[inst_id] += 1

                code = resp.status
                if 200 <= code < 300:
                    self.http_2xx += 1
                    self.total_successful += 1
                    if code == 201:
                        self.total_created_201 += 1
                    else:
                        self.total_existing_200 += 1
                    self._emit_log(
                        event_type="REQUEST_COMPLETED",
                        request_id=req_id,
                        instance_id=inst_id,
                        http_status=code,
                        processing_duration_ms=elapsed_ms,
                        message=f"HTTP {code} via {inst_id} for agent={payload['agent_id']} rating={payload['rating']}",
                    )
                elif 400 <= code < 500:
                    self.http_4xx += 1
                    self.total_failed += 1
                    snippet = body_bytes[:140].decode("utf-8", errors="replace")
                    self._emit_log(
                        event_type="HTTP_4XX_RESPONSE",
                        request_id=req_id,
                        instance_id=inst_id,
                        http_status=code,
                        processing_duration_ms=elapsed_ms,
                        error_type=f"HTTP_{code}",
                        message=f"Client/conflict response {code}: {snippet}",
                    )
                else:
                    self.http_5xx += 1
                    self.total_failed += 1
                    snippet = body_bytes[:140].decode("utf-8", errors="replace")
                    self._emit_log(
                        event_type="HTTP_5XX_RESPONSE",
                        request_id=req_id,
                        instance_id=inst_id,
                        http_status=code,
                        processing_duration_ms=elapsed_ms,
                        error_type=f"HTTP_{code}",
                        message=f"Server/LB failure {code}: {snippet}",
                    )
        except asyncio.TimeoutError:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            self.total_completed += 1
            self.total_failed += 1
            self.total_timeouts += 1
            self.latency_histogram.observe(elapsed_ms)
            self._emit_log(
                event_type="REQUEST_TIMEOUT",
                request_id=req_id,
                processing_duration_ms=elapsed_ms,
                error_type="TimeoutError",
                message=f"Request timed out after {self.config.request_timeout_sec}s",
            )
        except aiohttp.ClientError as exc:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            self.total_completed += 1
            self.total_failed += 1
            self.connection_errors += 1
            self.latency_histogram.observe(elapsed_ms)
            self._emit_log(
                event_type="CONNECTION_ERROR",
                request_id=req_id,
                processing_duration_ms=elapsed_ms,
                error_type=type(exc).__name__,
                message=f"Transport error: {exc}",
            )
        finally:
            self.in_flight_requests = max(0, self.in_flight_requests - 1)

    async def _scheduler_loop(self) -> None:
        nominal_tick = 0.010  # 10 ms open-loop arrival tick
        max_catchup_window = 0.050  # 50 ms cap prevents uncontrolled catch-up bursts
        fractional_arrivals = 0.0
        last_tick = time.monotonic()

        while self.status in ("RUNNING", "PAUSED"):
            await asyncio.sleep(nominal_tick)
            now = time.monotonic()
            dt = now - last_tick
            last_tick = now

            if self.status == "PAUSED":
                fractional_arrivals = 0.0
                continue

            # Enforce total duration limit and safety duration ceiling
            elapsed = self.active_elapsed_sec()
            effective_limit = (
                min(self.config.duration_sec, self.max_safe_duration_sec)
                if self.config.duration_sec > 0
                else self.max_safe_duration_sec
            )
            if elapsed >= effective_limit:
                self._stopped_elapsed_sec = elapsed
                self.status = "COMPLETED"
                self._emit_log(
                    event_type="LOAD_DURATION_COMPLETED",
                    message=f"Load generation completed after {elapsed}s limit",
                    force=True,
                )
                return

            lag_ms = max(0.0, (dt - nominal_tick) * 1000.0)
            self.scheduler_lag_ms = round(lag_ms, 2)
            self.max_scheduler_lag_ms = round(max(lag_ms, self.max_scheduler_lag_ms * 0.95), 2)

            rps = self.current_effective_target_rps()
            if dt > max_catchup_window:
                # Account missed arrivals during severe stall as dropped instead of bursting
                missed_time = dt - max_catchup_window
                missed_requests = int(missed_time * rps)
                if missed_requests > 0:
                    self.total_scheduled += missed_requests
                    self.total_dropped_scheduled += missed_requests
                effective_dt = max_catchup_window
            else:
                effective_dt = dt

            fractional_arrivals += effective_dt * rps
            to_schedule = int(fractional_arrivals)
            if to_schedule <= 0:
                continue
            fractional_arrivals -= to_schedule

            self._ensure_worker_count()
            max_buffered = max(32, self.config.max_concurrency)

            for _ in range(to_schedule):
                self.total_scheduled += 1
                # Open-loop admission control: bound in_flight + queued items
                if (
                    self.in_flight_requests + self._queue.qsize() >= max_buffered * 2
                    or self._queue.full()
                ):
                    self.total_dropped_scheduled += 1
                    continue
                payload = self._build_request_payload()
                try:
                    self._queue.put_nowait(payload)
                except asyncio.QueueFull:
                    self.total_dropped_scheduled += 1

    async def _rate_sampler_loop(self) -> None:
        while True:
            await asyncio.sleep(1.0)
            now_mono = time.monotonic()
            now_cpu = time.process_time()
            dt = max(0.001, now_mono - self._rate_prev_mono)
            d_cpu = max(0.0, now_cpu - self._rate_prev_cpu)

            curr = self._counter_snapshot()
            prev = self._rate_prev_counters

            self.actual_dispatched_rps = round((curr["dispatched"] - prev["dispatched"]) / dt, 2)
            self.completed_rps = round((curr["completed"] - prev["completed"]) / dt, 2)
            self.successful_rps = round((curr["successful"] - prev["successful"]) / dt, 2)
            self.created_rps = round((curr["created"] - prev["created"]) / dt, 2)
            self.failed_rps = round((curr["failed"] - prev["failed"]) / dt, 2)
            self.dropped_scheduled_rps = round((curr["dropped"] - prev["dropped"]) / dt, 2)
            self.generator_cpu_pct = round((d_cpu / dt) * 100.0, 2)
            self.generator_memory_mib = _read_rss_mib()
            if self.status != "RUNNING":
                self.scheduler_lag_ms = 0.0

            self._rate_prev_mono = now_mono
            self._rate_prev_cpu = now_cpu
            self._rate_prev_counters = curr

    async def start(self, config_updates: dict[str, Any] | None = None) -> dict[str, Any]:
        async with self._control_lock:
            if config_updates:
                self._apply_config_dict(config_updates)

            if self.status == "RUNNING":
                return self.snapshot()

            if self.status == "PAUSED" and self._paused_at_mono is not None:
                self._accumulated_paused_sec += time.monotonic() - self._paused_at_mono
                self._paused_at_mono = None
                self.status = "RUNNING"
                self._emit_log(
                    event_type="LOAD_RESUMED",
                    message=f"Resumed traffic generation in mode={self.config.mode} target_rps={self.config.target_rps}",
                    force=True,
                )
                return self.snapshot()

            # Fresh run from IDLE / STOPPED / COMPLETED (keeps or starts counters cleanly)
            while not self._queue.empty():
                try:
                    self._queue.get_nowait()
                    self._queue.task_done()
                except asyncio.QueueEmpty:
                    break

            self._started_mono = time.monotonic()
            self._paused_at_mono = None
            self._accumulated_paused_sec = 0.0
            self._stopped_elapsed_sec = 0.0
            self.status = "RUNNING"
            self._ensure_worker_count()
            if self._scheduler_task is None or self._scheduler_task.done():
                self._scheduler_task = asyncio.create_task(self._scheduler_loop())

            self._emit_log(
                event_type="LOAD_STARTED",
                message=(
                    f"Started open-loop load: mode={self.config.mode}, "
                    f"target_rps={self.config.target_rps}, max_concurrency={self.config.max_concurrency}"
                ),
                force=True,
            )
            return self.snapshot()

    async def pause(self) -> dict[str, Any]:
        async with self._control_lock:
            if self.status == "RUNNING":
                self._paused_at_mono = time.monotonic()
                self.status = "PAUSED"
                self._emit_log(
                    event_type="LOAD_PAUSED",
                    message="Paused open-loop request scheduling",
                    force=True,
                )
            return self.snapshot()

    async def resume(self) -> dict[str, Any]:
        async with self._control_lock:
            if self.status == "PAUSED":
                if self._paused_at_mono is not None:
                    self._accumulated_paused_sec += time.monotonic() - self._paused_at_mono
                    self._paused_at_mono = None
                self.status = "RUNNING"
                self._ensure_worker_count()
                if self._scheduler_task is None or self._scheduler_task.done():
                    self._scheduler_task = asyncio.create_task(self._scheduler_loop())
                self._emit_log(
                    event_type="LOAD_RESUMED",
                    message="Resumed open-loop request scheduling",
                    force=True,
                )
            return self.snapshot()

    async def stop(self) -> dict[str, Any]:
        async with self._control_lock:
            if self.status in ("RUNNING", "PAUSED"):
                self._stopped_elapsed_sec = self.active_elapsed_sec()
                self.status = "STOPPED"
                self._paused_at_mono = None
                # Drain pending unsent queue immediately for fast emergency/stop behavior
                while not self._queue.empty():
                    try:
                        self._queue.get_nowait()
                        self._queue.task_done()
                    except asyncio.QueueEmpty:
                        break
                if self._scheduler_task is not None and not self._scheduler_task.done():
                    self._scheduler_task.cancel()
                    try:
                        await self._scheduler_task
                    except asyncio.CancelledError:
                        pass
                for w in self._workers:
                    w.cancel()
                for w in self._workers:
                    try:
                        await w
                    except asyncio.CancelledError:
                        pass
                self._workers.clear()
                self._emit_log(
                    event_type="LOAD_STOPPED",
                    message="Stopped traffic generation immediately",
                    force=True,
                )
            return self.snapshot()

    async def reset_counters(self) -> dict[str, Any]:
        async with self._control_lock:
            self.total_scheduled = 0
            self.total_dispatched = 0
            self.total_completed = 0
            self.total_successful = 0
            self.total_created_201 = 0
            self.total_existing_200 = 0
            self.total_failed = 0
            self.total_dropped_scheduled = 0
            self.total_timeouts = 0
            self.http_2xx = 0
            self.http_4xx = 0
            self.http_5xx = 0
            self.connection_errors = 0
            self.instance_distribution.clear()
            self.latency_histogram.reset()
            self._recent_payloads.clear()
            self._rate_prev_counters = self._counter_snapshot()
            self.actual_dispatched_rps = 0.0
            self.completed_rps = 0.0
            self.successful_rps = 0.0
            self.created_rps = 0.0
            self.failed_rps = 0.0
            self.dropped_scheduled_rps = 0.0
            if self.status in ("STOPPED", "COMPLETED"):
                self.status = "IDLE"
                self._started_mono = None
                self._stopped_elapsed_sec = 0.0
                self._accumulated_paused_sec = 0.0
            self._emit_log(
                event_type="COUNTERS_RESET",
                message="Reset load generator metrics counters (PostgreSQL records untouched)",
                force=True,
            )
            return self.snapshot()

    def _apply_config_dict(self, updates: dict[str, Any]) -> None:
        cfg = self.config
        if "mode" in updates and updates["mode"] is not None:
            cfg.mode = updates["mode"]
        if "target_rps" in updates and updates["target_rps"] is not None:
            cfg.target_rps = min(self.max_safe_rps, max(1.0, float(updates["target_rps"])))
        if "max_concurrency" in updates and updates["max_concurrency"] is not None:
            cfg.max_concurrency = min(
                self.max_safe_concurrency, max(1, int(updates["max_concurrency"]))
            )
        if "request_timeout_sec" in updates and updates["request_timeout_sec"] is not None:
            cfg.request_timeout_sec = min(60.0, max(0.2, float(updates["request_timeout_sec"])))
        if "duration_sec" in updates and updates["duration_sec"] is not None:
            d = int(updates["duration_sec"])
            cfg.duration_sec = 0 if d <= 0 else min(self.max_safe_duration_sec, d)
        if "ramp_start_rps" in updates and updates["ramp_start_rps"] is not None:
            cfg.ramp_start_rps = min(self.max_safe_rps, max(1.0, float(updates["ramp_start_rps"])))
        if "ramp_step_rps" in updates and updates["ramp_step_rps"] is not None:
            cfg.ramp_step_rps = min(self.max_safe_rps, max(1.0, float(updates["ramp_step_rps"])))
        if "ramp_step_interval_sec" in updates and updates["ramp_step_interval_sec"] is not None:
            cfg.ramp_step_interval_sec = max(1.0, float(updates["ramp_step_interval_sec"]))
        if "ramp_max_rps" in updates and updates["ramp_max_rps"] is not None:
            cfg.ramp_max_rps = min(self.max_safe_rps, max(1.0, float(updates["ramp_max_rps"])))
        if "spike_base_rps" in updates and updates["spike_base_rps"] is not None:
            cfg.spike_base_rps = min(self.max_safe_rps, max(1.0, float(updates["spike_base_rps"])))
        if "spike_base_duration_sec" in updates and updates["spike_base_duration_sec"] is not None:
            cfg.spike_base_duration_sec = max(1.0, float(updates["spike_base_duration_sec"]))
        if "spike_peak_rps" in updates and updates["spike_peak_rps"] is not None:
            cfg.spike_peak_rps = min(self.max_safe_rps, max(1.0, float(updates["spike_peak_rps"])))
        if "spike_peak_duration_sec" in updates and updates["spike_peak_duration_sec"] is not None:
            cfg.spike_peak_duration_sec = max(1.0, float(updates["spike_peak_duration_sec"]))
        if "hot_agent_id" in updates and updates["hot_agent_id"] is not None:
            cfg.hot_agent_id = min(self.max_agent_id, max(1, int(updates["hot_agent_id"])))
        if "hot_agent_percentage" in updates and updates["hot_agent_percentage"] is not None:
            cfg.hot_agent_percentage = min(100.0, max(0.0, float(updates["hot_agent_percentage"])))
        if "duplicate_percentage" in updates and updates["duplicate_percentage"] is not None:
            cfg.duplicate_percentage = min(100.0, max(0.0, float(updates["duplicate_percentage"])))
        if "conflict_percentage" in updates and updates["conflict_percentage"] is not None:
            cfg.conflict_percentage = min(100.0, max(0.0, float(updates["conflict_percentage"])))
        if "log_sample_rate" in updates and updates["log_sample_rate"] is not None:
            cfg.log_sample_rate = min(1.0, max(0.0, float(updates["log_sample_rate"])))

    async def update_config(self, updates: dict[str, Any]) -> dict[str, Any]:
        async with self._control_lock:
            self._apply_config_dict(updates)
            if self.status == "RUNNING":
                self._ensure_worker_count()
            self._emit_log(
                event_type="CONFIG_UPDATED",
                message=(
                    f"Updated runtime config: mode={self.config.mode}, "
                    f"target_rps={self.config.target_rps}, max_concurrency={self.config.max_concurrency}, "
                    f"timeout={self.config.request_timeout_sec}s"
                ),
                force=True,
            )
            return self.snapshot()

    def recent_logs(self, limit: int = 120) -> list[dict[str, Any]]:
        return list(self._logs)[-limit:]

    def snapshot(self) -> dict[str, Any]:
        lat = self.latency_histogram.summary()
        pool_util = (
            round((self.in_flight_requests / max(1, self.config.max_concurrency)) * 100.0, 2)
        )
        error_pct = (
            round((self.total_failed / self.total_completed) * 100.0, 2)
            if self.total_completed > 0
            else 0.0
        )
        configured_rps = (
            self.current_effective_target_rps()
            if self.status == "RUNNING"
            else self.config.target_rps
        )
        return {
            "status": self.status,
            "target_url": self.target_url,
            "elapsed_sec": self.active_elapsed_sec(),
            "presets_rps": TRAFFIC_PRESETS_RPS,
            "safety_ceilings": {
                "max_safe_rps": self.max_safe_rps,
                "max_safe_concurrency": self.max_safe_concurrency,
                "max_safe_duration_sec": self.max_safe_duration_sec,
            },
            "config": asdict(self.config),
            "configured_target_rps": configured_rps,
            "actual_dispatched_rps": self.actual_dispatched_rps,
            "completed_rps": self.completed_rps,
            "successful_rps": self.successful_rps,
            "committed_writes_rps": self.created_rps,
            "failed_rps": self.failed_rps,
            "dropped_scheduled_rps": self.dropped_scheduled_rps,
            "error_percentage": error_pct,
            "total_scheduled": self.total_scheduled,
            "total_dispatched": self.total_dispatched,
            "total_completed": self.total_completed,
            "total_successful": self.total_successful,
            "total_committed_writes": self.total_created_201,
            "total_idempotent_replays": self.total_existing_200,
            "total_failed": self.total_failed,
            "total_dropped_scheduled": self.total_dropped_scheduled,
            "total_timeouts": self.total_timeouts,
            "http_2xx": self.http_2xx,
            "http_4xx": self.http_4xx,
            "http_5xx": self.http_5xx,
            "connection_errors": self.connection_errors,
            "in_flight_requests": self.in_flight_requests,
            "queue_depth": self._queue.qsize(),
            "max_concurrency": self.config.max_concurrency,
            "connection_pool_utilization_pct": min(100.0, pool_util),
            "generator_cpu_pct": self.generator_cpu_pct,
            "generator_memory_mib": self.generator_memory_mib,
            "scheduler_lag_ms": self.scheduler_lag_ms,
            "max_scheduler_lag_ms": self.max_scheduler_lag_ms,
            "latency": lat,
            "instance_distribution": dict(self.instance_distribution),
        }


engine = OpenLoopLoadEngine()
