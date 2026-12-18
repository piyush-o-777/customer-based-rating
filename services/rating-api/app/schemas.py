"""Pydantic v2 request and response schemas for the Customer Rating API."""

from __future__ import annotations

from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictInt

from .config import settings


class RatingCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: UUID = Field(..., description="Unique UUID identifying the logical rating submission")
    customer_id: StrictInt = Field(
        ...,
        ge=1,
        le=settings.max_customer_id,
        description="Customer identifier (1 .. 1,000,000)",
    )
    agent_id: StrictInt = Field(
        ...,
        ge=1,
        le=settings.max_agent_id,
        description="Customer support agent identifier (1 .. 100,000)",
    )
    rating: StrictInt = Field(
        ...,
        ge=1,
        le=5,
        description="Integer support satisfaction rating between 1 and 5",
    )


class RatingCreateResponse(BaseModel):
    request_id: UUID
    status: Literal["CREATED", "EXISTING"]
    instance_id: str
    processing_time_ms: float
    record_id: int | None = None
    stored_instance_id: str | None = None
    created_at: str | None = None
    trace: dict[str, Any] | None = None


class RatingRecordResponse(BaseModel):
    id: int
    request_id: UUID
    customer_id: int
    agent_id: int
    rating: int
    instance_id: str
    created_at: str


class AgentRatingSummaryResponse(BaseModel):
    agent_id: int
    rating_count: int
    average_rating: float
    min_rating: int | None
    max_rating: int | None
    last_rated_at: str | None
    instance_id: str


class RuntimeWorkloadPatch(BaseModel):
    cpu_burn_ms: float | None = Field(default=None, ge=0.0, le=2000.0)
    draining: bool | None = None
    log_sample_rate: float | None = Field(default=None, ge=0.0, le=1.0)
