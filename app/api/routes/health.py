"""Unauthenticated process liveness and database readiness endpoints."""

from __future__ import annotations

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.auth.dependencies import get_db_session
from app.core.observability import log_database_failure
from app.schemas.health import LivenessResponse, ReadinessResponse

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/health", tags=["health"])


@router.get(
    "/live",
    response_model=LivenessResponse,
    status_code=status.HTTP_200_OK,
    summary="Report that the application process is alive",
)
def liveness() -> LivenessResponse:
    """Return alive without querying PostgreSQL or external services."""

    return LivenessResponse(status="alive")


@router.get(
    "/ready",
    response_model=ReadinessResponse,
    status_code=status.HTTP_200_OK,
    responses={
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "model": ReadinessResponse,
            "description": "PostgreSQL is unavailable; no internal details are exposed.",
        }
    },
    summary="Report whether the application can serve database-backed requests",
)
def readiness(
    request: Request,
    session: Annotated[Session, Depends(get_db_session)],
) -> JSONResponse:
    """Run read-only ``SELECT 1`` and map database availability failures to 503."""

    try:
        session.execute(text("SELECT 1"))
    except SQLAlchemyError as exc:
        log_database_failure(
            logger,
            request,
            exc,
            category="readiness_database_unavailable",
        )
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={
                "status": "not_ready",
                "database": "unavailable",
            },
        )

    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content={
            "status": "ready",
            "database": "available",
        },
    )
