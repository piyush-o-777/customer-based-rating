"""FastAPI control interface for the Open-Loop Load Generator service."""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Query
from pydantic import BaseModel, ConfigDict, Field

from .engine import LoadMode, engine


class LoadConfigUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: LoadMode | None = None
    target_rps: float | None = Field(default=None, ge=1.0, le=50000.0)
    max_concurrency: int | None = Field(default=None, ge=1, le=10000)
    request_timeout_sec: float | None = Field(default=None, ge=0.2, le=60.0)
    duration_sec: int | None = Field(default=None, ge=0, le=86400)
    ramp_start_rps: float | None = Field(default=None, ge=1.0)
    ramp_step_rps: float | None = Field(default=None, ge=1.0)
    ramp_step_interval_sec: float | None = Field(default=None, ge=1.0)
    ramp_max_rps: float | None = Field(default=None, ge=1.0)
    spike_base_rps: float | None = Field(default=None, ge=1.0)
    spike_base_duration_sec: float | None = Field(default=None, ge=1.0)
    spike_peak_rps: float | None = Field(default=None, ge=1.0)
    spike_peak_duration_sec: float | None = Field(default=None, ge=1.0)
    hot_agent_id: int | None = Field(default=None, ge=1)
    hot_agent_percentage: float | None = Field(default=None, ge=0.0, le=100.0)
    duplicate_percentage: float | None = Field(default=None, ge=0.0, le=100.0)
    conflict_percentage: float | None = Field(default=None, ge=0.0, le=100.0)
    log_sample_rate: float | None = Field(default=None, ge=0.0, le=1.0)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    await engine.startup()
    try:
        yield
    finally:
        await engine.shutdown()


app = FastAPI(title="System Design Lab — Load Generator", version="1.0.0", lifespan=lifespan)


@app.get("/health")
async def health() -> dict[str, Any]:
    return {"status": "OK", "generator_status": engine.status}


@app.get("/status")
async def get_status() -> dict[str, Any]:
    return engine.snapshot()


@app.post("/start")
async def start_load(body: LoadConfigUpdate | None = None) -> dict[str, Any]:
    updates = body.model_dump(exclude_none=True) if body is not None else None
    return await engine.start(updates)


@app.post("/pause")
async def pause_load() -> dict[str, Any]:
    return await engine.pause()


@app.post("/resume")
async def resume_load() -> dict[str, Any]:
    return await engine.resume()


@app.post("/stop")
async def stop_load() -> dict[str, Any]:
    return await engine.stop()


@app.post("/reset")
async def reset_load() -> dict[str, Any]:
    return await engine.reset_counters()


@app.patch("/config")
async def patch_config(body: LoadConfigUpdate) -> dict[str, Any]:
    return await engine.update_config(body.model_dump(exclude_none=True))


@app.get("/logs")
async def get_logs(limit: int = Query(default=120, ge=1, le=300)) -> dict[str, Any]:
    return {"logs": engine.recent_logs(limit=limit)}
