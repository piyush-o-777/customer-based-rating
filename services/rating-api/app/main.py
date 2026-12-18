"""FastAPI Customer Support Agent Rating Service."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import time
from typing import Literal
from uuid import UUID

import asyncpg
from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from .config import settings
from .db import DatabaseConflictError, db_manager
from .metrics import worker_metrics
from .schemas import (
    AgentRatingSummaryResponse,
    RatingCreateRequest,
    RatingCreateResponse,
    RatingRecordResponse,
    RuntimeWorkloadPatch,
)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    worker_metrics.start_background_tasks()
    try:
        await db_manager.connect()
        worker_metrics.logs.emit(
            event_type="INSTANCE_STARTED",
            message=f"Rating API worker booted on {settings.instance_id} (pool {settings.db_pool_min_size}..{settings.db_pool_max_size})",
            force=True,
        )
    except Exception as exc:
        worker_metrics.logs.emit(
            event_type="DB_INIT_DEFERRED",
            error_type=type(exc).__name__,
            message=f"Initial PostgreSQL connection failed during boot; will retry on readiness/request: {exc}",
            force=True,
        )
    try:
        yield
    finally:
        worker_metrics.logs.emit(
            event_type="INSTANCE_STOPPING",
            message=f"Rating API worker shutting down on {settings.instance_id}",
            force=True,
        )
        await worker_metrics.stop_background_tasks()
        await db_manager.close()


app = FastAPI(
    title="System Design Lab — Customer Rating API",
    version="1.0.0",
    lifespan=lifespan,
)


@app.middleware("http")
async def instance_header_and_metrics_middleware(request: Request, call_next):
    path = request.url.path
    is_business_endpoint = path.startswith("/api/")

    t0 = time.perf_counter()
    if is_business_endpoint:
        worker_metrics.active_requests += 1
        worker_metrics.total_incoming += 1

    try:
        response: Response = await call_next(request)
    except Exception as exc:
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        if is_business_endpoint:
            worker_metrics.total_completed += 1
            worker_metrics.total_failed += 1
            worker_metrics.status_5xx += 1
            worker_metrics.request_latency.observe(elapsed_ms)
            worker_metrics.logs.emit(
                event_type="UNHANDLED_ERROR",
                http_method=request.method,
                http_status=500,
                processing_duration_ms=elapsed_ms,
                error_type=type(exc).__name__,
                message=str(exc),
                force=True,
            )
        resp = JSONResponse(
            status_code=500,
            content={"detail": "Internal server error", "instance_id": settings.instance_id},
        )
        resp.headers["X-Instance-ID"] = settings.instance_id
        return resp
    finally:
        if is_business_endpoint:
            worker_metrics.active_requests = max(0, worker_metrics.active_requests - 1)

    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    response.headers["X-Instance-ID"] = settings.instance_id

    if is_business_endpoint:
        worker_metrics.total_completed += 1
        worker_metrics.request_latency.observe(elapsed_ms)
        code = response.status_code
        if 200 <= code < 300:
            worker_metrics.total_success += 1
            worker_metrics.status_2xx += 1
        elif 400 <= code < 500:
            worker_metrics.status_4xx += 1
        else:
            worker_metrics.total_failed += 1
            worker_metrics.status_5xx += 1

    return response


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    worker_metrics.total_validation_errors += 1
    worker_metrics.logs.emit(
        event_type="VALIDATION_ERROR",
        http_method=request.method,
        http_status=422,
        error_type="RequestValidationError",
        message=f"Payload validation rejected: {exc.errors()[0].get('msg', 'invalid input') if exc.errors() else 'invalid'}",
    )
    return JSONResponse(
        status_code=422,
        headers={"X-Instance-ID": settings.instance_id},
        content={"detail": exc.errors(), "instance_id": settings.instance_id},
    )


@app.get("/health/live")
async def health_live() -> dict[str, object]:
    return {
        "status": "LIVE",
        "instance_id": settings.instance_id,
        "event_loop_lag_ms": worker_metrics.event_loop_lag_ms,
    }


@app.get("/health/ready")
async def health_ready(response: Response) -> dict[str, object]:
    if worker_metrics.draining:
        response.status_code = 503
        return {"status": "DRAINING", "ready": False, "instance_id": settings.instance_id}

    db_ok = await db_manager.check_ready()
    if not db_ok:
        response.status_code = 503
        return {"status": "DB_UNAVAILABLE", "ready": False, "instance_id": settings.instance_id}

    return {"status": "READY", "ready": True, "instance_id": settings.instance_id}


@app.get("/metrics")
async def get_metrics() -> dict[str, object]:
    return worker_metrics.aggregate_all_workers()


@app.get("/internal/logs")
async def get_internal_logs(limit: int = Query(default=100, ge=1, le=300)) -> dict[str, object]:
    return {
        "instance_id": settings.instance_id,
        "logs": worker_metrics.aggregate_recent_logs(limit=limit),
    }


@app.patch("/internal/config")
async def patch_runtime_config(patch: RuntimeWorkloadPatch) -> dict[str, object]:
    updated = worker_metrics.write_runtime_config(
        cpu_burn_ms=patch.cpu_burn_ms,
        draining=patch.draining,
        log_sample_rate=patch.log_sample_rate,
    )
    worker_metrics.logs.emit(
        event_type="RUNTIME_CONFIG_UPDATED",
        message=f"Updated runtime settings on {settings.instance_id}: {updated}",
        force=True,
    )
    return {"instance_id": settings.instance_id, **updated}


@app.post("/api/v1/ratings", response_model=RatingCreateResponse)
async def create_rating(
    payload: RatingCreateRequest,
    request: Request,
    response: Response,
) -> RatingCreateResponse | JSONResponse:
    t0 = time.perf_counter()
    received_utc = datetime.now(timezone.utc)
    trace_requested = request.headers.get("X-Trace-Lifecycle", "").lower() == "true"
    correlation_id = request.headers.get("X-Correlation-ID")
    validated_utc = datetime.now(timezone.utc)
    validation_ms = (time.perf_counter() - t0) * 1000.0

    # Optional experimental CPU workload (disabled by default: 0.0 ms)
    cpu_burn_elapsed_ms = worker_metrics.execute_optional_cpu_burn(str(payload.request_id))

    try:
        result = await db_manager.insert_rating(
            request_id=payload.request_id,
            customer_id=payload.customer_id,
            agent_id=payload.agent_id,
            rating=payload.rating,
        )
    except DatabaseConflictError as exc:
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        worker_metrics.total_conflicts += 1
        worker_metrics.logs.emit(
            event_type="IDEMPOTENCY_CONFLICT",
            request_id=str(payload.request_id),
            http_method="POST",
            http_status=409,
            processing_duration_ms=elapsed_ms,
            error_type="IdempotencyConflict",
            message=str(exc),
        )
        return JSONResponse(
            status_code=409,
            headers={"X-Instance-ID": settings.instance_id},
            content={
                "detail": str(exc),
                "request_id": str(payload.request_id),
                "instance_id": settings.instance_id,
            },
        )
    except asyncio.TimeoutError:
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        worker_metrics.logs.emit(
            event_type="DB_POOL_EXHAUSTED",
            request_id=str(payload.request_id),
            http_method="POST",
            http_status=503,
            processing_duration_ms=elapsed_ms,
            error_type="PoolAcquireTimeout",
            message=f"Timed out waiting {settings.db_pool_acquire_timeout_sec}s for PostgreSQL connection from pool",
            force=True,
        )
        return JSONResponse(
            status_code=503,
            headers={"X-Instance-ID": settings.instance_id},
            content={
                "detail": "Database connection pool acquisition timed out",
                "instance_id": settings.instance_id,
            },
        )
    except (asyncpg.PostgresError, OSError) as exc:
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        worker_metrics.logs.emit(
            event_type="DATABASE_ERROR",
            request_id=str(payload.request_id),
            http_method="POST",
            http_status=503,
            processing_duration_ms=elapsed_ms,
            error_type=type(exc).__name__,
            message=f"PostgreSQL execution failed: {exc}",
            force=True,
        )
        return JSONResponse(
            status_code=503,
            headers={"X-Instance-ID": settings.instance_id},
            content={
                "detail": f"Database unavailable or query failed: {type(exc).__name__}",
                "instance_id": settings.instance_id,
            },
        )

    total_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    timings = result["timings"]
    db_ms = float(timings["acquire_ms"]) + float(timings["tx_total_ms"])

    if result["created"]:
        response.status_code = 201
        status_label: Literal["CREATED", "EXISTING"] = "CREATED"
        worker_metrics.total_created += 1
    else:
        response.status_code = 200
        status_label = "EXISTING"
        worker_metrics.total_idempotent_replays += 1

    worker_metrics.logs.emit(
        event_type="RATING_COMMITTED" if result["created"] else "RATING_IDEMPOTENT_REPLAY",
        request_id=str(payload.request_id),
        http_method="POST",
        http_status=response.status_code,
        processing_duration_ms=total_ms,
        db_duration_ms=db_ms,
        message=(
            f"Committed rating={payload.rating} for agent={payload.agent_id} by customer={payload.customer_id}"
            if result["created"]
            else f"Idempotent replay for request_id={payload.request_id}"
        ),
        force=trace_requested,
    )

    trace_payload = None
    if trace_requested:
        trace_payload = {
            "correlation_id": correlation_id,
            "instance_id": settings.instance_id,
            "received_utc": received_utc.isoformat(),
            "validated_utc": validated_utc.isoformat(),
            "validation_ms": round(validation_ms, 3),
            "cpu_burn_ms": round(cpu_burn_elapsed_ms, 3),
            **timings,
            "total_app_ms": total_ms,
        }

    return RatingCreateResponse(
        request_id=payload.request_id,
        status=status_label,
        instance_id=settings.instance_id,
        processing_time_ms=total_ms,
        record_id=result["id"],
        stored_instance_id=result["stored_instance_id"],
        created_at=result["created_at"],
        trace=trace_payload,
    )


@app.get("/api/v1/ratings/{request_id}", response_model=RatingRecordResponse)
async def get_rating(request_id: UUID) -> RatingRecordResponse:
    try:
        record = await db_manager.get_rating_by_request_id(request_id)
    except (asyncio.TimeoutError, asyncpg.PostgresError, OSError) as exc:
        raise HTTPException(status_code=503, detail=f"Database error: {type(exc).__name__}") from exc

    if record is None:
        raise HTTPException(status_code=404, detail=f"Rating request_id {request_id} not found")
    return RatingRecordResponse(**record)


@app.get("/api/v1/agents/{agent_id}/ratings/summary", response_model=AgentRatingSummaryResponse)
async def get_agent_ratings_summary(agent_id: int) -> AgentRatingSummaryResponse:
    if agent_id < 1 or agent_id > settings.max_agent_id:
        raise HTTPException(
            status_code=422,
            detail=f"agent_id must be between 1 and {settings.max_agent_id}",
        )
    try:
        summary = await db_manager.get_agent_summary(agent_id)
    except (asyncio.TimeoutError, asyncpg.PostgresError, OSError) as exc:
        raise HTTPException(status_code=503, detail=f"Database error: {type(exc).__name__}") from exc
    return AgentRatingSummaryResponse(**summary)


@app.get("/api/v1/leaderboard")
async def get_leaderboard(
    limit: int = Query(default=20, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    order: Literal["highest", "lowest"] = Query(default="highest"),
    window_minutes: int | None = Query(default=None, ge=1, le=525600),
) -> dict[str, object]:
    try:
        entries = await db_manager.get_leaderboard(
            limit=limit,
            offset=offset,
            order=order,
            window_minutes=window_minutes,
        )
    except (asyncio.TimeoutError, asyncpg.PostgresError, OSError) as exc:
        raise HTTPException(status_code=503, detail=f"Database error: {type(exc).__name__}") from exc
    return {
        "order": order,
        "limit": limit,
        "offset": offset,
        "window_minutes": window_minutes,
        "instance_id": settings.instance_id,
        "entries": entries,
    }
