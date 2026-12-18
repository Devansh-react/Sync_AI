"""Stage 3 event ingestion HTTP endpoint."""

from __future__ import annotations

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.auth.dependencies import get_db_session
from app.auth.permissions import require_feed_identity
from app.auth.principal import AuthenticatedPrincipal
from app.core.observability import log_database_failure, request_log_context
from app.db.errors import (
    SERVICE_UNAVAILABLE_DETAIL,
    is_database_unavailable_error,
)
from app.schemas.events import EventIngestionResponse, EventRequest
from app.services.event_ingestion_service import (
    EventConflictError,
    EventConsistencyError,
    EventIngestionResult,
    InvalidEventInputError,
    ingest_event,
)

logger = logging.getLogger(__name__)

router = APIRouter(tags=["events"])


@router.post(
    "/events",
    response_model=EventIngestionResponse,
    response_model_exclude_none=True,
    status_code=status.HTTP_200_OK,
    summary="Ingest a supplier document event",
    responses={
        status.HTTP_401_UNAUTHORIZED: {
            "description": "Missing, invalid, expired, or revoked credential."
        },
        status.HTTP_403_FORBIDDEN: {
            "description": "Reader identities cannot ingest events."
        },
        status.HTTP_409_CONFLICT: {
            "description": (
                "Event ID or revision conflicts with an already accepted record."
            )
        },
        status.HTTP_422_UNPROCESSABLE_CONTENT: {
            "description": "Invalid event payload."
        },
        status.HTTP_500_INTERNAL_SERVER_ERROR: {
            "description": "Event processing failed."
        },
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "description": "PostgreSQL is temporarily unavailable."
        },
    },
)
def ingest_event_endpoint(
    request: Request,
    payload: EventRequest,
    principal: Annotated[AuthenticatedPrincipal, Depends(require_feed_identity)],
    session: Annotated[Session, Depends(get_db_session)],
) -> EventIngestionResponse:
    """Ingest one supplier event for the authenticated feed's company.

    The company is taken exclusively from ``principal.company_id``. The route
    stays thin: validation happens in ``EventRequest``, and the service owns the
    transaction, locking, conflict checks, and ledger finalization.
    """

    try:
        result: EventIngestionResult = ingest_event(
            session, principal.company_id, payload.to_service_input()
        )
    except EventConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from None
    except InvalidEventInputError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from None
    except EventConsistencyError as exc:
        logger.error(
            "Event ingestion consistency failure.",
            extra=request_log_context(
                request,
                category="event_consistency_error",
                exc=exc,
            ),
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Event processing failed.",
        ) from None
    except SQLAlchemyError as exc:
        if is_database_unavailable_error(exc):
            log_database_failure(logger, request, exc)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=SERVICE_UNAVAILABLE_DETAIL,
            ) from None
        # Do not log SQL, bound parameters, payloads, or connection details.
        logger.error(
            "Event ingestion database failure (%s).",
            type(exc).__name__,
            extra=request_log_context(
                request,
                category="database_error",
                exc=exc,
            ),
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Event processing failed.",
        ) from None

    return EventIngestionResponse.from_result(result)
