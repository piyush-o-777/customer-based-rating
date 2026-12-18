"""Allowlisted Docker Engine API controller and real-time cgroup telemetry collector."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import time
from typing import Any
from urllib.parse import quote

import aiohttp

PROJECT_LABEL_KEY = "com.sdl.project"
PROJECT_LABEL_VAL = "customer-rating-lab"
ROLE_LABEL_KEY = "com.sdl.role"
INSTANCE_LABEL_KEY = "com.sdl.instance_id"


def _parse_host_cpu_ticks() -> tuple[int, int] | None:
    stat_path = Path("/proc/stat")
    if not stat_path.exists():
        return None
    try:
        first = stat_path.read_text(encoding="utf-8").splitlines()[0]
        parts = first.split()
        if parts[0] != "cpu":
            return None
        nums = [int(x) for x in parts[1:9]]
        idle = nums[3] + (nums[4] if len(nums) > 4 else 0)
        total = sum(nums)
        return total, idle
    except (OSError, ValueError, IndexError):
        return None


def _parse_host_meminfo_mib() -> tuple[float, float] | None:
    mem_path = Path("/proc/meminfo")
    if not mem_path.exists():
        return None
    try:
        vals: dict[str, int] = {}
        for line in mem_path.read_text(encoding="utf-8").splitlines():
            if ":" in line:
                k, rest = line.split(":", 1)
                toks = rest.strip().split()
                if toks:
                    vals[k] = int(toks[0])
        total_kb = vals.get("MemTotal", 0)
        avail_kb = vals.get("MemAvailable", vals.get("MemFree", 0))
        if total_kb <= 0:
            return None
        total_mib = total_kb / 1024.0
        used_mib = max(0.0, (total_kb - avail_kb) / 1024.0)
        return round(total_mib, 2), round(used_mib, 2)
    except (OSError, ValueError):
        return None


def _parse_iso_uptime_sec(started_at: str | None, running: bool) -> float:
    if not running or not started_at or started_at.startswith("0001-"):
        return 0.0
    try:
        # Trim nanoseconds to microseconds for fromisoformat compatibility
        clean = started_at.replace("Z", "+00:00")
        if "." in clean:
            head, tail = clean.split(".", 1)
            tz_idx = max(tail.find("+"), tail.find("-"))
            if tz_idx != -1:
                frac = tail[:tz_idx][:6]
                tz_part = tail[tz_idx:]
                clean = f"{head}.{frac}{tz_part}"
        dt = datetime.fromisoformat(clean)
        return round(max(0.0, (datetime.now(timezone.utc) - dt).total_seconds()), 1)
    except ValueError:
        return 0.0


@dataclass(slots=True)
class _PrevSample:
    mono: float
    cpu_ns: int
    throttled_periods: int
    throttled_ns: int
    rx_bytes: int
    tx_bytes: int


class DockerInfrastructureController:
    """Strictly scoped Docker Engine client managing only labelled lab containers."""

    def __init__(self) -> None:
        self.socket_path = os.getenv("DOCKER_SOCKET_PATH", "/var/run/docker.sock")
        self.default_api_image = os.getenv("RATING_API_IMAGE", "sdl-rating-api:latest")
        self.default_database_url = os.getenv(
            "RATING_DATABASE_URL",
            "postgresql://sdl_user:sdl_password@postgres:5432/customer_ratings",
        )
        self.max_api_replicas = min(10, max(1, int(os.getenv("MAX_API_REPLICAS", "5"))))
        self.max_cpu_per_instance = float(os.getenv("MAX_INSTANCE_CPU", "4.0"))
        self.max_mem_per_instance_mib = int(os.getenv("MAX_INSTANCE_MEMORY_MIB", "2048"))

        self._session: aiohttp.ClientSession | None = None
        self._lifecycle_lock = asyncio.Lock()
        self._sampler_task: asyncio.Task[None] | None = None

        self._prev_samples: dict[str, _PrevSample] = {}
        self._prev_host_cpu: tuple[int, int] | None = _parse_host_cpu_ticks()
        self._host_cpu_pct: float = 0.0

        self._docker_info: dict[str, Any] = {}
        self._latest_snapshot: dict[str, Any] = {
            "available": False,
            "host": {},
            "containers": [],
            "api_instances": [],
        }

    async def startup(self) -> None:
        if Path(self.socket_path).exists():
            connector = aiohttp.UnixConnector(path=self.socket_path)
            self._session = aiohttp.ClientSession(connector=connector)
            await self._refresh_docker_info()
            await self._sample_once()
        self._sampler_task = asyncio.create_task(self._sampler_loop())

    async def shutdown(self) -> None:
        if self._sampler_task is not None:
            self._sampler_task.cancel()
            try:
                await self._sampler_task
            except asyncio.CancelledError:
                pass
        if self._session is not None:
            await self._session.close()
            self._session = None

    async def _docker_request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        timeout_sec: float = 15.0,
    ) -> tuple[int, Any]:
        if self._session is None:
            if not Path(self.socket_path).exists():
                raise RuntimeError(f"Docker socket not available at {self.socket_path}")
            self._session = aiohttp.ClientSession(
                connector=aiohttp.UnixConnector(path=self.socket_path)
            )
        url = f"http://docker{path}"
        timeout = aiohttp.ClientTimeout(total=timeout_sec)
        async with self._session.request(
            method, url, params=params, json=json_body, timeout=timeout
        ) as resp:
            raw = await resp.read()
            ctype = resp.headers.get("Content-Type", "")
            if "application/json" in ctype and raw:
                try:
                    return resp.status, json.loads(raw.decode("utf-8", errors="replace"))
                except json.JSONDecodeError:
                    return resp.status, raw.decode("utf-8", errors="replace")
            return resp.status, raw.decode("utf-8", errors="replace")

    async def _refresh_docker_info(self) -> None:
        try:
            code, data = await self._docker_request("GET", "/info", timeout_sec=5.0)
            if code == 200 and isinstance(data, dict):
                self._docker_info = data
        except Exception:
            pass

    async def _sampler_loop(self) -> None:
        tick = 0
        while True:
            await asyncio.sleep(1.0)
            tick += 1
            if tick % 10 == 0 or not self._docker_info:
                await self._refresh_docker_info()
            try:
                await self._sample_once()
            except Exception:
                pass

    async def _list_project_containers_raw(self) -> list[dict[str, Any]]:
        filters = json.dumps({"label": [f"{PROJECT_LABEL_KEY}={PROJECT_LABEL_VAL}"]})
        code, data = await self._docker_request(
            "GET", "/containers/json", params={"all": "true", "filters": filters}
        )
        if code != 200 or not isinstance(data, list):
            return []
        return data

    async def _inspect_and_stats(self, container_id: str, is_running: bool) -> dict[str, Any] | None:
        code, detail = await self._docker_request(
            "GET", f"/containers/{container_id}/json", timeout_sec=4.0
        )
        if code != 200 or not isinstance(detail, dict):
            return None

        stats_data: dict[str, Any] = {}
        if is_running:
            s_code, s_body = await self._docker_request(
                "GET",
                f"/containers/{container_id}/stats",
                params={"stream": "false", "one-shot": "true"},
                timeout_sec=4.0,
            )
            if s_code == 200 and isinstance(s_body, dict):
                stats_data = s_body

        return self._extract_container_telemetry(detail, stats_data)

    def _extract_container_telemetry(
        self, detail: dict[str, Any], stats: dict[str, Any]
    ) -> dict[str, Any]:
        cid_full = str(detail.get("Id", ""))
        cid_short = cid_full[:12]
        config = detail.get("Config") or {}
        labels = config.get("Labels") or {}
        host_cfg = detail.get("HostConfig") or {}
        state = detail.get("State") or {}
        net_settings = (detail.get("NetworkSettings") or {}).get("Networks") or {}

        role = str(labels.get(ROLE_LABEL_KEY, "unknown"))
        raw_name = str(detail.get("Name", "")).lstrip("/")
        instance_id = str(labels.get(INSTANCE_LABEL_KEY) or raw_name)
        status = str(state.get("Status", "unknown"))
        running = bool(state.get("Running", False))

        # Parse env configuration map (only non-secret operational settings)
        env_list = config.get("Env") or []
        env_map: dict[str, str] = {}
        for item in env_list:
            if "=" in item:
                k, v = item.split("=", 1)
                if k in (
                    "INSTANCE_ID",
                    "UVICORN_WORKERS",
                    "DB_POOL_MIN_SIZE",
                    "DB_POOL_MAX_SIZE",
                    "DB_POOL_ACQUIRE_TIMEOUT_SEC",
                    "DB_STATEMENT_TIMEOUT_MS",
                    "EXPERIMENTAL_CPU_BURN_MS",
                ):
                    env_map[k] = v

        # Effective resource limits enforced by Docker Engine
        nano_cpus = int(host_cfg.get("NanoCpus") or 0)
        host_ncpu = max(1, int(self._docker_info.get("NCPU") or 1))
        allocated_cpu_cores = round(nano_cpus / 1e9, 3) if nano_cpus > 0 else float(host_ncpu)
        cpu_limit_enforced = nano_cpus > 0

        mem_limit_bytes = int(host_cfg.get("Memory") or 0)
        mem_swap_bytes = int(host_cfg.get("MemorySwap") or 0)
        host_mem_bytes = int(self._docker_info.get("MemTotal") or 0)
        effective_mem_limit_bytes = mem_limit_bytes if mem_limit_bytes > 0 else host_mem_bytes
        allocated_mem_mib = round(effective_mem_limit_bytes / (1024.0 * 1024.0), 2)
        swap_supported = bool(self._docker_info.get("SwapLimit", True))
        if not swap_supported:
            swap_status = "unsupported_by_host_kernel"
        elif mem_limit_bytes > 0 and mem_swap_bytes == mem_limit_bytes:
            swap_status = "disabled_enforced (MemorySwap == Memory)"
        elif mem_swap_bytes == -1:
            swap_status = "unlimited_swap"
        else:
            swap_status = f"configured ({round(mem_swap_bytes / (1024 * 1024), 1)} MiB)"

        # Extract container IP on project bridge network
        ip_address = ""
        network_names = list(net_settings.keys())
        for net_obj in net_settings.values():
            if isinstance(net_obj, dict) and net_obj.get("IPAddress"):
                ip_address = str(net_obj["IPAddress"])
                break

        # Compute CPU, throttling, memory, and network rates from monotonic deltas
        now_mono = time.monotonic()
        raw_cpu_cores = 0.0
        raw_cpu_docker_pct = 0.0
        cpu_quota_util_pct = 0.0
        throttled_periods_total = 0
        throttled_periods_delta = 0
        throttled_time_ms_delta = 0.0
        mem_usage_mib = 0.0
        mem_util_pct = 0.0
        rx_rate_bps = 0.0
        tx_rate_bps = 0.0

        if running and stats:
            cpu_stats = stats.get("cpu_stats") or {}
            cpu_usage = cpu_stats.get("cpu_usage") or {}
            total_cpu_ns = int(cpu_usage.get("total_usage") or 0)
            throttling = cpu_stats.get("throttling_data") or {}
            throttled_periods_total = int(throttling.get("throttled_periods") or 0)
            throttled_ns_total = int(throttling.get("throttled_time") or 0)

            mem_stats = stats.get("memory_stats") or {}
            raw_mem_usage = int(mem_stats.get("usage") or 0)
            mem_detail = mem_stats.get("stats") or {}
            inactive_file = int(mem_detail.get("inactive_file") or 0)
            working_set_bytes = max(0, raw_mem_usage - inactive_file)
            mem_usage_mib = round(working_set_bytes / (1024.0 * 1024.0), 2)
            if allocated_mem_mib > 0:
                mem_util_pct = round((mem_usage_mib / allocated_mem_mib) * 100.0, 2)

            networks = stats.get("networks") or {}
            rx_total = 0
            tx_total = 0
            if isinstance(networks, dict):
                for iface in networks.values():
                    if isinstance(iface, dict):
                        rx_total += int(iface.get("rx_bytes") or 0)
                        tx_total += int(iface.get("tx_bytes") or 0)

            prev = self._prev_samples.get(cid_full)
            if prev is not None and now_mono > prev.mono:
                dt = now_mono - prev.mono
                d_cpu_ns = max(0, total_cpu_ns - prev.cpu_ns)
                raw_cpu_cores = round(d_cpu_ns / (dt * 1_000_000_000.0), 4)
                raw_cpu_docker_pct = round(raw_cpu_cores * 100.0, 2)
                if allocated_cpu_cores > 0:
                    cpu_quota_util_pct = round(
                        (raw_cpu_cores / allocated_cpu_cores) * 100.0, 2
                    )
                throttled_periods_delta = max(0, throttled_periods_total - prev.throttled_periods)
                throttled_time_ms_delta = round(
                    max(0, throttled_ns_total - prev.throttled_ns) / 1_000_000.0, 2
                )
                rx_rate_bps = round(max(0, rx_total - prev.rx_bytes) / dt, 1)
                tx_rate_bps = round(max(0, tx_total - prev.tx_bytes) / dt, 1)

            self._prev_samples[cid_full] = _PrevSample(
                mono=now_mono,
                cpu_ns=total_cpu_ns,
                throttled_periods=throttled_periods_total,
                throttled_ns=throttled_ns_total,
                rx_bytes=rx_total,
                tx_bytes=tx_total,
            )
        else:
            self._prev_samples.pop(cid_full, None)

        return {
            "container_id": cid_short,
            "container_id_full": cid_full,
            "container_name": raw_name,
            "instance_id": instance_id,
            "role": role,
            "image": str(config.get("Image", "")),
            "status": status,
            "running": running,
            "ip_address": ip_address,
            "networks": network_names,
            "uptime_sec": _parse_iso_uptime_sec(state.get("StartedAt"), running),
            "started_at": state.get("StartedAt"),
            "finished_at": state.get("FinishedAt"),
            "restart_count": int(detail.get("RestartCount") or 0),
            "exit_code": int(state.get("ExitCode") or 0),
            "oom_killed": bool(state.get("OOMKilled", False)),
            "restart_policy": str((host_cfg.get("RestartPolicy") or {}).get("Name") or "no"),
            "cpu_limit_enforced": cpu_limit_enforced,
            "allocated_cpu_cores": allocated_cpu_cores,
            "raw_cpu_cores": raw_cpu_cores,
            "raw_cpu_docker_pct": raw_cpu_docker_pct,
            "cpu_quota_utilization_pct": cpu_quota_util_pct,
            "throttled_periods_total": throttled_periods_total,
            "throttled_periods_delta": throttled_periods_delta,
            "throttled_time_ms_delta": throttled_time_ms_delta,
            "memory_limit_enforced": mem_limit_bytes > 0,
            "allocated_memory_mib": allocated_mem_mib,
            "memory_usage_mib": mem_usage_mib,
            "memory_utilization_pct": mem_util_pct,
            "swap_setting": swap_status,
            "network_rx_bytes_per_sec": rx_rate_bps,
            "network_tx_bytes_per_sec": tx_rate_bps,
            "env": env_map,
        }

    async def _sample_once(self) -> None:
        # Host CPU utilization delta from /proc/stat
        curr_ticks = _parse_host_cpu_ticks()
        if curr_ticks is not None and self._prev_host_cpu is not None:
            d_total = curr_ticks[0] - self._prev_host_cpu[0]
            d_idle = curr_ticks[1] - self._prev_host_cpu[1]
            if d_total > 0:
                self._host_cpu_pct = round(max(0.0, (1.0 - (d_idle / d_total)) * 100.0), 2)
        self._prev_host_cpu = curr_ticks

        raw_list = await self._list_project_containers_raw()
        tasks = [
            self._inspect_and_stats(
                str(item["Id"]), str(item.get("State", "")).lower() == "running"
            )
            for item in raw_list
            if item.get("Id")
        ]
        results = await asyncio.gather(*tasks, return_exceptions=True)
        containers = [r for r in results if isinstance(r, dict)]
        containers.sort(key=lambda c: (str(c["role"]), str(c["instance_id"])))

        api_instances = [c for c in containers if c["role"] == "rating-api"]
        running_apis = [c for c in api_instances if c["running"]]

        logical_cpus = max(1, int(self._docker_info.get("NCPU") or 1))
        docker_mem_total_mib = round(
            int(self._docker_info.get("MemTotal") or 0) / (1024.0 * 1024.0), 2
        )
        meminfo = _parse_host_meminfo_mib()
        host_total_mib = meminfo[0] if meminfo else docker_mem_total_mib
        host_used_mib = meminfo[1] if meminfo else 0.0
        host_mem_util_pct = (
            round((host_used_mib / host_total_mib) * 100.0, 2) if host_total_mib > 0 else 0.0
        )

        sum_app_cpu_quotas = round(
            sum(float(c["allocated_cpu_cores"]) for c in running_apis), 3
        )
        sum_app_mem_limits_mib = round(
            sum(float(c["allocated_memory_mib"]) for c in running_apis), 2
        )

        os_name = str(self._docker_info.get("OperatingSystem") or "Linux")
        kernel = str(self._docker_info.get("KernelVersion") or "")
        is_wsl_or_desktop = (
            "microsoft" in kernel.lower()
            or "wsl" in kernel.lower()
            or "docker desktop" in os_name.lower()
        )
        env_kind = "docker_desktop_wsl2_vm" if is_wsl_or_desktop else "native_linux_host"
        env_explanation = (
            "Metrics reflect the Docker Desktop Linux VM (WSL2) resource pool allocated by Windows. "
            "Container CPU/RAM quotas carve slices out of this shared WSL2 VM — adding replicas beyond "
            "the VM's physical/allocated cores causes Linux CFS time-slicing rather than creating new hardware capacity."
            if is_wsl_or_desktop
            else "Metrics reflect the native Linux Docker Engine host kernel CPUs and physical memory."
        )

        overcommit_warnings: list[str] = []
        if sum_app_cpu_quotas > logical_cpus:
            overcommit_warnings.append(
                f"Application CPU quota overcommit: {sum_app_cpu_quotas} vCPU allocated across API replicas exceeds {logical_cpus} host logical CPUs."
            )
        if host_total_mib > 0 and sum_app_mem_limits_mib > host_total_mib * 0.85:
            overcommit_warnings.append(
                f"Application memory limits ({sum_app_mem_limits_mib} MiB) exceed 85% of Docker host memory ({host_total_mib} MiB)."
            )

        self._latest_snapshot = {
            "available": True,
            "sampled_at": datetime.now(timezone.utc).isoformat(),
            "max_api_replicas": self.max_api_replicas,
            "host": {
                "logical_cpus": logical_cpus,
                "total_memory_mib": host_total_mib,
                "used_memory_mib": host_used_mib,
                "available_memory_mib": round(max(0.0, host_total_mib - host_used_mib), 2),
                "host_cpu_utilization_pct": self._host_cpu_pct,
                "host_memory_utilization_pct": host_mem_util_pct,
                "sum_app_cpu_quotas": sum_app_cpu_quotas,
                "sum_app_memory_limits_mib": sum_app_mem_limits_mib,
                "remaining_unallocated_cpu_cores": round(
                    max(0.0, logical_cpus - sum_app_cpu_quotas), 3
                ),
                "cpu_overcommitted": sum_app_cpu_quotas > logical_cpus,
                "memory_overcommitted": (
                    host_total_mib > 0 and sum_app_mem_limits_mib > host_total_mib
                ),
                "overcommit_warnings": overcommit_warnings,
                "operating_system": os_name,
                "kernel_version": kernel,
                "docker_version": str(self._docker_info.get("ServerVersion") or ""),
                "cgroup_version": str(self._docker_info.get("CgroupVersion") or ""),
                "swap_limit_supported": bool(self._docker_info.get("SwapLimit", True)),
                "environment_type": env_kind,
                "environment_explanation": env_explanation,
            },
            "containers": containers,
            "api_instances": api_instances,
        }

    def get_snapshot(self) -> dict[str, Any]:
        return self._latest_snapshot

    async def _resolve_template_from_existing_api(self) -> tuple[str, str]:
        """Discover exact project image and bridge network name from api-1 or existing replicas."""
        await self._sample_once()
        for inst in self._latest_snapshot.get("api_instances", []):
            image = inst.get("image") or self.default_api_image
            nets = inst.get("networks") or []
            if nets:
                return str(image), str(nets[0])
        for c in self._latest_snapshot.get("containers", []):
            nets = c.get("networks") or []
            if nets:
                return self.default_api_image, str(nets[0])
        return self.default_api_image, "sdl-net"

    async def _find_project_container(
        self, identifier: str, *, allowed_roles: set[str]
    ) -> dict[str, Any]:
        await self._sample_once()
        for c in self._latest_snapshot.get("containers", []):
            if identifier in (
                c["instance_id"],
                c["container_id"],
                c["container_id_full"],
                c["container_name"],
            ):
                if c["role"] not in allowed_roles:
                    raise PermissionError(
                        f"Container {identifier} has role={c['role']!r}, which is not permitted for this operation"
                    )
                return c
        raise KeyError(f"Project container {identifier!r} not found")

    async def launch_api_instance(
        self,
        *,
        cpu_limit: float = 0.5,
        memory_limit_mib: int = 256,
        uvicorn_workers: int = 1,
        db_pool_max_size: int = 20,
        db_pool_min_size: int = 2,
    ) -> dict[str, Any]:
        async with self._lifecycle_lock:
            await self._sample_once()
            existing_apis = self._latest_snapshot.get("api_instances", [])
            if len(existing_apis) >= self.max_api_replicas:
                raise ValueError(
                    f"Maximum API replica ceiling ({self.max_api_replicas}) reached. Remove an instance before launching more."
                )

            used_ids = {str(c["instance_id"]) for c in existing_apis}
            slot_num: int | None = None
            for candidate in range(1, 11):
                if f"api-{candidate}" not in used_ids:
                    slot_num = candidate
                    break
            if slot_num is None:
                raise ValueError("No available HAProxy backend slot (api-1 .. api-10)")

            instance_id = f"api-{slot_num}"
            container_name = f"sdl-{instance_id}"
            image_name, network_name = await self._resolve_template_from_existing_api()

            safe_cpu = min(self.max_cpu_per_instance, max(0.1, round(float(cpu_limit), 2)))
            safe_mem_mib = min(self.max_mem_per_instance_mib, max(64, int(memory_limit_mib)))
            safe_workers = min(8, max(1, int(uvicorn_workers)))
            safe_pool_max = min(100, max(1, int(db_pool_max_size)))
            safe_pool_min = min(safe_pool_max, max(1, int(db_pool_min_size)))

            nano_cpus = int(safe_cpu * 1_000_000_000)
            mem_bytes = safe_mem_mib * 1024 * 1024

            create_payload: dict[str, Any] = {
                "Image": image_name,
                "Hostname": instance_id,
                "Env": [
                    f"INSTANCE_ID={instance_id}",
                    f"DATABASE_URL={self.default_database_url}",
                    f"UVICORN_WORKERS={safe_workers}",
                    f"DB_POOL_MIN_SIZE={safe_pool_min}",
                    f"DB_POOL_MAX_SIZE={safe_pool_max}",
                    "DB_POOL_ACQUIRE_TIMEOUT_SEC=5.0",
                    "DB_STATEMENT_TIMEOUT_MS=5000",
                    "PORT=8000",
                ],
                "Labels": {
                    PROJECT_LABEL_KEY: PROJECT_LABEL_VAL,
                    ROLE_LABEL_KEY: "rating-api",
                    INSTANCE_LABEL_KEY: instance_id,
                },
                "HostConfig": {
                    "NanoCpus": nano_cpus,
                    "Memory": mem_bytes,
                    "MemorySwap": mem_bytes,  # Enforce 0 swap where supported
                    "RestartPolicy": {"Name": "no"},
                    "NetworkMode": network_name,
                    "LogConfig": {
                        "Type": "json-file",
                        "Config": {"max-size": "10m", "max-file": "3"},
                    },
                },
                "NetworkingConfig": {
                    "EndpointsConfig": {
                        network_name: {
                            "Aliases": [instance_id],
                        }
                    }
                },
            }

            code, body = await self._docker_request(
                "POST",
                "/containers/create",
                params={"name": container_name},
                json_body=create_payload,
                timeout_sec=20.0,
            )
            if code not in (200, 201) or not isinstance(body, dict):
                raise RuntimeError(f"Docker create failed ({code}): {body}")

            cid = str(body["Id"])
            start_code, start_body = await self._docker_request(
                "POST", f"/containers/{cid}/start", timeout_sec=15.0
            )
            if start_code not in (204, 304):
                raise RuntimeError(f"Docker start failed ({start_code}): {start_body}")

            await self._sample_once()
            created = await self._find_project_container(
                instance_id, allowed_roles={"rating-api"}
            )
            return created

    async def container_lifecycle(
        self,
        identifier: str,
        action: str,
        *,
        allowed_roles: set[str],
    ) -> dict[str, Any]:
        async with self._lifecycle_lock:
            target = await self._find_project_container(identifier, allowed_roles=allowed_roles)
            cid = target["container_id_full"]

            if action == "start":
                code, body = await self._docker_request(
                    "POST", f"/containers/{cid}/start", timeout_sec=15.0
                )
                if code not in (204, 304):
                    raise RuntimeError(f"Start failed ({code}): {body}")
            elif action == "stop":
                code, body = await self._docker_request(
                    "POST", f"/containers/{cid}/stop", params={"t": "5"}, timeout_sec=15.0
                )
                if code not in (204, 304):
                    raise RuntimeError(f"Stop failed ({code}): {body}")
            elif action == "restart":
                code, body = await self._docker_request(
                    "POST", f"/containers/{cid}/restart", params={"t": "3"}, timeout_sec=20.0
                )
                if code != 204:
                    raise RuntimeError(f"Restart failed ({code}): {body}")
            elif action == "kill":
                code, body = await self._docker_request(
                    "POST",
                    f"/containers/{cid}/kill",
                    params={"signal": "SIGKILL"},
                    timeout_sec=10.0,
                )
                if code not in (204, 409):
                    raise RuntimeError(f"Kill failed ({code}): {body}")
            elif action == "remove":
                code, body = await self._docker_request(
                    "DELETE",
                    f"/containers/{cid}",
                    params={"force": "true", "v": "true"},
                    timeout_sec=15.0,
                )
                if code not in (204, 404):
                    raise RuntimeError(f"Remove failed ({code}): {body}")
                await self._sample_once()
                return {"removed": True, "instance_id": target["instance_id"]}
            else:
                raise ValueError(f"Unsupported action {action!r}")

            await self._sample_once()
            return await self._find_project_container(
                target["instance_id"], allowed_roles=allowed_roles
            )

    async def get_container_logs(self, identifier: str, tail: int = 120) -> list[str]:
        target = await self._find_project_container(
            identifier,
            allowed_roles={
                "rating-api",
                "postgres",
                "haproxy",
                "load-generator",
                "control-plane",
            },
        )
        cid = quote(str(target["container_id_full"]))
        code, raw = await self._docker_request(
            "GET",
            f"/containers/{cid}/logs",
            params={"stdout": "true", "stderr": "true", "tail": str(tail), "timestamps": "true"},
            timeout_sec=5.0,
        )
        if code != 200 or not isinstance(raw, str):
            return []
        # Strip Docker 8-byte multiplexed stream header artifacts if present
        cleaned: list[str] = []
        for line in raw.splitlines():
            # Locate ISO timestamp start (202x-)
            idx = line.find("202")
            cleaned.append(line[idx:] if idx > 0 and idx <= 12 else line)
        return cleaned


controller = DockerInfrastructureController()
