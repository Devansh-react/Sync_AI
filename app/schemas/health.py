"""Response schemas for the unauthenticated HTTP health endpoints."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict


class LivenessResponse(BaseModel):
    """Process liveness; never depends on PostgreSQL."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["alive"]


class ReadinessResponse(BaseModel):
    """Database-backed readiness result without internal details."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["ready", "not_ready"]
    database: Literal["available", "unavailable"]
