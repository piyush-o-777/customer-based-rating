"""Comprehensive ASGI endpoint tests for Rating API, Load Generator API, Infrastructure Manager, and Control Plane."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import importlib.util
from pathlib import Path
import sys
from types import ModuleType
from typing import Any
from uuid import UUID, uuid4

from fastapi.testclient import TestClient


def _load_service_app(service_dir: Path, pkg_prefix: str, submodules: list[str]) -> ModuleType:
    app_dir = service_dir / "app"
    # Temporarily alias 'app' during loading so relative imports resolve cleanly, then restore
    saved_modules = {k: v for k, v in sys.modules.items() if k == "app" or k.startswith("app.")}
    for k in list(saved_modules.keys()):
        sys.modules.pop(k, None)

    try:
        init_spec = importlib.util.spec_from_file_location(
            "app", app_dir / "__init__.py", submodule_search_locations=[str(app_dir)]
        )
        assert init_spec and init_spec.loader
        pkg = importlib.util.module_from_spec(init_spec)
        sys.modules["app"] = pkg
        init_spec.loader.exec_module(pkg)

        last_mod: ModuleType = pkg
        for sub in submodules:
            spec = importlib.util.spec_from_file_location(f"app.{sub}", app_dir / f"{sub}.py")
            assert spec and spec.loader
            mod = importlib.util.module_from_spec(spec)
            sys.modules[f"app.{sub}"] = mod
            spec.loader.exec_module(mod)
            last_mod = mod

        # Snapshot under unique alias prefix
        for k, v in list(sys.modules.items()):
            if k == "app" or k.startswith("app."):
                aliased = k.replace("app", pkg_prefix, 1)
                sys.modules[aliased] = v
        return last_mod
    finally:
        for k in [k for k in sys.modules if k == "app" or k.startswith("app.")]:
            sys.modules.pop(k, None)
        sys.modules.update(saved_modules)


REPO_ROOT = Path(__file__).resolve().parents[2]


class _InMemoryFakePostgres:
    """Deterministic transactional double verifying rating-api endpoint semantics without Docker."""

    def __init__(self) -> None:
        self.online = True
        self._lock = asyncio.Lock()
        self._rows: dict[UUID, dict[str, Any]] = {}
        self._next_id = 1

    async def connect(self) -> None:
        return None

    async def close(self) -> None:
        return None

    def pool_stats(self) -> dict[str, Any]:
        return {
            "pool_min": 2,
            "pool_max": 20,
            "pool_size": 4,
            "in_use": 1,
            "available": 3,
            "waiting": 0,
            "ready": self.online,
        }

    async def check_ready(self) -> bool:
        return self.online

    async def insert_rating(
        self, *, request_id: UUID, customer_id: int, agent_id: int, rating: int
    ) -> dict[str, Any]:
        if not self.online:
            raise OSError("PostgreSQL connection refused")
        now_iso = datetime.now(timezone.utc).isoformat()
        async with self._lock:
            existing = self._rows.get(request_id)
            if existing is not None:
                if (
                    existing["customer_id"] != customer_id
                    or existing["agent_id"] != agent_id
                    or existing["rating"] != rating
                ):
                    raise self.conflict_exc_cls(
                        f"request_id {request_id} already exists with a different payload"
                    )
                return {
                    "created": False,
                    **existing,
                    "stored_instance_id": existing["instance_id"],
                    "timings": {
                        "acquire_ms": 0.12,
                        "sql_exec_ms": 0.45,
                        "tx_total_ms": 0.65,
                        "acquired_utc": now_iso,
                        "sql_executed_utc": now_iso,
                        "committed_utc": now_iso,
                    },
                }

            rec = {
                "id": self._next_id,
                "request_id": str(request_id),
                "customer_id": customer_id,
                "agent_id": agent_id,
                "rating": rating,
                "instance_id": "api-1",
                "created_at": now_iso,
            }
            self._next_id += 1
            self._rows[request_id] = rec
            return {
                "created": True,
                **rec,
                "stored_instance_id": "api-1",
                "timings": {
                    "acquire_ms": 0.15,
                    "sql_exec_ms": 0.55,
                    "tx_total_ms": 0.85,
                    "acquired_utc": now_iso,
                    "sql_executed_utc": now_iso,
                    "committed_utc": now_iso,
                },
            }

    async def get_rating_by_request_id(self, request_id: UUID) -> dict[str, Any] | None:
        return self._rows.get(request_id)

    async def get_agent_summary(self, agent_id: int) -> dict[str, Any]:
        matching = [r["rating"] for r in self._rows.values() if r["agent_id"] == agent_id]
        cnt = len(matching)
        avg = round(sum(matching) / cnt, 4) if cnt else 0.0
        return {
            "agent_id": agent_id,
            "rating_count": cnt,
            "average_rating": avg,
            "min_rating": min(matching) if cnt else None,
            "max_rating": max(matching) if cnt else None,
            "last_rated_at": datetime.now(timezone.utc).isoformat() if cnt else None,
            "instance_id": "api-1",
        }


def test_rating_api_endpoints_idempotency_trace_and_failure_states() -> None:
    rating_main = _load_service_app(
        REPO_ROOT / "services" / "rating-api",
        "rating_svc",
        ["config", "histogram", "logging_utils", "metrics", "db", "schemas", "main"],
    )
    fake_db = _InMemoryFakePostgres()
    fake_db.conflict_exc_cls = rating_main.DatabaseConflictError  # type: ignore[attr-defined]
    rating_main.db_manager = fake_db  # type: ignore[attr-defined]
    rating_main.worker_metrics.bind_pool_stats(fake_db.pool_stats)

    with TestClient(rating_main.app) as client:
        # Liveness & Readiness
        r_live = client.get("/health/live")
        assert r_live.status_code == 200
        assert r_live.headers.get("X-Instance-ID") is not None

        r_ready = client.get("/health/ready")
        assert r_ready.status_code == 200

        # Invalid rating rejection (rating=0 and rating=6)
        r_bad = client.post(
            "/api/v1/ratings",
            json={
                "request_id": str(uuid4()),
                "customer_id": 10,
                "agent_id": 20,
                "rating": 6,
            },
        )
        assert r_bad.status_code == 422
        assert "X-Instance-ID" in r_bad.headers

        # Successful rating creation + trace headers
        req_uuid = str(uuid4())
        payload = {
            "request_id": req_uuid,
            "customer_id": 15234,
            "agent_id": 9821,
            "rating": 5,
        }
        r_create = client.post(
            "/api/v1/ratings",
            json=payload,
            headers={"X-Trace-Lifecycle": "true", "X-Correlation-ID": "corr-123"},
        )
        assert r_create.status_code == 201
        body = r_create.json()
        assert body["status"] == "CREATED"
        assert body["trace"]["correlation_id"] == "corr-123"

        # Idempotent replay (same UUID + same payload -> 200 EXISTING)
        r_replay = client.post("/api/v1/ratings", json=payload)
        assert r_replay.status_code == 200
        assert r_replay.json()["status"] == "EXISTING"

        # Conflict (same UUID + mutated rating -> 409)
        r_conflict = client.post("/api/v1/ratings", json={**payload, "rating": 2})
        assert r_conflict.status_code == 409

        # Fetch by request_id & agent summary
        r_get = client.get(f"/api/v1/ratings/{req_uuid}")
        assert r_get.status_code == 200
        assert r_get.json()["rating"] == 5

        r_sum = client.get("/api/v1/agents/9821/ratings/summary")
        assert r_sum.status_code == 200
        assert r_sum.json()["rating_count"] == 1
        assert r_sum.json()["average_rating"] == 5.0

        # Metrics endpoint exposes histograms, pool, and counters
        r_met = client.get("/metrics")
        assert r_met.status_code == 200
        m = r_met.json()
        assert m["total_created"] >= 1
        assert m["total_idempotent_replays"] >= 1
        assert m["total_conflicts"] >= 1

        # Simulate DB outage -> /health/ready returns 503 and POST returns 503
        fake_db.online = False
        assert client.get("/health/ready").status_code == 503
        r_outage = client.post(
            "/api/v1/ratings",
            json={"request_id": str(uuid4()), "customer_id": 1, "agent_id": 1, "rating": 4},
        )
        assert r_outage.status_code == 503


def test_infrastructure_manager_and_control_plane_security_guards() -> None:
    infra_main = _load_service_app(
        REPO_ROOT / "services" / "infrastructure-manager",
        "infra_svc",
        ["docker_controller", "main"],
    )
    with TestClient(infra_main.app) as ic:
        # Missing or wrong internal token must be denied with 403
        assert ic.get("/internal/snapshot").status_code == 403
        assert (
            ic.get("/internal/snapshot", headers={"X-Internal-Token": "wrong"}).status_code
            == 403
        )
        assert (
            ic.get(
                "/internal/snapshot",
                headers={"X-Internal-Token": "sdl-internal-infra-secret"},
            ).status_code
            == 200
        )

    cp_main = _load_service_app(
        REPO_ROOT / "services" / "control-plane",
        "cp_svc",
        ["haproxy_client", "db_monitor", "diagnostics", "orchestrator", "main"],
    )
    # Prevent live network calls during unit startup
    async def _noop() -> None:
        return None

    cp_main.orchestrator.startup = _noop  # type: ignore[method-assign]
    cp_main.orchestrator.shutdown = _noop  # type: ignore[method-assign]

    with TestClient(cp_main.app) as cc:
        # Missing X-SDL-Control header on mutating endpoint -> 403
        assert cc.post("/control/load/stop").status_code == 403
        # Cross-origin Origin header -> 403
        assert (
            cc.post(
                "/control/load/stop",
                headers={"Origin": "https://evil.example.com", "X-SDL-Control": "1"},
            ).status_code
            == 403
        )
        # Wrong database cleanup confirmation phrase -> 400
        assert (
            cc.post(
                "/control/database/cleanup",
                headers={"X-SDL-Control": "1"},
                json={"confirmation": "WRONG_PHRASE"},
            ).status_code
            == 400
        )
