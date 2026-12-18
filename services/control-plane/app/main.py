"""FastAPI Control Plane REST and Server-Sent Events (SSE) endpoints."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import json
from typing import Any
from urllib.parse import urlparse
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from .orchestrator import orchestrator

ALLOWED_LOCAL_HOSTS = {"localhost", "127.0.0.1", "control-plane", "frontend", "testserver"}


def verify_local_control_request(request: Request) -> None:
    """Protect mutating control endpoints against unauthorized cross-origin browser requests."""
    origin = request.headers.get("Origin")
    if origin:
        parsed = urlparse(origin)
        if (parsed.hostname or "").lower() not in ALLOWED_LOCAL_HOSTS:
            raise HTTPException(status_code=403, detail="Cross-origin control request denied")
    if request.headers.get("X-SDL-Control") != "1":
        raise HTTPException(
            status_code=403,
            detail="Missing required X-SDL-Control: 1 header on mutating control endpoint",
        )


class CreateInstanceBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cpu_limit: float = Field(default=0.5, ge=0.1, le=4.0)
    memory_limit_mib: int = Field(default=256, ge=64, le=2048)
    uvicorn_workers: int = Field(default=1, ge=1, le=8)
    db_pool_max_size: int = Field(default=20, ge=1, le=100)


class CreateExperimentBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1, max_length=120)
    reset_counters: bool = True


class CpuWorkloadBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cpu_burn_ms: float = Field(..., ge=0.0, le=1000.0)
    instance_id: str | None = None


class LogSampleBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sample_rate: float = Field(..., ge=0.0, le=1.0)


class DbCleanupBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confirmation: str


class SingleTraceBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    customer_id: int | None = Field(default=None, ge=1, le=1_000_000)
    agent_id: int | None = Field(default=None, ge=1, le=100_000)
    rating: int | None = Field(default=None, ge=1, le=5)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    await orchestrator.startup()
    try:
        yield
    finally:
        await orchestrator.shutdown()


app = FastAPI(
    title="System Design Lab — Control Plane",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ],
    allow_methods=["GET", "POST", "PATCH", "DELETE"],
    allow_headers=["*"],
)


@app.get("/health")
async def health() -> dict[str, Any]:
    st = orchestrator.get_state()
    return {
        "status": "OK",
        "experiment_id": (st.get("experiment") or {}).get("id"),
        "healthy_instances": (st.get("experiment") or {}).get("healthy_instances", 0),
    }


@app.get("/control/status")
async def get_status() -> dict[str, Any]:
    return orchestrator.get_state().get("experiment", {})


@app.get("/control/metrics")
async def get_metrics() -> dict[str, Any]:
    return orchestrator.get_state()


@app.get("/control/events")
async def get_events() -> dict[str, Any]:
    st = orchestrator.get_state()
    return {
        "logs": st.get("logs", {}),
        "anomalies": (st.get("diagnostics") or {}).get("anomalies", []),
    }


@app.get("/control/stream")
async def stream_dashboard_state(request: Request) -> StreamingResponse:
    async def event_generator():
        while True:
            if await request.is_disconnected():
                break
            payload = json.dumps(orchestrator.get_state(), separators=(",", ":"))
            yield f"event: telemetry\ndata: {payload}\n\n"
            await asyncio.sleep(1.0)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


# ==================== Instances Lifecycle ====================


@app.get("/control/instances")
async def list_instances() -> dict[str, Any]:
    st = orchestrator.get_state()
    return {
        "instances": st.get("instances", []),
        "max_api_replicas": (st.get("experiment") or {}).get("max_api_replicas", 5),
    }


@app.post("/control/instances", dependencies=[Depends(verify_local_control_request)])
async def create_instance(body: CreateInstanceBody) -> dict[str, Any]:
    try:
        return await orchestrator.launch_instance(
            cpu_limit=body.cpu_limit,
            memory_limit_mib=body.memory_limit_mib,
            uvicorn_workers=body.uvicorn_workers,
            db_pool_max_size=body.db_pool_max_size,
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post(
    "/control/instances/{instance_id}/start",
    dependencies=[Depends(verify_local_control_request)],
)
async def start_instance(instance_id: str) -> dict[str, Any]:
    try:
        return await orchestrator.mutate_instance(instance_id, "start")
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post(
    "/control/instances/{instance_id}/stop",
    dependencies=[Depends(verify_local_control_request)],
)
async def stop_instance(instance_id: str) -> dict[str, Any]:
    try:
        return await orchestrator.mutate_instance(instance_id, "stop")
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post(
    "/control/instances/{instance_id}/restart",
    dependencies=[Depends(verify_local_control_request)],
)
async def restart_instance(instance_id: str) -> dict[str, Any]:
    try:
        return await orchestrator.mutate_instance(instance_id, "restart")
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post(
    "/control/instances/{instance_id}/kill",
    dependencies=[Depends(verify_local_control_request)],
)
async def kill_instance(instance_id: str) -> dict[str, Any]:
    try:
        return await orchestrator.mutate_instance(instance_id, "kill")
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post(
    "/control/instances/{instance_id}/drain",
    dependencies=[Depends(verify_local_control_request)],
)
async def drain_instance(instance_id: str) -> dict[str, Any]:
    try:
        return await orchestrator.drain_instance(instance_id)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.delete(
    "/control/instances/{instance_id}",
    dependencies=[Depends(verify_local_control_request)],
)
async def delete_instance(instance_id: str) -> dict[str, Any]:
    if instance_id == "api-1":
        # Allow removing replicas api-2..N freely; protect baseline api-1 or allow stop/kill on api-1
        pass
    try:
        return await orchestrator.mutate_instance(instance_id, "remove")
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/control/instances/{instance_id}/logs")
async def get_instance_container_logs(
    instance_id: str, tail: int = Query(default=120, ge=1, le=400)
) -> dict[str, Any]:
    try:
        return await orchestrator._infra_request(
            "GET", f"/internal/logs/{instance_id}?tail={tail}"
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post(
    "/control/workload/cpu",
    dependencies=[Depends(verify_local_control_request)],
)
async def toggle_cpu_workload(body: CpuWorkloadBody) -> dict[str, Any]:
    return await orchestrator.set_experimental_cpu_workload(
        cpu_burn_ms=body.cpu_burn_ms, instance_id=body.instance_id
    )


@app.patch(
    "/control/logs/sampling",
    dependencies=[Depends(verify_local_control_request)],
)
async def update_log_sampling(body: LogSampleBody) -> dict[str, Any]:
    return await orchestrator.set_log_sample_rate(body.sample_rate)


# ==================== Load Generator Controls ====================


@app.post("/control/load/start", dependencies=[Depends(verify_local_control_request)])
async def start_load(request: Request) -> dict[str, Any]:
    raw = await request.body()
    payload = json.loads(raw) if raw else None
    try:
        return await orchestrator.load_action("start", payload)
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/control/load/pause", dependencies=[Depends(verify_local_control_request)])
async def pause_load() -> dict[str, Any]:
    return await orchestrator.load_action("pause")


@app.post("/control/load/resume", dependencies=[Depends(verify_local_control_request)])
async def resume_load() -> dict[str, Any]:
    return await orchestrator.load_action("resume")


@app.post("/control/load/stop", dependencies=[Depends(verify_local_control_request)])
async def stop_load() -> dict[str, Any]:
    return await orchestrator.load_action("stop")


@app.post(
    "/control/load/emergency-stop",
    dependencies=[Depends(verify_local_control_request)],
)
async def emergency_stop() -> dict[str, Any]:
    return await orchestrator.load_action("emergency_stop")


@app.post("/control/load/reset", dependencies=[Depends(verify_local_control_request)])
async def reset_load() -> dict[str, Any]:
    return await orchestrator.load_action("reset")


@app.patch("/control/load/config", dependencies=[Depends(verify_local_control_request)])
async def patch_load_config(request: Request) -> dict[str, Any]:
    payload = await request.json()
    try:
        return await orchestrator.load_action("config", payload)
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# ==================== Database Monitoring, Explorer & Faults ====================


@app.get("/control/database/metrics")
async def get_database_metrics() -> dict[str, Any]:
    return orchestrator.get_state().get("database", {})


@app.get("/control/database/records")
async def list_database_records(
    limit: int = Query(default=50, ge=1, le=200),
    request_id: str | None = Query(default=None),
    agent_id: int | None = Query(default=None, ge=1),
    instance_id: str | None = Query(default=None),
) -> dict[str, Any]:
    try:
        records = await orchestrator.db_monitor.query_recent_records(
            limit=limit,
            request_id=request_id,
            agent_id=agent_id,
            instance_id=instance_id,
        )
        return {"available": True, "count": len(records), "records": records}
    except Exception as exc:
        return {"available": False, "reason": str(exc), "count": 0, "records": []}


@app.get("/control/database/records/{request_id}")
async def get_database_record(request_id: UUID) -> dict[str, Any]:
    try:
        rec = await orchestrator.db_monitor.get_record_by_request_id(request_id)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Database unavailable: {exc}") from exc
    if rec is None:
        raise HTTPException(status_code=404, detail=f"Record {request_id} not found")
    return rec


@app.post(
    "/control/database/reconcile",
    dependencies=[Depends(verify_local_control_request)],
)
async def reconcile_database() -> dict[str, Any]:
    try:
        res = await orchestrator.db_monitor.reconcile_exact_counts()
        orchestrator.record_infra_event(
            "DATABASE_RECONCILED",
            f"Exact reconciliation completed: {res['exact_total_records']} rows, {res['exact_unique_request_ids']} unique request_ids ({res['query_duration_ms']} ms)",
            instance_id="postgres",
        )
        return res
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Database reconciliation failed: {exc}") from exc


@app.post(
    "/control/database/cleanup",
    dependencies=[Depends(verify_local_control_request)],
)
async def cleanup_database(body: DbCleanupBody) -> dict[str, Any]:
    if body.confirmation != "DELETE_ALL_RATINGS":
        raise HTTPException(
            status_code=400,
            detail="Confirmation phrase must equal 'DELETE_ALL_RATINGS'",
        )
    try:
        res = await orchestrator.db_monitor.cleanup_records()
        orchestrator.record_infra_event(
            "DATABASE_CLEANED",
            "Truncated ratings table and reset identity counter by explicit user confirmation",
            instance_id="postgres",
        )
        return res
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Database cleanup failed: {exc}") from exc


@app.post(
    "/control/database/{action}",
    dependencies=[Depends(verify_local_control_request)],
)
async def database_fault_action(action: str) -> dict[str, Any]:
    if action not in {"start", "stop", "restart"}:
        raise HTTPException(status_code=400, detail="Supported actions: start, stop, restart")
    try:
        return await orchestrator.mutate_database(action)
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.post(
    "/control/trace-single-request",
    dependencies=[Depends(verify_local_control_request)],
)
async def trace_single_request(body: SingleTraceBody | None = None) -> dict[str, Any]:
    b = body or SingleTraceBody()
    return await orchestrator.trace_single_request(
        customer_id=b.customer_id,
        agent_id=b.agent_id,
        rating=b.rating,
    )


# ==================== Experiments & Comparisons ====================


@app.post("/control/experiments", dependencies=[Depends(verify_local_control_request)])
async def create_or_rename_experiment(body: CreateExperimentBody) -> dict[str, Any]:
    orchestrator.experiment_name = body.name.strip()
    if body.reset_counters:
        await orchestrator.load_action("reset")
    return orchestrator.get_state().get("experiment", {})


@app.get("/control/experiments")
async def list_experiments() -> dict[str, Any]:
    return {
        "current": orchestrator.get_state().get("experiment", {}),
        "history": list(orchestrator._experiments_history),
    }


@app.get("/control/experiments/{exp_id}")
async def get_experiment(exp_id: str) -> dict[str, Any]:
    curr = orchestrator.get_state().get("experiment", {})
    if exp_id in ("current", curr.get("id")):
        return curr
    for item in orchestrator._experiments_history:
        if item.get("id") == exp_id:
            return item
    raise HTTPException(status_code=404, detail=f"Experiment {exp_id} not found")


@app.get("/control/experiments/{exp_id}/comparison")
async def get_experiment_comparison(exp_id: str) -> dict[str, Any]:
    return orchestrator.comparison_tracker.snapshot()


@app.get("/control/experiments/{exp_id}/export")
async def export_experiment(exp_id: str) -> dict[str, Any]:
    return orchestrator.export_experiment_report()
