"""HAProxy Runtime Socket controller, CSV statistics collector, and UDP syslog receiver."""

from __future__ import annotations

import asyncio
from collections import deque
import csv
from datetime import datetime, timezone
import io
import os
import random
import re
import time
from typing import Any

import aiohttp

# Matches HAProxy httplog format:
# ... rating_api_nodes/api-1 0/0/1/4/5 201 245 - - ---- ... "POST /api/v1/ratings HTTP/1.1"
_HAPROXY_LOG_RE = re.compile(
    r"rating_api_nodes/(?P<server>[A-Za-z0-9_<>-]+)\s+"
    r"(?P<tq>-?\d+)/(?P<tw>-?\d+)/(?P<tc>-?\d+)/(?P<tr>-?\d+)/(?P<tt>-?\d+)\s+"
    r"(?P<status>\d{3})\s+\d+.*?"
    r'"(?P<method>[A-Z]+)\s+(?P<path>\S+)\s+HTTP/[^"]+"'
)


def utc_iso_ms() -> str:
    now = datetime.now(timezone.utc)
    return now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond // 1000:03d}Z"


class _SyslogUDPProtocol(asyncio.DatagramProtocol):
    def __init__(self, handler: Any) -> None:
        self._handler = handler

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        try:
            text = data.decode("utf-8", errors="replace").strip()
            if text:
                self._handler(text)
        except Exception:
            pass


class HAProxyController:
    """Interacts with HAProxy Runtime TCP API (:9999), CSV stats (:8404), and UDP syslog (:5514)."""

    def __init__(self) -> None:
        self.host = os.getenv("HAPROXY_HOST", "haproxy")
        self.http_port = int(os.getenv("HAPROXY_HTTP_PORT", "8080"))
        self.stats_url = os.getenv(
            "HAPROXY_STATS_CSV_URL", "http://haproxy:8404/stats;csv"
        )
        self.runtime_port = int(os.getenv("HAPROXY_RUNTIME_PORT", "9999"))
        self.syslog_port = int(os.getenv("SYSLOG_UDP_PORT", "5514"))

        self.log_sample_rate: float = 0.05
        self._log_seq: int = 0
        self._logs: deque[dict[str, Any]] = deque(maxlen=300)
        self._udp_transport: asyncio.BaseTransport | None = None

        self._prev_mono: float | None = None
        self._prev_stot: dict[str, int] = {}

    async def start_syslog_listener(self) -> None:
        loop = asyncio.get_running_loop()
        try:
            transport, _ = await loop.create_datagram_endpoint(
                lambda: _SyslogUDPProtocol(self._handle_syslog_line),
                local_addr=("0.0.0.0", self.syslog_port),
            )
            self._udp_transport = transport
        except OSError:
            pass

    def stop_syslog_listener(self) -> None:
        if self._udp_transport is not None:
            self._udp_transport.close()
            self._udp_transport = None

    def _handle_syslog_line(self, line: str) -> None:
        m = _HAPROXY_LOG_RE.search(line)
        if m:
            server = m.group("server")
            status = int(m.group("status"))
            tt_ms = float(m.group("tt"))
            method = m.group("method")
            path = m.group("path")
            if path.startswith("/health"):
                return
            is_error = status >= 400 or server == "<NOSRV>"
            if not is_error and self.log_sample_rate < 1.0:
                if random.random() > self.log_sample_rate:
                    return
            self._log_seq += 1
            self._logs.append(
                {
                    "id": f"lb-{self._log_seq}",
                    "timestamp": utc_iso_ms(),
                    "source": "haproxy",
                    "instance_id": server if server != "<NOSRV>" else "haproxy",
                    "request_id": None,
                    "event_type": "LB_HTTP_ERROR" if is_error else "LB_ROUTED",
                    "http_method": method,
                    "http_status": status,
                    "processing_duration_ms": tt_ms,
                    "db_duration_ms": None,
                    "error_type": f"HTTP_{status}" if is_error else None,
                    "level": "ERROR" if is_error else "INFO",
                    "message": f"{method} {path} -> {server} [{status}] total={tt_ms}ms",
                }
            )
        elif "Server rating_api_nodes/" in line or "ALERT" in line or "WARNING" in line:
            # Always keep backend health transition syslog messages!
            self._log_seq += 1
            clean_msg = line.split(": ", 1)[-1] if ": " in line else line
            is_down = "is DOWN" in line or "no server available" in line.lower()
            self._logs.append(
                {
                    "id": f"lb-{self._log_seq}",
                    "timestamp": utc_iso_ms(),
                    "source": "haproxy",
                    "instance_id": "haproxy",
                    "request_id": None,
                    "event_type": "LB_BACKEND_STATE",
                    "http_method": None,
                    "http_status": None,
                    "processing_duration_ms": None,
                    "db_duration_ms": None,
                    "error_type": "BackendDown" if is_down else None,
                    "level": "ERROR" if is_down else "INFO",
                    "message": clean_msg,
                }
            )

    def recent_logs(self, limit: int = 120) -> list[dict[str, Any]]:
        return list(self._logs)[-limit:]

    async def send_runtime_command(self, command: str) -> str:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(self.host, self.runtime_port),
            timeout=3.0,
        )
        try:
            writer.write((command.strip() + "\n").encode("utf-8"))
            await writer.drain()
            raw = await asyncio.wait_for(reader.read(8192), timeout=3.0)
            return raw.decode("utf-8", errors="replace").strip()
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass

    async def register_backend_server(self, instance_id: str, ip_address: str, port: int = 8000) -> dict[str, str]:
        addr_resp = await self.send_runtime_command(
            f"set server rating_api_nodes/{instance_id} addr {ip_address} port {port}"
        )
        state_resp = await self.send_runtime_command(
            f"set server rating_api_nodes/{instance_id} state ready"
        )
        return {"addr_response": addr_resp, "state_response": state_resp}

    async def drain_backend_server(self, instance_id: str) -> str:
        return await self.send_runtime_command(
            f"set server rating_api_nodes/{instance_id} state drain"
        )

    async def disable_backend_server(self, instance_id: str) -> str:
        return await self.send_runtime_command(
            f"set server rating_api_nodes/{instance_id} state maint"
        )

    async def fetch_stats(self, session: aiohttp.ClientSession) -> dict[str, Any]:
        now_mono = time.monotonic()
        try:
            async with session.get(
                self.stats_url, timeout=aiohttp.ClientTimeout(total=1.5)
            ) as resp:
                if resp.status != 200:
                    return {"available": False, "reason": f"HTTP {resp.status}", "servers": {}}
                csv_text = await resp.text()
        except Exception as exc:
            return {"available": False, "reason": type(exc).__name__, "servers": {}}

        lines = [ln.lstrip("# ") if idx == 0 else ln for idx, ln in enumerate(csv_text.splitlines()) if ln.strip()]
        reader = csv.DictReader(io.StringIO("\n".join(lines)))

        dt = (now_mono - self._prev_mono) if (self._prev_mono and now_mono > self._prev_mono) else 1.0
        frontend_summary: dict[str, Any] = {}
        servers: dict[str, dict[str, Any]] = {}
        new_stot: dict[str, int] = {}

        def _int(row: dict[str, Any], key: str) -> int:
            val = row.get(key, "")
            try:
                return int(val) if val else 0
            except ValueError:
                return 0

        for row in reader:
            pxname = row.get("pxname", "")
            svname = row.get("svname", "")
            if pxname == "http_front" and svname == "FRONTEND":
                stot = _int(row, "stot")
                prev_f = self._prev_stot.get("FRONTEND", stot)
                rps = round(max(0, stot - prev_f) / dt, 2) if self._prev_mono else 0.0
                new_stot["FRONTEND"] = stot
                frontend_summary = {
                    "status": row.get("status", "OPEN"),
                    "current_sessions": _int(row, "scur"),
                    "total_requests": stot,
                    "requests_per_sec": rps,
                    "hrsp_2xx": _int(row, "hrsp_2xx"),
                    "hrsp_4xx": _int(row, "hrsp_4xx"),
                    "hrsp_5xx": _int(row, "hrsp_5xx"),
                    "request_errors": _int(row, "ereq"),
                }
            elif pxname == "rating_api_nodes" and svname not in ("FRONTEND", "BACKEND"):
                stot = _int(row, "stot")
                prev_s = self._prev_stot.get(svname, stot)
                rps = round(max(0, stot - prev_s) / dt, 2) if self._prev_mono else 0.0
                new_stot[svname] = stot
                servers[svname] = {
                    "instance_id": svname,
                    "status": row.get("status", "MAINT"),
                    "check_status": row.get("check_status", ""),
                    "current_sessions": _int(row, "scur"),
                    "total_requests": stot,
                    "requests_per_sec": rps,
                    "hrsp_2xx": _int(row, "hrsp_2xx"),
                    "hrsp_4xx": _int(row, "hrsp_4xx"),
                    "hrsp_5xx": _int(row, "hrsp_5xx"),
                    "connection_errors": _int(row, "econ"),
                    "response_errors": _int(row, "eresp"),
                    "avg_response_time_ms": _int(row, "rtime"),
                    "weight": _int(row, "weight"),
                }

        self._prev_mono = now_mono
        self._prev_stot = new_stot

        # Calculate actual traffic distribution percentages across active/historical backend slots
        total_routed = sum(s["total_requests"] for s in servers.values())
        total_rate = sum(s["requests_per_sec"] for s in servers.values())
        for s in servers.values():
            s["traffic_share_total_pct"] = (
                round((s["total_requests"] / total_routed) * 100.0, 2)
                if total_routed > 0
                else 0.0
            )
            s["traffic_share_live_pct"] = (
                round((s["requests_per_sec"] / total_rate) * 100.0, 2)
                if total_rate > 0
                else 0.0
            )

        active_up = sum(1 for s in servers.values() if s["status"].startswith("UP"))
        return {
            "available": True,
            "active_backends": active_up,
            "total_routed_requests": total_routed,
            "frontend": frontend_summary,
            "servers": servers,
        }
