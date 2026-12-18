"""Central Control Plane orchestrator integrating Docker, HAProxy, Load Generator, API replicas, and PostgreSQL."""

from __future__ import annotations

import asyncio
from collections import deque
from datetime import datetime, timezone
import json
import os
import random
import time
from typing import Any
import uuid

import aiohttp

from .db_monitor import DatabaseMonitor
from .diagnostics import (
    ScalingComparisonTracker,
    build_learning_mode_payload,
    evaluate_bottlenecks_and_failures,
)
from .haproxy_client import HAProxyController, utc_iso_ms


class LabOrchestrator:
    """Coordinates telemetry collection, scaling workflows, fault injection, and SSE state."""

    def __init__(self) -> None:
        self.infra_url = os.getenv("INFRA_MANAGER_URL", "http://infrastructure-manager:8095")
        self.infra_token = os.getenv("INTERNAL_INFRA_TOKEN", "sdl-internal-infra-secret")
        self.load_gen_url = os.getenv("LOAD_GENERATOR_URL", "http://load-generator:8085")
        self.haproxy_target_url = os.getenv(
            "HAPROXY_RATING_URL", "http://haproxy:8080/api/v1/ratings"
        )

        self.haproxy = HAProxyController()
        self.db_monitor = DatabaseMonitor()
        self.comparison_tracker = ScalingComparisonTracker(warmup_sec=6, window_sec=8)

        self._http: aiohttp.ClientSession | None = None
        self._poll_task: asyncio.Task[None] | None = None
        self._scale_lock = asyncio.Lock()

        # Experiment metadata
        self.experiment_id: str = f"exp-{uuid.uuid4().hex[:8]}"
        self.experiment_name: str = "Horizontal Scaling & Bottleneck Discovery"
        self.experiment_created_at: str = datetime.now(timezone.utc).isoformat()
        self._experiments_history: deque[dict[str, Any]] = deque(maxlen=20)

        # Log sampling & bounded buffers
        self.global_log_sample_rate: float = 0.05
        self._event_seq: int = 0
        self._infra_events: deque[dict[str, Any]] = deque(maxlen=300)
        self._db_logs: deque[dict[str, Any]] = deque(maxlen=200)
        self._api_logs_seen: set[str] = set()
        self._api_logs: deque[dict[str, Any]] = deque(maxlen=350)

        # Per-instance rate delta tracking
        self._inst_prev_mono: dict[str, float] = {}
        self._inst_prev_counts: dict[str, dict[str, int]] = {}

        # Latest assembled state broadcast via SSE
        self._latest_state: dict[str, Any] = {}
        self._last_single_trace: dict[str, Any] | None = None

    def record_infra_event(
        self,
        event_type: str,
        message: str,
        *,
        instance_id: str = "control-plane",
        error_type: str | None = None,
    ) -> dict[str, Any]:
        self._event_seq += 1
        entry = {
            "id": f"evt-{self._event_seq}",
            "timestamp": utc_iso_ms(),
            "source": "infrastructure",
            "instance_id": instance_id,
            "request_id": None,
            "event_type": event_type,
            "http_method": None,
            "http_status": None,
            "processing_duration_ms": None,
            "db_duration_ms": None,
            "error_type": error_type,
            "level": "ERROR" if error_type else "INFO",
            "message": message,
        }
        self._infra_events.append(entry)
        return entry

    async def startup(self) -> None:
        self._http = aiohttp.ClientSession(
            connector=aiohttp.TCPConnector(limit=100, keepalive_timeout=15.0)
        )
        await self.haproxy.start_syslog_listener()
        self.record_infra_event(
            "CONTROL_PLANE_STARTED",
            f"Control plane initialized for experiment {self.experiment_id}",
        )
        await self._collect_full_state_once()
        await self._sync_initial_haproxy_backends()
        self._poll_task = asyncio.create_task(self._poll_loop())

    async def shutdown(self) -> None:
        if self._poll_task is not None:
            self._poll_task.cancel()
            try:
                await self._poll_task
            except asyncio.CancelledError:
                pass
        self.haproxy.stop_syslog_listener()
        await self.db_monitor.close()
        if self._http is not None:
            await self._http.close()
            self._http = None

    async def _sync_initial_haproxy_backends(self) -> None:
        """Ensure any running API replicas at boot are registered with their live IPs in HAProxy."""
        instances = self._latest_state.get("instances", [])
        for inst in instances:
            if inst.get("running") and inst.get("ip_address"):
                try:
                    await self.haproxy.register_backend_server(
                        inst["instance_id"], inst["ip_address"], 8000
                    )
                except Exception:
                    pass

    async def _poll_loop(self) -> None:
        while True:
            t0 = time.monotonic()
            try:
                await self._collect_full_state_once()
            except Exception as exc:
                self.record_infra_event(
                    "TELEMETRY_POLL_WARNING",
                    f"Non-fatal telemetry poll error: {exc}",
                    error_type=type(exc).__name__,
                )
            elapsed = time.monotonic() - t0
            await asyncio.sleep(max(0.2, 1.0 - elapsed))

    async def _infra_request(
        self, method: str, path: str, json_body: dict[str, Any] | None = None, timeout: float = 20.0
    ) -> dict[str, Any]:
        assert self._http is not None
        headers = {"X-Internal-Token": self.infra_token}
        async with self._http.request(
            method,
            f"{self.infra_url}{path}",
            headers=headers,
            json=json_body,
            timeout=aiohttp.ClientTimeout(total=timeout),
        ) as resp:
            data = await resp.json(content_type=None)
            if resp.status >= 400:
                detail = data.get("detail", str(data)) if isinstance(data, dict) else str(data)
                raise RuntimeError(detail)
            return data if isinstance(data, dict) else {"result": data}

    async def _load_request(
        self, method: str, path: str, json_body: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        assert self._http is not None
        async with self._http.request(
            method,
            f"{self.load_gen_url}{path}",
            json=json_body,
            timeout=aiohttp.ClientTimeout(total=5.0),
        ) as resp:
            data = await resp.json(content_type=None)
            if resp.status >= 400:
                detail = data.get("detail", str(data)) if isinstance(data, dict) else str(data)
                raise RuntimeError(detail)
            return data if isinstance(data, dict) else {"result": data}

    async def _probe_api_instance(
        self, container: dict[str, Any], haproxy_srv: dict[str, Any] | None
    ) -> dict[str, Any]:
        assert self._http is not None
        iid = str(container["instance_id"])
        running = bool(container.get("running", False))
        ip = str(container.get("ip_address") or iid)

        live_ok = False
        ready_ok = False
        ready_status = "OFFLINE"
        app_metrics: dict[str, Any] = {}

        if running and ip:
            base = f"http://{ip}:8000"
            short_to = aiohttp.ClientTimeout(total=0.7)
            try:
                live_req = self._http.get(f"{base}/health/live", timeout=short_to)
                ready_req = self._http.get(f"{base}/health/ready", timeout=short_to)
                metrics_req = self._http.get(f"{base}/metrics", timeout=short_to)
                logs_req = self._http.get(f"{base}/internal/logs?limit=40", timeout=short_to)

                r_live, r_ready, r_met, r_logs = await asyncio.gather(
                    live_req, ready_req, metrics_req, logs_req, return_exceptions=True
                )

                if not isinstance(r_live, BaseException):
                    async with r_live:
                        live_ok = r_live.status == 200
                if not isinstance(r_ready, BaseException):
                    async with r_ready:
                        ready_ok = r_ready.status == 200
                        rj = await r_ready.json(content_type=None)
                        if isinstance(rj, dict):
                            ready_status = str(rj.get("status", "READY" if ready_ok else "UNREADY"))
                if not isinstance(r_met, BaseException):
                    async with r_met:
                        if r_met.status == 200:
                            mj = await r_met.json(content_type=None)
                            if isinstance(mj, dict):
                                app_metrics = mj
                if not isinstance(r_logs, BaseException):
                    async with r_logs:
                        if r_logs.status == 200:
                            lj = await r_logs.json(content_type=None)
                            if isinstance(lj, dict):
                                for entry in lj.get("logs", []):
                                    lid = str(entry.get("id", ""))
                                    if lid and lid not in self._api_logs_seen:
                                        self._api_logs_seen.add(lid)
                                        if len(self._api_logs_seen) > 2000:
                                            self._api_logs_seen.clear()
                                        self._api_logs.append(entry)
            except Exception:
                pass

        # Compute per-instance live RPS from monotonic deltas
        now_mono = time.monotonic()
        incoming_tot = int(app_metrics.get("total_incoming") or 0)
        completed_tot = int(app_metrics.get("total_completed") or 0)
        success_tot = int(app_metrics.get("total_success") or 0)
        failed_tot = int(app_metrics.get("total_failed") or 0) + int(
            app_metrics.get("status_4xx") or 0
        )

        incoming_rps = 0.0
        completed_rps = 0.0
        successful_rps = 0.0
        failed_rps = 0.0

        prev_m = self._inst_prev_mono.get(iid)
        prev_c = self._inst_prev_counts.get(iid)
        if running and app_metrics and prev_m is not None and prev_c is not None and now_mono > prev_m:
            dt = now_mono - prev_m
            # Handle counter reset / container restart cleanly
            if incoming_tot >= prev_c["inc"]:
                incoming_rps = round((incoming_tot - prev_c["inc"]) / dt, 2)
                completed_rps = round(max(0, completed_tot - prev_c["comp"]) / dt, 2)
                successful_rps = round(max(0, success_tot - prev_c["succ"]) / dt, 2)
                failed_rps = round(max(0, failed_tot - prev_c["fail"]) / dt, 2)

        if running and app_metrics:
            self._inst_prev_mono[iid] = now_mono
            self._inst_prev_counts[iid] = {
                "inc": incoming_tot,
                "comp": completed_tot,
                "succ": success_tot,
                "fail": failed_tot,
            }
        else:
            self._inst_prev_mono.pop(iid, None)
            self._inst_prev_counts.pop(iid, None)

        lb_state = (haproxy_srv or {}).get("status", "MAINT")
        if container.get("oom_killed"):
            health_label = "OOM_KILLED"
        elif not running:
            health_label = "STOPPED" if int(container.get("exit_code") or 0) == 0 else "CRASHED"
        elif str(lb_state).startswith("DRAIN") or app_metrics.get("draining"):
            health_label = "DRAINING"
        elif live_ok and ready_ok:
            health_label = "HEALTHY"
        elif live_ok and not ready_ok:
            health_label = "DEGRADED"
        else:
            health_label = "UNHEALTHY"

        return {
            **container,
            "live": live_ok,
            "ready": ready_ok,
            "readiness_detail": ready_status,
            "health_status": health_label,
            "haproxy": haproxy_srv or {},
            "rates": {
                "incoming_rps": incoming_rps,
                "completed_rps": completed_rps,
                "successful_rps": successful_rps,
                "failed_rps": failed_rps,
            },
            "app_metrics": app_metrics,
        }

    async def _refresh_postgres_container_logs(self) -> None:
        try:
            res = await self._infra_request("GET", "/internal/logs/postgres?tail=25", timeout=3.0)
            lines = res.get("lines", [])
            self._db_logs.clear()
            for idx, ln in enumerate(lines):
                is_err = "ERROR" in ln or "FATAL" in ln or "PANIC" in ln
                self._db_logs.append(
                    {
                        "id": f"pg-{idx}",
                        "timestamp": ln[:24] if len(ln) > 24 and ln[4:5] == "-" else utc_iso_ms(),
                        "source": "postgres",
                        "instance_id": "postgres",
                        "request_id": None,
                        "event_type": "PG_ERROR" if is_err else "PG_LOG",
                        "http_method": None,
                        "http_status": None,
                        "processing_duration_ms": None,
                        "db_duration_ms": None,
                        "error_type": "PostgresError" if is_err else None,
                        "level": "ERROR" if is_err else "INFO",
                        "message": ln[25:].strip() if len(ln) > 25 and ln[4:5] == "-" else ln,
                    }
                )
        except Exception:
            pass

    async def _collect_full_state_once(self) -> None:
        assert self._http is not None

        infra_task = self._infra_request("GET", "/internal/snapshot", timeout=4.0)
        load_task = self._load_request("GET", "/status")
        load_logs_task = self._load_request("GET", "/logs?limit=60")
        hap_task = self.haproxy.fetch_stats(self._http)

        infra_res, load_res, load_logs_res, hap_res = await asyncio.gather(
            infra_task, load_task, load_logs_task, hap_task, return_exceptions=True
        )

        infra = infra_res if isinstance(infra_res, dict) else {"available": False, "host": {}, "containers": [], "api_instances": []}
        load = load_res if isinstance(load_res, dict) else {"status": "UNREACHABLE"}
        load_logs = (load_logs_res.get("logs", []) if isinstance(load_logs_res, dict) else [])
        haproxy_stats = hap_res if isinstance(hap_res, dict) else {"available": False, "servers": {}}

        hap_servers = haproxy_stats.get("servers") or {}
        api_containers = infra.get("api_instances") or []

        probed_instances = await asyncio.gather(
            *[
                self._probe_api_instance(c, hap_servers.get(str(c["instance_id"])))
                for c in api_containers
            ]
        )
        probed_instances_list = list(probed_instances)
        probed_instances_list.sort(key=lambda x: str(x["instance_id"]))

        # Weighted average DB insert & acquire latencies reported by running API instances
        ins_vals = [
            float(((i.get("app_metrics") or {}).get("db_insert_latency") or {}).get("avg_ms") or 0.0)
            for i in probed_instances_list
            if i.get("running")
            and int(((i.get("app_metrics") or {}).get("db_insert_latency") or {}).get("count") or 0) > 0
        ]
        acq_vals = [
            float(((i.get("app_metrics") or {}).get("db_acquire_latency") or {}).get("avg_ms") or 0.0)
            for i in probed_instances_list
            if i.get("running")
            and int(((i.get("app_metrics") or {}).get("db_acquire_latency") or {}).get("count") or 0) > 0
        ]
        avg_ins_ms = round(sum(ins_vals) / len(ins_vals), 2) if ins_vals else None
        avg_acq_ms = round(sum(acq_vals) / len(acq_vals), 2) if acq_vals else None

        pg_container = next(
            (c for c in (infra.get("containers") or []) if c.get("role") == "postgres"),
            None,
        )
        db_metrics = await self.db_monitor.collect_metrics(
            container_telemetry=pg_container,
            app_insert_latency_ms=avg_ins_ms,
            app_acquire_latency_ms=avg_acq_ms,
        )

        # Refresh Postgres logs occasionally (every ~3s)
        if int(time.monotonic()) % 3 == 0:
            await self._refresh_postgres_container_logs()

        host = infra.get("host") or {}
        diagnostics = evaluate_bottlenecks_and_failures(
            host=host,
            load=load,
            haproxy=haproxy_stats,
            instances=probed_instances_list,
            database=db_metrics,
        )

        frame = self.comparison_tracker.extract_frame(
            host=host,
            load=load,
            instances=probed_instances_list,
            database=db_metrics,
        )
        self.comparison_tracker.on_tick(frame)

        learning = build_learning_mode_payload(
            host=host,
            load=load,
            haproxy=haproxy_stats,
            instances=probed_instances_list,
            database=db_metrics,
            diagnostics=diagnostics,
        )

        all_containers = infra.get("containers") or []
        running_containers_count = sum(1 for c in all_containers if c.get("running"))
        healthy_instances_count = sum(1 for i in probed_instances_list if i.get("ready"))

        self._latest_state = {
            "timestamp": utc_iso_ms(),
            "experiment": {
                "id": self.experiment_id,
                "name": self.experiment_name,
                "created_at": self.experiment_created_at,
                "status": load.get("status", "IDLE"),
                "duration_sec": load.get("elapsed_sec", 0.0),
                "healthy_instances": healthy_instances_count,
                "total_api_instances": len(probed_instances_list),
                "max_api_replicas": infra.get("max_api_replicas", 5),
                "running_containers": running_containers_count,
                "total_containers": len(all_containers),
                "allocated_app_cpu": host.get("sum_app_cpu_quotas", 0.0),
                "allocated_app_memory_mib": host.get("sum_app_memory_limits_mib", 0.0),
                "load_mode": (load.get("config") or {}).get("mode", "constant"),
                "bottleneck_hypothesis": diagnostics["hypothesis"],
            },
            "host": host,
            "load_generator": load,
            "haproxy": haproxy_stats,
            "instances": probed_instances_list,
            "containers": all_containers,
            "database": db_metrics,
            "diagnostics": diagnostics,
            "comparison": self.comparison_tracker.snapshot(),
            "learning": learning,
            "last_single_trace": self._last_single_trace,
            "logs": {
                "sample_rate": self.global_log_sample_rate,
                "load_generator": load_logs[-80:],
                "load_balancer": self.haproxy.recent_logs(80),
                "api_instances": list(self._api_logs)[-100:],
                "database": list(self._db_logs)[-50:],
                "infrastructure": list(self._infra_events)[-100:],
            },
        }

    def get_state(self) -> dict[str, Any]:
        return self._latest_state

    # ==================== Instance Scaling & Lifecycle ====================

    async def launch_instance(
        self,
        *,
        cpu_limit: float = 0.5,
        memory_limit_mib: int = 256,
        uvicorn_workers: int = 1,
        db_pool_max_size: int = 20,
    ) -> dict[str, Any]:
        async with self._scale_lock:
            curr_healthy = int(
                (self._latest_state.get("experiment") or {}).get("healthy_instances", 1)
            )
            self.comparison_tracker.begin_scaling_event(
                action="SCALE_OUT",
                instance_id="pending",
                expected_healthy_count=curr_healthy + 1,
            )

            created = await self._infra_request(
                "POST",
                "/internal/instances",
                json_body={
                    "cpu_limit": cpu_limit,
                    "memory_limit_mib": memory_limit_mib,
                    "uvicorn_workers": uvicorn_workers,
                    "db_pool_max_size": db_pool_max_size,
                },
            )
            iid = str(created["instance_id"])
            ip = str(created.get("ip_address") or iid)
            self.record_infra_event(
                "INSTANCE_CREATED",
                f"Created {iid} ({created.get('container_id')}) with {created.get('allocated_cpu_cores')} vCPU, {created.get('allocated_memory_mib')} MiB, workers={uvicorn_workers}, pool={db_pool_max_size}",
                instance_id=iid,
            )

            # Wait for /health/ready before registering in HAProxy so zero requests drop during boot
            assert self._http is not None
            ready = False
            for _ in range(30):
                try:
                    async with self._http.get(
                        f"http://{ip}:8000/health/ready",
                        timeout=aiohttp.ClientTimeout(total=1.0),
                    ) as resp:
                        if resp.status == 200:
                            ready = True
                            break
                except Exception:
                    pass
                await asyncio.sleep(0.5)

            await self.haproxy.register_backend_server(iid, ip, 8000)
            self.record_infra_event(
                "HAPROXY_BACKEND_REGISTERED",
                f"Registered {iid} ({ip}:8000) in HAProxy round-robin pool (initial_ready={ready})",
                instance_id=iid,
            )
            await self._collect_full_state_once()
            return created

    async def drain_instance(self, instance_id: str) -> dict[str, Any]:
        async with self._scale_lock:
            curr_healthy = int(
                (self._latest_state.get("experiment") or {}).get("healthy_instances", 1)
            )
            self.comparison_tracker.begin_scaling_event(
                action="DRAIN",
                instance_id=instance_id,
                expected_healthy_count=max(0, curr_healthy - 1),
            )
            resp = await self.haproxy.drain_backend_server(instance_id)
            # Also notify the FastAPI instance itself
            inst = next(
                (i for i in self._latest_state.get("instances", []) if i["instance_id"] == instance_id),
                None,
            )
            if inst and inst.get("running") and inst.get("ip_address"):
                try:
                    assert self._http is not None
                    await self._http.patch(
                        f"http://{inst['ip_address']}:8000/internal/config",
                        json={"draining": True},
                        timeout=aiohttp.ClientTimeout(total=1.5),
                    )
                except Exception:
                    pass
            self.record_infra_event(
                "INSTANCE_DRAINING",
                f"Draining active connections from {instance_id} in HAProxy ({resp or 'OK'})",
                instance_id=instance_id,
            )
            await self._collect_full_state_once()
            return {"instance_id": instance_id, "status": "DRAINING"}

    async def mutate_instance(self, instance_id: str, action: str) -> dict[str, Any]:
        async with self._scale_lock:
            curr_healthy = int(
                (self._latest_state.get("experiment") or {}).get("healthy_instances", 1)
            )
            if action in ("stop", "kill", "remove"):
                self.comparison_tracker.begin_scaling_event(
                    action=action.upper(),
                    instance_id=instance_id,
                    expected_healthy_count=max(0, curr_healthy - 1),
                )
            elif action == "start":
                self.comparison_tracker.begin_scaling_event(
                    action="START_INSTANCE",
                    instance_id=instance_id,
                    expected_healthy_count=curr_healthy + 1,
                )

            if action == "remove":
                # Graceful connection draining prior to removal!
                try:
                    await self.haproxy.drain_backend_server(instance_id)
                    for _ in range(10):
                        assert self._http is not None
                        st = await self.haproxy.fetch_stats(self._http)
                        srv = (st.get("servers") or {}).get(instance_id) or {}
                        if int(srv.get("current_sessions") or 0) == 0:
                            break
                        await asyncio.sleep(0.3)
                    await self.haproxy.disable_backend_server(instance_id)
                except Exception:
                    pass
            elif action == "stop":
                try:
                    await self.haproxy.drain_backend_server(instance_id)
                    await asyncio.sleep(0.4)
                    await self.haproxy.disable_backend_server(instance_id)
                except Exception:
                    pass

            result = await self._infra_request(
                "POST", f"/internal/instances/{instance_id}/{action}"
            )

            if action in ("start", "restart"):
                ip = str(result.get("ip_address") or instance_id)
                assert self._http is not None
                for _ in range(25):
                    try:
                        async with self._http.get(
                            f"http://{ip}:8000/health/ready",
                            timeout=aiohttp.ClientTimeout(total=1.0),
                        ) as r:
                            if r.status == 200:
                                break
                    except Exception:
                        pass
                    await asyncio.sleep(0.4)
                try:
                    await self.haproxy.register_backend_server(instance_id, ip, 8000)
                except Exception:
                    pass

            self.record_infra_event(
                f"INSTANCE_{action.upper()}",
                f"Executed {action.upper()} on {instance_id}",
                instance_id=instance_id,
                error_type="ManualFaultInjection" if action == "kill" else None,
            )
            await self._collect_full_state_once()
            return result

    async def set_experimental_cpu_workload(
        self, cpu_burn_ms: float, instance_id: str | None = None
    ) -> dict[str, Any]:
        assert self._http is not None
        targets = [
            i
            for i in self._latest_state.get("instances", [])
            if i.get("running") and (instance_id is None or i["instance_id"] == instance_id)
        ]
        updated: list[str] = []
        for inst in targets:
            ip = inst.get("ip_address") or inst["instance_id"]
            try:
                async with self._http.patch(
                    f"http://{ip}:8000/internal/config",
                    json={"cpu_burn_ms": cpu_burn_ms},
                    timeout=aiohttp.ClientTimeout(total=2.0),
                ) as resp:
                    if resp.status == 200:
                        updated.append(str(inst["instance_id"]))
            except Exception:
                pass
        self.record_infra_event(
            "EXPERIMENTAL_WORKLOAD_TOGGLED",
            f"Set experimental CPU burn workload to {cpu_burn_ms} ms/req on {updated or 'no running instances'}",
        )
        await self._collect_full_state_once()
        return {"cpu_burn_ms": cpu_burn_ms, "updated_instances": updated}

    async def set_log_sample_rate(self, sample_rate: float) -> dict[str, Any]:
        rate = min(1.0, max(0.0, float(sample_rate)))
        self.global_log_sample_rate = rate
        self.haproxy.log_sample_rate = rate
        try:
            await self._load_request("PATCH", "/config", json_body={"log_sample_rate": rate})
        except Exception:
            pass
        assert self._http is not None
        for inst in self._latest_state.get("instances", []):
            if inst.get("running") and inst.get("ip_address"):
                try:
                    await self._http.patch(
                        f"http://{inst['ip_address']}:8000/internal/config",
                        json={"log_sample_rate": rate},
                        timeout=aiohttp.ClientTimeout(total=1.5),
                    )
                except Exception:
                    pass
        return {"log_sample_rate": rate}

    # ==================== Database Fault Injection ====================

    async def mutate_database(self, action: str) -> dict[str, Any]:
        res = await self._infra_request("POST", f"/internal/database/{action}")
        if action in ("stop", "restart"):
            await self.db_monitor.reset_pool_on_error()
        self.record_infra_event(
            f"DATABASE_{action.upper()}",
            f"Manual fault injection: executed {action.upper()} on PostgreSQL container",
            instance_id="postgres",
            error_type="ManualFaultInjection" if action == "stop" else None,
        )
        await self._collect_full_state_once()
        return res

    # ==================== Load & Experiment Controls ====================

    async def load_action(
        self, action: str, payload: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        if action == "start":
            res = await self._load_request("POST", "/start", json_body=payload)
            self.record_infra_event("EXPERIMENT_STARTED", f"Started traffic for {self.experiment_id}")
        elif action == "pause":
            res = await self._load_request("POST", "/pause")
            self.record_infra_event("EXPERIMENT_PAUSED", "Paused load generation")
        elif action == "resume":
            res = await self._load_request("POST", "/resume")
            self.record_infra_event("EXPERIMENT_RESUMED", "Resumed load generation")
        elif action in ("stop", "emergency_stop"):
            res = await self._load_request("POST", "/stop")
            self.record_infra_event(
                "EMERGENCY_STOP" if action == "emergency_stop" else "EXPERIMENT_STOPPED",
                "Stopped all generated traffic (experiment data preserved)",
            )
        elif action == "reset":
            res = await self._load_request("POST", "/reset")
            self._experiments_history.appendleft(
                {
                    "id": self.experiment_id,
                    "name": self.experiment_name,
                    "archived_at": datetime.now(timezone.utc).isoformat(),
                }
            )
            self.experiment_id = f"exp-{uuid.uuid4().hex[:8]}"
            self.experiment_created_at = datetime.now(timezone.utc).isoformat()
            self.record_infra_event(
                "EXPERIMENT_RESET",
                f"Reset experiment counters -> new ID {self.experiment_id} (database rows untouched)",
            )
        elif action == "config":
            res = await self._load_request("PATCH", "/config", json_body=payload or {})
            self.record_infra_event("LOAD_CONFIG_APPLIED", f"Applied live load config: {payload}")
        else:
            raise ValueError(f"Unknown load action {action}")

        await self._collect_full_state_once()
        return res

    # ==================== Single Request 9-Stage Lifecycle Tracer ====================

    async def trace_single_request(
        self,
        *,
        customer_id: int | None = None,
        agent_id: int | None = None,
        rating: int | None = None,
    ) -> dict[str, Any]:
        assert self._http is not None
        correlation_id = f"trace-{uuid.uuid4().hex[:12]}"
        req_uuid = uuid.uuid4()

        t_gen_mono = time.perf_counter()
        gen_utc = datetime.now(timezone.utc)
        payload = {
            "request_id": str(req_uuid),
            "customer_id": customer_id if customer_id is not None else random.randint(1, 1_000_000),
            "agent_id": agent_id if agent_id is not None else random.randint(1, 100_000),
            "rating": rating if rating is not None else random.randint(1, 5),
        }

        t_disp_mono = time.perf_counter()
        disp_utc = datetime.now(timezone.utc)
        headers = {
            "X-Trace-Lifecycle": "true",
            "X-Correlation-ID": correlation_id,
        }

        http_status: int | None = None
        resp_body: dict[str, Any] = {}
        instance_id = "unknown"
        error_msg: str | None = None

        try:
            async with self._http.post(
                self.haproxy_target_url,
                json=payload,
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=8.0),
            ) as resp:
                http_status = resp.status
                instance_id = resp.headers.get("X-Instance-ID", "unknown")
                rj = await resp.json(content_type=None)
                if isinstance(rj, dict):
                    resp_body = rj
        except Exception as exc:
            error_msg = f"{type(exc).__name__}: {exc}"

        t_resp_mono = time.perf_counter()
        resp_utc = datetime.now(timezone.utc)

        # Stage 9: Verify directly in PostgreSQL
        verified_record: dict[str, Any] | None = None
        verify_err: str | None = None
        t_ver0 = time.perf_counter()
        try:
            verified_record = await self.db_monitor.get_record_by_request_id(req_uuid)
        except Exception as exc:
            verify_err = f"{type(exc).__name__}: {exc}"
        t_ver1 = time.perf_counter()
        ver_utc = datetime.now(timezone.utc)

        app_trace = resp_body.get("trace") or {}
        prep_ms = round((t_disp_mono - t_gen_mono) * 1000.0, 3)
        roundtrip_ms = round((t_resp_mono - t_disp_mono) * 1000.0, 3)
        verify_ms = round((t_ver1 - t_ver0) * 1000.0, 3)
        total_e2e_ms = round((t_ver1 - t_gen_mono) * 1000.0, 3)

        val_ms = float(app_trace.get("validation_ms") or 0.0)
        acq_ms = float(app_trace.get("acquire_ms") or 0.0)
        sql_ms = float(app_trace.get("sql_exec_ms") or 0.0)
        tx_total_ms = float(app_trace.get("tx_total_ms") or 0.0)
        commit_ms = round(max(0.0, tx_total_ms - sql_ms), 3)
        app_total_ms = float(app_trace.get("total_app_ms") or 0.0)
        net_lb_overhead_ms = round(max(0.0, roundtrip_ms - app_total_ms), 3)

        stages = [
            {
                "stage": 1,
                "name": "Request generated",
                "timestamp": gen_utc.isoformat(),
                "duration_ms": prep_ms,
                "status": "OK",
                "detail": f"UUID {req_uuid} | agent={payload['agent_id']} | customer={payload['customer_id']} | rating={payload['rating']}",
            },
            {
                "stage": 2,
                "name": "Request dispatched via HAProxy",
                "timestamp": disp_utc.isoformat(),
                "duration_ms": round(net_lb_overhead_ms / 2.0, 3),
                "status": "OK" if error_msg is None else "FAILED",
                "detail": f"POST {self.haproxy_target_url} (correlation_id={correlation_id})",
            },
            {
                "stage": 3,
                "name": "Application received request",
                "timestamp": app_trace.get("received_utc"),
                "duration_ms": 0.0,
                "status": "OK" if app_trace else ("FAILED" if error_msg or (http_status and http_status >= 500) else "N/A"),
                "detail": f"Routed by HAProxy to instance {instance_id}",
            },
            {
                "stage": 4,
                "name": "Validation completed",
                "timestamp": app_trace.get("validated_utc"),
                "duration_ms": round(val_ms, 3),
                "status": "OK" if app_trace else "N/A",
                "detail": "Pydantic schema check: UUID valid, rating in [1..5]",
            },
            {
                "stage": 5,
                "name": "Database connection acquired",
                "timestamp": app_trace.get("acquired_utc"),
                "duration_ms": round(acq_ms, 3),
                "status": "OK" if app_trace.get("acquired_utc") else "FAILED",
                "detail": f"Acquired connection from {instance_id} asyncpg pool",
            },
            {
                "stage": 6,
                "name": "SQL INSERT executed",
                "timestamp": app_trace.get("sql_executed_utc"),
                "duration_ms": round(sql_ms, 3),
                "status": "OK" if app_trace.get("sql_executed_utc") else "FAILED",
                "detail": "INSERT INTO ratings ... ON CONFLICT (request_id) DO NOTHING RETURNING *",
            },
            {
                "stage": 7,
                "name": "Transaction committed",
                "timestamp": app_trace.get("committed_utc"),
                "duration_ms": commit_ms,
                "status": "OK" if app_trace.get("committed_utc") else "FAILED",
                "detail": "PostgreSQL WAL transaction COMMIT acknowledged prior to HTTP 201",
            },
            {
                "stage": 8,
                "name": "HTTP response received",
                "timestamp": resp_utc.isoformat(),
                "duration_ms": round(net_lb_overhead_ms / 2.0, 3),
                "status": "OK" if http_status in (200, 201) else "FAILED",
                "detail": f"HTTP {http_status} from {instance_id} (round-trip={roundtrip_ms} ms)"
                if http_status
                else f"Transport failure: {error_msg}",
            },
            {
                "stage": 9,
                "name": "Record verified in PostgreSQL",
                "timestamp": ver_utc.isoformat(),
                "duration_ms": verify_ms,
                "status": "OK" if verified_record is not None else "FAILED",
                "detail": (
                    f"Verified row id={verified_record['id']} stored by {verified_record['instance_id']}"
                    if verified_record
                    else (verify_err or "Row not found in ratings table")
                ),
            },
        ]

        trace_result = {
            "correlation_id": correlation_id,
            "request_id": str(req_uuid),
            "payload": payload,
            "http_status": http_status,
            "handled_by_instance": instance_id,
            "roundtrip_ms": roundtrip_ms,
            "total_lifecycle_ms": total_e2e_ms,
            "verified_in_postgres": verified_record is not None,
            "verified_record": verified_record,
            "stages": stages,
        }
        self._last_single_trace = trace_result
        self.record_infra_event(
            "SINGLE_REQUEST_TRACED",
            f"Traced single request {req_uuid} via {instance_id}: HTTP {http_status}, total={total_e2e_ms} ms, verified={verified_record is not None}",
            instance_id=instance_id,
        )
        return trace_result

    def export_experiment_report(self) -> dict[str, Any]:
        state = self.get_state()
        return {
            "exported_at": datetime.now(timezone.utc).isoformat(),
            "experiment": state.get("experiment"),
            "host": state.get("host"),
            "load_generator": state.get("load_generator"),
            "haproxy": state.get("haproxy"),
            "instances": state.get("instances"),
            "database": state.get("database"),
            "diagnostics": state.get("diagnostics"),
            "scaling_comparisons": state.get("comparison"),
        }


orchestrator = LabOrchestrator()
