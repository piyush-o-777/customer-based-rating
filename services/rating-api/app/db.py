"""Asynchronous PostgreSQL connection pool and rating persistence operations."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import time
from typing import Any
from uuid import UUID

import asyncpg

from .config import settings
from .metrics import worker_metrics


class DatabaseConflictError(Exception):
    """Raised when an existing request_id is resubmitted with a different payload."""


class DatabasePoolManager:
    """Manages asyncpg connection pool, waiting-request counters, and transaction timings."""

    def __init__(self) -> None:
        self.pool: asyncpg.Pool | None = None
        self.waiting_acquisitions: int = 0
        self._init_lock = asyncio.Lock()

    async def connect(self) -> None:
        async with self._init_lock:
            if self.pool is not None:
                return
            self.pool = await asyncpg.create_pool(
                dsn=settings.database_url,
                min_size=settings.db_pool_min_size,
                max_size=settings.db_pool_max_size,
                command_timeout=max(1.0, settings.db_statement_timeout_ms / 1000.0 + 1.0),
                server_settings={
                    "statement_timeout": str(settings.db_statement_timeout_ms),
                    "application_name": f"sdl-rating-api-{settings.instance_id}",
                },
            )

    async def close(self) -> None:
        if self.pool is not None:
            await self.pool.close()
            self.pool = None

    async def ensure_pool(self) -> asyncpg.Pool:
        if self.pool is None:
            await self.connect()
        assert self.pool is not None
        return self.pool

    def pool_stats(self) -> dict[str, Any]:
        if self.pool is None:
            return {
                "pool_min": settings.db_pool_min_size,
                "pool_max": settings.db_pool_max_size,
                "pool_size": 0,
                "in_use": 0,
                "available": 0,
                "waiting": self.waiting_acquisitions,
                "ready": False,
            }
        size = self.pool.get_size()
        idle = self.pool.get_idle_size()
        in_use = max(0, size - idle)
        return {
            "pool_min": self.pool.get_min_size(),
            "pool_max": self.pool.get_max_size(),
            "pool_size": size,
            "in_use": in_use,
            "available": idle,
            "waiting": self.waiting_acquisitions,
            "ready": True,
        }

    async def check_ready(self) -> bool:
        try:
            pool = await asyncio.wait_for(self.ensure_pool(), timeout=1.5)
            async with pool.acquire(timeout=1.0) as conn:
                val = await conn.fetchval("SELECT 1")
                return val == 1
        except Exception:
            return False

    async def insert_rating(
        self,
        *,
        request_id: UUID,
        customer_id: int,
        agent_id: int,
        rating: int,
    ) -> dict[str, Any]:
        """Insert a rating inside an explicit transaction and verify commit before returning."""
        pool = await self.ensure_pool()

        acq_t0 = time.perf_counter()
        self.waiting_acquisitions += 1
        try:
            conn = await pool.acquire(timeout=settings.db_pool_acquire_timeout_sec)
        finally:
            self.waiting_acquisitions = max(0, self.waiting_acquisitions - 1)
        acq_t1 = time.perf_counter()
        acquire_ms = (acq_t1 - acq_t0) * 1000.0
        worker_metrics.db_acquire_latency.observe(acquire_ms)
        acquired_utc = datetime.now(timezone.utc)

        try:
            sql_t0 = time.perf_counter()
            async with conn.transaction():
                row = await conn.fetchrow(
                    """
                    INSERT INTO ratings (request_id, customer_id, agent_id, rating, instance_id)
                    VALUES ($1, $2, $3, $4, $5)
                    ON CONFLICT (request_id) DO NOTHING
                    RETURNING id, request_id, customer_id, agent_id, rating, instance_id, created_at
                    """,
                    request_id,
                    customer_id,
                    agent_id,
                    rating,
                    settings.instance_id,
                )
                sql_executed_utc = datetime.now(timezone.utc)
                sql_exec_ms = (time.perf_counter() - sql_t0) * 1000.0

                if row is not None:
                    created = True
                    record = row
                else:
                    created = False
                    record = await conn.fetchrow(
                        """
                        SELECT id, request_id, customer_id, agent_id, rating, instance_id, created_at
                        FROM ratings
                        WHERE request_id = $1
                        """,
                        request_id,
                    )
                    if record is None:
                        raise RuntimeError("Conflict occurred on request_id but existing row was not found")
                    if (
                        int(record["customer_id"]) != customer_id
                        or int(record["agent_id"]) != agent_id
                        or int(record["rating"]) != rating
                    ):
                        raise DatabaseConflictError(
                            f"request_id {request_id} already exists with a different payload"
                        )

            # Exiting `async with conn.transaction()` guarantees COMMIT succeeded!
            committed_utc = datetime.now(timezone.utc)
            total_db_ms = (time.perf_counter() - sql_t0) * 1000.0
            worker_metrics.db_insert_latency.observe(total_db_ms)

            return {
                "created": created,
                "id": int(record["id"]),
                "request_id": str(record["request_id"]),
                "customer_id": int(record["customer_id"]),
                "agent_id": int(record["agent_id"]),
                "rating": int(record["rating"]),
                "stored_instance_id": str(record["instance_id"]),
                "created_at": record["created_at"].isoformat(),
                "timings": {
                    "acquire_ms": round(acquire_ms, 3),
                    "sql_exec_ms": round(sql_exec_ms, 3),
                    "tx_total_ms": round(total_db_ms, 3),
                    "acquired_utc": acquired_utc.isoformat(),
                    "sql_executed_utc": sql_executed_utc.isoformat(),
                    "committed_utc": committed_utc.isoformat(),
                },
            }
        finally:
            await pool.release(conn)

    async def get_rating_by_request_id(self, request_id: UUID) -> dict[str, Any] | None:
        pool = await self.ensure_pool()
        async with pool.acquire(timeout=settings.db_pool_acquire_timeout_sec) as conn:
            row = await conn.fetchrow(
                """
                SELECT id, request_id, customer_id, agent_id, rating, instance_id, created_at
                FROM ratings
                WHERE request_id = $1
                """,
                request_id,
            )
            if row is None:
                return None
            return {
                "id": int(row["id"]),
                "request_id": str(row["request_id"]),
                "customer_id": int(row["customer_id"]),
                "agent_id": int(row["agent_id"]),
                "rating": int(row["rating"]),
                "instance_id": str(row["instance_id"]),
                "created_at": row["created_at"].isoformat(),
            }

    async def get_agent_summary(self, agent_id: int) -> dict[str, Any]:
        pool = await self.ensure_pool()
        async with pool.acquire(timeout=settings.db_pool_acquire_timeout_sec) as conn:
            row = await conn.fetchrow(
                """
                SELECT
                    COUNT(*)::BIGINT AS rating_count,
                    COALESCE(ROUND(AVG(rating)::NUMERIC, 4), 0)::FLOAT8 AS average_rating,
                    MIN(rating) AS min_rating,
                    MAX(rating) AS max_rating,
                    MAX(created_at) AS last_rated_at
                FROM ratings
                WHERE agent_id = $1
                """,
                agent_id,
            )
            assert row is not None
            return {
                "agent_id": agent_id,
                "rating_count": int(row["rating_count"]),
                "average_rating": float(row["average_rating"]),
                "min_rating": int(row["min_rating"]) if row["min_rating"] is not None else None,
                "max_rating": int(row["max_rating"]) if row["max_rating"] is not None else None,
                "last_rated_at": (
                    row["last_rated_at"].isoformat() if row["last_rated_at"] is not None else None
                ),
                "instance_id": settings.instance_id,
            }

    async def get_leaderboard(
        self,
        *,
        limit: int = 20,
        offset: int = 0,
        order: str = "highest",
        window_minutes: int | None = None,
    ) -> list[dict[str, Any]]:
        pool = await self.ensure_pool()
        sort_dir = "ASC" if order == "lowest" else "DESC"
        async with pool.acquire(timeout=settings.db_pool_acquire_timeout_sec) as conn:
            if window_minutes is not None:
                rows = await conn.fetch(
                    f"""
                    SELECT
                        agent_id,
                        ROUND(AVG(rating)::NUMERIC, 4)::FLOAT8 AS average_rating,
                        COUNT(*)::BIGINT AS rating_count
                    FROM ratings
                    WHERE created_at >= NOW() - ($1::INT * INTERVAL '1 minute')
                    GROUP BY agent_id
                    ORDER BY average_rating {sort_dir}, rating_count DESC, agent_id ASC
                    LIMIT $2 OFFSET $3
                    """,
                    window_minutes,
                    limit,
                    offset,
                )
            else:
                rows = await conn.fetch(
                    f"""
                    SELECT
                        agent_id,
                        ROUND(AVG(rating)::NUMERIC, 4)::FLOAT8 AS average_rating,
                        COUNT(*)::BIGINT AS rating_count
                    FROM ratings
                    GROUP BY agent_id
                    ORDER BY average_rating {sort_dir}, rating_count DESC, agent_id ASC
                    LIMIT $1 OFFSET $2
                    """,
                    limit,
                    offset,
                )
            return [
                {
                    "agent_id": int(r["agent_id"]),
                    "average_rating": float(r["average_rating"]),
                    "rating_count": int(r["rating_count"]),
                }
                for r in rows
            ]


db_manager = DatabasePoolManager()
worker_metrics.bind_pool_stats(db_manager.pool_stats)
