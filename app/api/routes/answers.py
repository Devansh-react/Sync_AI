"""Stage 4 deterministic supplier-answer HTTP endpoint."""

from __future__ import annotations

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.auth.dependencies import get_db_session
from app.auth.permissions import require_reader_identity
from app.auth.principal import AuthenticatedPrincipal
from app.core.observability import log_database_failure, request_log_context
from app.db.errors import (
    SERVICE_UNAVAILABLE_DETAIL,
    is_database_unavailable_error,
)
from app.schemas.answers import AnswerRequest, AnswerResponse
from app.services.answer_service import (
    AnswerResult,
    InvalidAnswerInputError,
    answer_supplier_question,
)

logger = logging.getLogger(__name__)

router = APIRouter(tags=["answers"])


@router.post(
    "/answers",
    response_model=AnswerResponse,
    status_code=status.HTTP_200_OK,
    summary="Answer a supplier payment-terms question",
    responses={
        status.HTTP_401_UNAUTHORIZED: {
            "description": "Missing, invalid, expired, or revoked credential."
        },
        status.HTTP_403_FORBIDDEN: {
            "description": "Only operations or finance reader identities may ask."
        },
        status.HTTP_422_UNPROCESSABLE_CONTENT: {
            "description": "Invalid request or unsupported question."
        },
        status.HTTP_500_INTERNAL_SERVER_ERROR: {
            "description": "Answer processing failed."
        },
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "description": "PostgreSQL is temporarily unavailable."
        },
    },
)
def answer_question_endpoint(
    request: Request,
    payload: AnswerRequest,
    principal: Annotated[AuthenticatedPrincipal, Depends(require_reader_identity)],
    session: Annotated[Session, Depends(get_db_session)],
) -> AnswerResponse:
    """Answer the supported payment-terms question for the principal's company.

    Company and role come exclusively from the authenticated principal. The
    route is read-only and stays thin; retrieval, extraction, conflict
    resolution, and citation construction live in the answer service.
    """

    try:
        result: AnswerResult = answer_supplier_question(
            session,
            principal.company_id,
            principal.role,
            payload.supplier,
            payload.question,
        )
    except InvalidAnswerInputError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from None
    except SQLAlchemyError as exc:
        if is_database_unavailable_error(exc):
            log_database_failure(logger, request, exc)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=SERVICE_UNAVAILABLE_DETAIL,
            ) from None
        # Never log SQL, bound parameters, supplier content, or credentials.
        logger.error(
            "Answer database failure (%s).",
            type(exc).__name__,
            extra=request_log_context(
                request,
                category="database_error",
                exc=exc,
            ),
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Answer processing failed.",
        ) from None
    except Exception as exc:
        logger.error(
            "Answer processing failure (%s).",
            type(exc).__name__,
            extra=request_log_context(
                request,
                category="answer_processing_error",
                exc=exc,
            ),
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Answer processing failed.",
        ) from None

    return AnswerResponse.from_result(result)
