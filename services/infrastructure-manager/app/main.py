"""FastAPI internal service exposing allowlisted Docker operations to Control Plane."""

from __future__ import annotations

from contextlib import asynccontextmanager
import os
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from .docker_controller import controller

INTERNAL_TOKEN = os.getenv("INTERNAL_INFRA_TOKEN", "sdl-internal-infra-secret")


def verify_internal_token(x_internal_token: str = Header(default="")) -> None:
    if x_internal_token != INTERNAL_TOKEN:
        raise HTTPException(status_code=403, detail="Forbidden: invalid internal token")


class LaunchInstanceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cpu_limit: float = Field(default=0.5, ge=0.1, le=4.0)
    memory_limit_mib: int = Field(default=256, ge=64, le=2048)
    uvicorn_workers: int = Field(default=1, ge=1, le=8)
    db_pool_max_size: int = Field(default=20, ge=1, le=100)
    db_pool_min_size: int = Field(default=2, ge=1, le=50)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    await controller.startup()
    try:
        yield
    finally:
        await controller.shutdown()


app = FastAPI(
    title="System Design Lab — Isolated Infrastructure Manager",
    version="1.0.0",
    lifespan=lifespan,
)


@app.get("/health")
async def health() -> dict[str, Any]:
    snap = controller.get_snapshot()
    return {"status": "OK", "docker_available": snap.get("available", False)}


@app.get("/internal/snapshot", dependencies=[Depends(verify_internal_token)])
async def get_snapshot() -> dict[str, Any]:
    return controller.get_snapshot()


@app.post("/internal/instances", dependencies=[Depends(verify_internal_token)])
async def launch_instance(body: LaunchInstanceRequest) -> dict[str, Any]:
    try:
        return await controller.launch_api_instance(
            cpu_limit=body.cpu_limit,
            memory_limit_mib=body.memory_limit_mib,
            uvicorn_workers=body.uvicorn_workers,
            db_pool_max_size=body.db_pool_max_size,
            db_pool_min_size=body.db_pool_min_size,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.post(
    "/internal/instances/{identifier}/{action}",
    dependencies=[Depends(verify_internal_token)],
)
async def mutate_api_instance(identifier: str, action: str) -> dict[str, Any]:
    if action not in {"start", "stop", "restart", "kill", "remove"}:
        raise HTTPException(status_code=400, detail=f"Unsupported action: {action}")
    try:
        return await controller.container_lifecycle(
            identifier, action, allowed_roles={"rating-api"}
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.post(
    "/internal/database/{action}",
    dependencies=[Depends(verify_internal_token)],
)
async def mutate_lab_database(action: str) -> dict[str, Any]:
    if action not in {"start", "stop", "restart"}:
        raise HTTPException(status_code=400, detail=f"Unsupported database action: {action}")
    try:
        return await controller.container_lifecycle(
            "postgres", action, allowed_roles={"postgres"}
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.get(
    "/internal/logs/{identifier}",
    dependencies=[Depends(verify_internal_token)],
)
async def get_logs(identifier: str, tail: int = Query(default=100, ge=1, le=400)) -> dict[str, Any]:
    try:
        lines = await controller.get_container_logs(identifier, tail=tail)
        return {"identifier": identifier, "lines": lines}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
