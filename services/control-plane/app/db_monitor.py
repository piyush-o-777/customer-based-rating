"""PostgreSQL live catalog telemetry, record explorer queries, reconciliation, and cleanup."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import os
import time
from typing import Any
from uuid import UUID

import asyncpg


class DatabaseMonitor:
    """Monitors PostgreSQL without expensive full-table COUNT(*) polling."""

    def __init__(self) -> None:
        self.database_url = os.getenv(
            "DATABASE_URL",
            "postgresql://sdl_user:sdl_password@postgres:5432/customer_ratings",
        )
        self.storage_warning_mib = float(os.getenv("DB_STORAGE_WARNING_MIB", "1024"))
        self.pool: asyncpg.Pool | None = None
        self._connect_lock = asyncio.Lock()

        self._prev_mono: float | None = None
        self._prev_tup_ins: int | None = None
        self._prev_db_bytes: int | None = None
        self._prev_commits: int | None = None
        self._prev_rollbacks: int | None = None

        self.last_exact_reconciliation: dict[str, Any] | None = None

    async def _get_pool(self) -> asyncpg.Pool:
        if self.pool is not None:
            return self.pool
        async with self._connect_lock:
            if self.pool is not None:
                return self.pool
            self.pool = await asyncio.wait_for(
                asyncpg.create_pool(
                    dsn=self.database_url,
                    min_size=1,
                    max_size=2,
                    command_timeout=3.0,
                    server_settings={"application_name": "sdl-control-plane-monitor"},
                ),
                timeout=2.0,
            )
            return self.pool

    async def close(self) -> None:
        if self.pool is not None:
            try:
                await asyncio.wait_for(self.pool.close(), timeout=2.0)
            except Exception:
                self.pool.terminate()
            self.pool = None

    async def reset_pool_on_error(self) -> None:
        if self.pool is not None:
            try:
                self.pool.terminate()
            except Exception:
                pass
            self.pool = None
        self._prev_mono = None

    async def collect_metrics(
        self,
        *,
        container_telemetry: dict[str, Any] | None = None,
        app_insert_latency_ms: float | None = None,
        app_acquire_latency_ms: float | None = None,
    ) -> dict[str, Any]:
        now_mono = time.monotonic()
        sampled_utc = datetime.now(timezone.utc).isoformat()

        try:
            pool = await self._get_pool()
            async with pool.acquire(timeout=1.2) as conn:
                row = await conn.fetchrow(
                    """
                    WITH tbl AS (
                        SELECT
                            COALESCE(n_live_tup, 0)::BIGINT AS est_live_tup,
                            COALESCE(n_tup_ins, 0)::BIGINT AS cumulative_inserts,
                            COALESCE(n_tup_del, 0)::BIGINT AS cumulative_deletes
                        FROM pg_stat_user_tables
                        WHERE relname = 'ratings'
                    ),
                    act AS (
                        SELECT
                            COUNT(*) FILTER (WHERE state = 'active')::INT AS active_conns,
                            COUNT(*) FILTER (WHERE state = 'idle')::INT AS idle_conns,
                            COUNT(*) FILTER (WHERE state LIKE 'idle in transaction%')::INT AS idle_in_tx_conns,
                            COUNT(*) FILTER (
                                WHERE state = 'active' AND wait_event_type IS NOT NULL
                                  AND wait_event_type <> 'Activity'
                            )::INT AS waiting_queries
                        FROM pg_stat_activity
                        WHERE datname = current_database()
                    ),
                    lck AS (
                        SELECT COUNT(*) FILTER (WHERE NOT granted)::INT AS lock_waits
                        FROM pg_locks
                    ),
                    dbstat AS (
                        SELECT
                            xact_commit::BIGINT AS xact_commit,
                            xact_rollback::BIGINT AS xact_rollback,
                            deadlocks::BIGINT AS deadlocks
                        FROM pg_stat_database
                        WHERE datname = current_database()
                    ),
                    rel_est AS (
                        SELECT GREATEST(0, reltuples)::BIGINT AS reltuples_est
                        FROM pg_class
                        WHERE relname = 'ratings'
                    )
                    SELECT
                        pg_database_size(current_database())::BIGINT AS db_size_bytes,
                        COALESCE(pg_total_relation_size('public.ratings'::regclass), 0)::BIGINT AS table_total_bytes,
                        COALESCE(pg_relation_size('public.ratings'::regclass), 0)::BIGINT AS table_heap_bytes,
                        COALESCE(pg_indexes_size('public.ratings'::regclass), 0)::BIGINT AS indexes_bytes,
                        current_setting('max_connections')::INT AS max_connections,
                        COALESCE((SELECT est_live_tup FROM tbl), 0)::BIGINT AS est_live_tup,
                        COALESCE((SELECT cumulative_inserts FROM tbl), 0)::BIGINT AS cumulative_inserts,
                        COALESCE((SELECT cumulative_deletes FROM tbl), 0)::BIGINT AS cumulative_deletes,
                        COALESCE((SELECT reltuples_est FROM rel_est), 0)::BIGINT AS reltuples_est,
                        (SELECT active_conns FROM act) AS active_conns,
                        (SELECT idle_conns FROM act) AS idle_conns,
                        (SELECT idle_in_tx_conns FROM act) AS idle_in_tx_conns,
                        (SELECT waiting_queries FROM act) AS waiting_queries,
                        (SELECT lock_waits FROM lck) AS lock_waits,
                        (SELECT xact_commit FROM dbstat) AS xact_commit,
                        (SELECT xact_rollback FROM dbstat) AS xact_rollback,
                        (SELECT deadlocks FROM dbstat) AS deadlocks;
                    """
                )
        except Exception as exc:
            await self.reset_pool_on_error()
            return {
                "available": False,
                "status": "OFFLINE",
                "reason": f"{type(exc).__name__}: {exc}",
                "sampled_at": sampled_utc,
                "container": self._extract_pg_container_fields(container_telemetry),
                "last_exact_reconciliation": self.last_exact_reconciliation,
            }

        assert row is not None
        db_bytes = int(row["db_size_bytes"])
        table_total_bytes = int(row["table_total_bytes"])
        heap_bytes = int(row["table_heap_bytes"])
        idx_bytes = int(row["indexes_bytes"])
        cum_ins = int(row["cumulative_inserts"])
        cum_del = int(row["cumulative_deletes"])
        est_live = max(int(row["est_live_tup"]), max(0, cum_ins - cum_del))
        xact_commit = int(row["xact_commit"])
        xact_rollback = int(row["xact_rollback"])

        inserts_per_sec = 0.0
        disk_growth_mib_per_sec = 0.0
        commits_per_sec = 0.0
        rollbacks_per_sec = 0.0

        if (
            self._prev_mono is not None
            and now_mono > self._prev_mono
            and self._prev_tup_ins is not None
            and self._prev_db_bytes is not None
            and self._prev_commits is not None
            and self._prev_rollbacks is not None
        ):
            dt = now_mono - self._prev_mono
            inserts_per_sec = round(max(0, cum_ins - self._prev_tup_ins) / dt, 2)
            disk_growth_mib_per_sec = round(
                ((db_bytes - self._prev_db_bytes) / (1024.0 * 1024.0)) / dt, 4
            )
            commits_per_sec = round(max(0, xact_commit - self._prev_commits) / dt, 2)
            rollbacks_per_sec = round(max(0, xact_rollback - self._prev_rollbacks) / dt, 2)

        self._prev_mono = now_mono
        self._prev_tup_ins = cum_ins
        self._prev_db_bytes = db_bytes
        self._prev_commits = xact_commit
        self._prev_rollbacks = xact_rollback

        db_size_mib = round(db_bytes / (1024.0 * 1024.0), 2)
        storage_warning = (
            f"Database disk size ({db_size_mib} MiB) exceeds warning threshold ({self.storage_warning_mib} MiB)"
            if db_size_mib >= self.storage_warning_mib
            else None
        )

        return {
            "available": True,
            "status": "ONLINE",
            "reason": None,
            "sampled_at": sampled_utc,
            "estimated_total_records": est_live,
            "count_is_estimated": True,
            "cumulative_tuple_inserts": cum_ins,
            "records_inserted_per_sec": inserts_per_sec,
            "exact_unique_request_ids": (
                self.last_exact_reconciliation["exact_unique_request_ids"]
                if self.last_exact_reconciliation
                else None
            ),
            "last_exact_reconciliation": self.last_exact_reconciliation,
            "storage": {
                "database_size_bytes": db_bytes,
                "database_size_mib": db_size_mib,
                "ratings_total_relation_mib": round(table_total_bytes / (1024.0 * 1024.0), 2),
                "ratings_table_heap_mib": round(heap_bytes / (1024.0 * 1024.0), 2),
                "ratings_indexes_mib": round(idx_bytes / (1024.0 * 1024.0), 2),
                "disk_growth_mib_per_sec": disk_growth_mib_per_sec,
                "storage_warning": storage_warning,
            },
            "connections": {
                "active": int(row["active_conns"]),
                "idle": int(row["idle_conns"]),
                "idle_in_transaction": int(row["idle_in_tx_conns"]),
                "max_connections": int(row["max_connections"]),
                "waiting_queries": int(row["waiting_queries"]),
                "lock_waits": int(row["lock_waits"]),
            },
            "transactions": {
                "commits_total": xact_commit,
                "rollbacks_total": xact_rollback,
                "commits_per_sec": commits_per_sec,
                "rollbacks_per_sec": rollbacks_per_sec,
                "deadlocks": int(row["deadlocks"]),
            },
            "latencies": {
                "avg_insert_latency_ms": app_insert_latency_ms,
                "avg_connection_acquire_latency_ms": app_acquire_latency_ms,
            },
            "container": self._extract_pg_container_fields(container_telemetry),
        }

    def _extract_pg_container_fields(self, c: dict[str, Any] | None) -> dict[str, Any]:
        if not c:
            return {
                "running": False,
                "memory_usage_mib": None,
                "memory_limit_mib": None,
                "memory_utilization_pct": None,
                "cpu_quota_utilization_pct": None,
                "raw_cpu_cores": None,
                "allocated_cpu_cores": None,
            }
        return {
            "running": bool(c.get("running", False)),
            "status": c.get("status"),
            "memory_usage_mib": c.get("memory_usage_mib"),
            "memory_limit_mib": c.get("allocated_memory_mib"),
            "memory_utilization_pct": c.get("memory_utilization_pct"),
            "cpu_quota_utilization_pct": c.get("cpu_quota_utilization_pct"),
            "raw_cpu_cores": c.get("raw_cpu_cores"),
            "allocated_cpu_cores": c.get("allocated_cpu_cores"),
        }

    async def reconcile_exact_counts(self) -> dict[str, Any]:
        t0 = time.perf_counter()
        pool = await self._get_pool()
        async with pool.acquire(timeout=5.0) as conn:
            row = await conn.fetchrow(
                """
                SELECT
                    COUNT(*)::BIGINT AS exact_total_records,
                    COUNT(DISTINCT request_id)::BIGINT AS exact_unique_request_ids,
                    MIN(created_at) AS oldest_record_at,
                    MAX(created_at) AS newest_record_at
                FROM ratings
                """
            )
            by_inst_rows = await conn.fetch(
                """
                SELECT instance_id, COUNT(*)::BIGINT AS cnt
                FROM ratings
                GROUP BY instance_id
                ORDER BY instance_id
                """
            )
        assert row is not None
        duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        result = {
            "exact_total_records": int(row["exact_total_records"]),
            "exact_unique_request_ids": int(row["exact_unique_request_ids"]),
            "duplicates_detected": int(row["exact_total_records"]) - int(row["exact_unique_request_ids"]),
            "records_by_instance": {str(r["instance_id"]): int(r["cnt"]) for r in by_inst_rows},
            "oldest_record_at": (
                row["oldest_record_at"].isoformat() if row["oldest_record_at"] else None
            ),
            "newest_record_at": (
                row["newest_record_at"].isoformat() if row["newest_record_at"] else None
            ),
            "reconciled_at": datetime.now(timezone.utc).isoformat(),
            "query_duration_ms": duration_ms,
        }
        self.last_exact_reconciliation = result
        return result

    async def cleanup_records(self) -> dict[str, Any]:
        pool = await self._get_pool()
        async with pool.acquire(timeout=5.0) as conn:
            await conn.execute("TRUNCATE TABLE ratings RESTART IDENTITY;")
            await conn.execute("SELECT pg_stat_reset_single_table_counters('public.ratings'::regclass);")
        self._prev_tup_ins = 0
        self.last_exact_reconciliation = {
            "exact_total_records": 0,
            "exact_unique_request_ids": 0,
            "duplicates_detected": 0,
            "records_by_instance": {},
            "oldest_record_at": None,
            "newest_record_at": None,
            "reconciled_at": datetime.now(timezone.utc).isoformat(),
            "query_duration_ms": 0.0,
        }
        return self.last_exact_reconciliation

    async def query_recent_records(
        self,
        *,
        limit: int = 50,
        request_id: str | None = None,
        agent_id: int | None = None,
        instance_id: str | None = None,
    ) -> list[dict[str, Any]]:
        pool = await self._get_pool()
        clauses: list[str] = []
        args: list[Any] = []

        if request_id:
            try:
                parsed_uuid = UUID(request_id.strip())
                args.append(parsed_uuid)
                clauses.append(f"request_id = ${len(args)}")
            except ValueError:
                args.append(f"{request_id.strip()}%")
                clauses.append(f"request_id::TEXT ILIKE ${len(args)}")

        if agent_id is not None:
            args.append(agent_id)
            clauses.append(f"agent_id = ${len(args)}")

        if instance_id and instance_id.strip():
            args.append(instance_id.strip())
            clauses.append(f"instance_id = ${len(args)}")

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        args.append(min(200, max(1, limit)))
        sql = f"""
            SELECT id, request_id, customer_id, agent_id, rating, instance_id, created_at
            FROM ratings
            {where_sql}
            ORDER BY id DESC
            LIMIT ${len(args)}
        """
        async with pool.acquire(timeout=2.5) as conn:
            rows = await conn.fetch(sql, *args)
        return [
            {
                "id": int(r["id"]),
                "request_id": str(r["request_id"]),
                "customer_id": int(r["customer_id"]),
                "agent_id": int(r["agent_id"]),
                "rating": int(r["rating"]),
                "instance_id": str(r["instance_id"]),
                "created_at": r["created_at"].isoformat(),
            }
            for r in rows
        ]

    async def get_record_by_request_id(self, request_id: UUID) -> dict[str, Any] | None:
        pool = await self._get_pool()
        async with pool.acquire(timeout=2.0) as conn:
            r = await conn.fetchrow(
                """
                SELECT id, request_id, customer_id, agent_id, rating, instance_id, created_at
                FROM ratings
                WHERE request_id = $1
                """,
                request_id,
            )
            if r is None:
                return None
            return {
                "id": int(r["id"]),
                "request_id": str(r["request_id"]),
                "customer_id": int(r["customer_id"]),
                "agent_id": int(r["agent_id"]),
                "rating": int(r["rating"]),
                "instance_id": str(r["instance_id"]),
                "created_at": r["created_at"].isoformat(),
            }
