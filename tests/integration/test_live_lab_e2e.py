"""End-to-End Integration & Horizontal Scaling Smoke Tests against the live Docker stack."""

from __future__ import annotations

import asyncio
import time
import urllib.request
import uuid

import aiohttp
import pytest

HAPROXY_BASE = "http://localhost:8080"
CONTROL_BASE = "http://localhost:8090"
FRONTEND_BASE = "http://localhost:3000"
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


def test_dashboard_and_health_endpoints() -> None:
    with urllib.request.urlopen(f"{FRONTEND_BASE}/", timeout=5) as r:
        html = r.read().decode("utf-8")
        assert r.status == 200
        assert "System Design Lab" in html

    with urllib.request.urlopen(f"{HAPROXY_BASE}/health/live", timeout=3) as r:
        assert r.status == 200
        assert r.headers.get("X-Instance-ID") is not None


def test_rating_validation_idempotency_and_concurrent_duplicates() -> None:
    async def _run() -> None:
        async with aiohttp.ClientSession() as session:
            # 1. Invalid rating rejection (rating=9 -> HTTP 422)
            bad_payload = {
                "request_id": str(uuid.uuid4()),
                "customer_id": 500,
                "agent_id": 42,
                "rating": 9,
            }
            async with session.post(f"{HAPROXY_BASE}/api/v1/ratings", json=bad_payload) as r:
                assert r.status == 422
                assert r.headers.get("X-Instance-ID")

            # 2. Valid rating insertion -> HTTP 201 CREATED
            req_id = str(uuid.uuid4())
            good_payload = {
                "request_id": req_id,
                "customer_id": 15234,
                "agent_id": 9821,
                "rating": 5,
            }
            async with session.post(f"{HAPROXY_BASE}/api/v1/ratings", json=good_payload) as r:
                assert r.status == 201
                body = await r.json()
                assert body["status"] == "CREATED"
                assert body["request_id"] == req_id
                assert body["instance_id"] == r.headers.get("X-Instance-ID")

            # 3. Verify record exists in PostgreSQL via GET /api/v1/ratings/{request_id} & summary
            async with session.get(f"{HAPROXY_BASE}/api/v1/ratings/{req_id}") as r:
                assert r.status == 200
                rec = await r.json()
                assert rec["rating"] == 5 and rec["agent_id"] == 9821

            async with session.get(f"{HAPROXY_BASE}/api/v1/agents/9821/ratings/summary") as r:
                assert r.status == 200
                summ = await r.json()
                assert summ["rating_count"] >= 1
                assert 1.0 <= summ["average_rating"] <= 5.0

            # 4. Exact duplicate replay -> HTTP 200 EXISTING
            async with session.post(f"{HAPROXY_BASE}/api/v1/ratings", json=good_payload) as r:
                assert r.status == 200
                dup_body = await r.json()
                assert dup_body["status"] == "EXISTING"

            # 5. Conflicting payload on existing request_id -> HTTP 409 Conflict
            conflict_payload = {**good_payload, "rating": 1}
            async with session.post(f"{HAPROXY_BASE}/api/v1/ratings", json=conflict_payload) as r:
                assert r.status == 409

            # 6. 16 concurrent duplicate requests with identical brand-new request_id
            race_id = str(uuid.uuid4())
            race_payload = {
                "request_id": race_id,
                "customer_id": 7777,
                "agent_id": 8888,
                "rating": 4,
            }

            async def _submit_once() -> int:
                async with session.post(f"{HAPROXY_BASE}/api/v1/ratings", json=race_payload) as resp:
                    await resp.read()
                    return resp.status

            statuses = await asyncio.gather(*[_submit_once() for _ in range(16)])
            assert statuses.count(201) == 1
            assert statuses.count(200) == 15

    asyncio.run(_run())


def test_single_request_9_stage_trace_and_resource_limits() -> None:
    async def _run() -> None:
        async with aiohttp.ClientSession() as session:
            # Verify enforced Docker limits on api-1
            async with session.get(f"{CONTROL_BASE}/control/instances") as r:
                assert r.status == 200
                data = await r.json()
                api1 = next(i for i in data["instances"] if i["instance_id"] == "api-1")
                assert api1["allocated_cpu_cores"] == 0.5
                assert api1["allocated_memory_mib"] == 256.0
                assert api1["restart_policy"] == "no"

            # Verify 9-stage single request tracer
            async with session.post(
                f"{CONTROL_BASE}/control/trace-single-request",
                headers=CTRL_HEADERS,
                json={"customer_id": 123, "agent_id": 456, "rating": 5},
            ) as r:
                assert r.status == 200
                tr = await r.json()
                assert tr["http_status"] == 201
                assert tr["verified_in_postgres"] is True
                assert len(tr["stages"]) == 9

    asyncio.run(_run())


def test_end_to_end_horizontal_scaling_kill_and_db_recovery_smoke() -> None:
    """Executes the full 10-step smoke workflow + DB outage recovery against live Docker."""

    async def _run() -> None:
        async with aiohttp.ClientSession() as session:
            # Ensure clean start state (stop load & remove any leftover api-2..N)
            await session.post(f"{CONTROL_BASE}/control/load/stop", headers=CTRL_HEADERS)
            await session.post(f"{CONTROL_BASE}/control/load/reset", headers=CTRL_HEADERS)
            async with session.get(f"{CONTROL_BASE}/control/instances") as r:
                inst_data = await r.json()
                for inst in inst_data["instances"]:
                    if inst["instance_id"] != "api-1":
                        await session.delete(
                            f"{CONTROL_BASE}/control/instances/{inst['instance_id']}",
                            headers=CTRL_HEADERS,
                        )

            # Start continuous traffic at 80 RPS
            async with session.post(
                f"{CONTROL_BASE}/control/load/start",
                headers=CTRL_HEADERS,
                json={"mode": "constant", "target_rps": 80, "max_concurrency": 100},
            ) as r:
                assert r.status == 200

            await asyncio.sleep(2.5)

            # Launch second replica (api-2) while traffic is actively flowing!
            async with session.post(
                f"{CONTROL_BASE}/control/instances",
                headers=CTRL_HEADERS,
                json={
                    "cpu_limit": 0.5,
                    "memory_limit_mib": 256,
                    "uvicorn_workers": 1,
                    "db_pool_max_size": 20,
                },
            ) as r:
                assert r.status == 200
                created = await r.json()
                second_id = created["instance_id"]
                assert second_id == "api-2"

            # Let traffic flow across both instances for 3.5 seconds
            await asyncio.sleep(3.5)

            async with session.get(f"{CONTROL_BASE}/control/metrics") as r:
                metrics = await r.json()
                dist = metrics["load_generator"]["instance_distribution"]
                assert dist.get("api-1", 0) > 0, f"Expected api-1 traffic, got {dist}"
                assert dist.get("api-2", 0) > 0, f"Expected api-2 traffic, got {dist}"

            # Kill api-2 (SIGKILL) while traffic continues, verify api-1 keeps serving!
            async with session.post(
                f"{CONTROL_BASE}/control/instances/api-2/kill", headers=CTRL_HEADERS
            ) as r:
                assert r.status == 200

            await asyncio.sleep(2.5)
            async with session.get(f"{CONTROL_BASE}/control/metrics") as r:
                m_after_kill = await r.json()
                before_succ = m_after_kill["load_generator"]["total_successful"]

            await asyncio.sleep(2.0)
            async with session.get(f"{CONTROL_BASE}/control/metrics") as r:
                m_surviving = await r.json()
                after_succ = m_surviving["load_generator"]["total_successful"]
                assert after_succ > before_succ, "Surviving instance api-1 must continue committing requests!"

            # Stop traffic and reconcile database records
            await session.post(f"{CONTROL_BASE}/control/load/stop", headers=CTRL_HEADERS)
            async with session.post(
                f"{CONTROL_BASE}/control/database/reconcile", headers=CTRL_HEADERS
            ) as r:
                assert r.status == 200
                rec = await r.json()
                assert rec["exact_total_records"] == rec["exact_unique_request_ids"]
                assert rec["exact_total_records"] >= after_succ

            # Reset experiment counters and confirm database rows were NOT deleted!
            await session.post(f"{CONTROL_BASE}/control/load/reset", headers=CTRL_HEADERS)
            async with session.post(
                f"{CONTROL_BASE}/control/database/reconcile", headers=CTRL_HEADERS
            ) as r:
                rec_after_reset = await r.json()
                assert rec_after_reset["exact_total_records"] == rec["exact_total_records"]

            # Cleanly remove api-2
            async with session.delete(
                f"{CONTROL_BASE}/control/instances/api-2", headers=CTRL_HEADERS
            ) as r:
                assert r.status == 200

            # Test Database outage & automatic recovery
            async with session.post(
                f"{CONTROL_BASE}/control/database/stop", headers=CTRL_HEADERS
            ) as r:
                assert r.status == 200
            await asyncio.sleep(2.0)

            # Control plane remains operational while DB is stopped, and API readiness reports 503
            async with session.get(f"{CONTROL_BASE}/control/status") as r:
                assert r.status == 200
            async with session.get(f"{HAPROXY_BASE}/health/ready") as r:
                assert r.status == 503

            # Restart PostgreSQL and wait for readiness recovery
            async with session.post(
                f"{CONTROL_BASE}/control/database/start", headers=CTRL_HEADERS
            ) as r:
                assert r.status == 200

            recovered = False
            deadline = time.monotonic() + 25.0
            while time.monotonic() < deadline:
                async with session.get(f"{HAPROXY_BASE}/health/ready") as r:
                    if r.status == 200:
                        recovered = True
                        break
                await asyncio.sleep(1.0)
            assert recovered, "api-1 /health/ready did not recover after PostgreSQL restart"

    asyncio.run(_run())
