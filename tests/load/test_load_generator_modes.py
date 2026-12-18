"""Live tests for Load Generator runtime rate changes, pause/resume, bounded concurrency, and duplicate mode."""

from __future__ import annotations

import asyncio
import urllib.request

import aiohttp
import pytest

CONTROL_BASE = "http://localhost:8090"
CTRL_HEADERS = {"X-SDL-Control": "1", "Content-Type": "application/json"}


def _stack_reachable() -> bool:
    try:
        with urllib.request.urlopen(f"{CONTROL_BASE}/health", timeout=2) as r:
            return r.status == 200
    except Exception:
        return False


pytestmark = pytest.mark.skipif(
    not _stack_reachable(),
    reason="Live Docker stack is not running on localhost:8090",
)


def test_load_generator_hot_rate_change_pause_resume_and_duplicate_mode() -> None:
    async def _run() -> None:
        async with aiohttp.ClientSession() as session:
            await session.post(f"{CONTROL_BASE}/control/load/stop", headers=CTRL_HEADERS)
            await session.post(f"{CONTROL_BASE}/control/load/reset", headers=CTRL_HEADERS)

            # Start at 50 RPS with bounded max_concurrency=25
            async with session.post(
                f"{CONTROL_BASE}/control/load/start",
                headers=CTRL_HEADERS,
                json={"mode": "constant", "target_rps": 50, "max_concurrency": 25},
            ) as r:
                assert r.status == 200

            await asyncio.sleep(1.5)

            # Hot-update rate to 120 RPS without stopping
            async with session.patch(
                f"{CONTROL_BASE}/control/load/config",
                headers=CTRL_HEADERS,
                json={"target_rps": 120, "max_concurrency": 40},
            ) as r:
                assert r.status == 200
                st = await r.json()
                assert st["status"] == "RUNNING"
                assert st["configured_target_rps"] == 120.0
                assert st["in_flight_requests"] <= 40

            # Pause & verify status=PAUSED and scheduled count freezes
            async with session.post(
                f"{CONTROL_BASE}/control/load/pause", headers=CTRL_HEADERS
            ) as r:
                assert r.status == 200
                paused_snap = await r.json()
                assert paused_snap["status"] == "PAUSED"

            await asyncio.sleep(1.0)
            async with session.get(f"{CONTROL_BASE}/control/metrics") as r:
                m1 = (await r.json())["load_generator"]["total_scheduled"]
            await asyncio.sleep(1.0)
            async with session.get(f"{CONTROL_BASE}/control/metrics") as r:
                m2 = (await r.json())["load_generator"]["total_scheduled"]
            assert m2 == m1, "Scheduled counter should not advance while PAUSED"

            # Resume in Duplicate Mode (80% duplicates) to exercise idempotent HTTP 200 replays
            await session.patch(
                f"{CONTROL_BASE}/control/load/config",
                headers=CTRL_HEADERS,
                json={"mode": "duplicate", "duplicate_percentage": 80.0, "target_rps": 100},
            )
            async with session.post(
                f"{CONTROL_BASE}/control/load/resume", headers=CTRL_HEADERS
            ) as r:
                assert r.status == 200
                assert (await r.json())["status"] == "RUNNING"

            await asyncio.sleep(2.2)
            await session.post(f"{CONTROL_BASE}/control/load/stop", headers=CTRL_HEADERS)

            async with session.get(f"{CONTROL_BASE}/control/metrics") as r:
                lg = (await r.json())["load_generator"]
                assert lg["total_idempotent_replays"] > 0
                assert lg["total_committed_writes"] > 0

    asyncio.run(_run())
