"""FastAPI application entrypoint for Stage 4 deterministic answers."""

from __future__ import annotations

import logging

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError

from app.api.router import api_router
from app.core.config import get_settings
from app.core.observability import (
    RequestIdMiddleware,
    log_database_failure,
    request_log_context,
)
from app.db.errors import (
    SERVICE_UNAVAILABLE_DETAIL,
    is_database_unavailable_error,
)

logger = logging.getLogger(__name__)
_INTERNAL_SERVER_ERROR_DETAIL = "Internal server error."


def _validation_error_detail(
    exc: RequestValidationError,
) -> list[dict[str, object]]:
    """Return structured field errors without echoing input or doc URLs."""

    return [
        {
            "type": str(error.get("type", "value_error")),
            "loc": [str(part) for part in error.get("loc", ())],
            "msg": str(error.get("msg", "Invalid value.")),
        }
        for error in exc.errors()
    ]


def create_app() -> FastAPI:
    """Build the application; importing/creating it never opens a DB connection."""

    application = FastAPI(
        title="Synq AI API",
        version="0.4.0",
        description=(
            "Deterministic, evidence-backed supplier payment-term answers over "
            "authenticated, idempotent event ingestion, with process liveness "
            "and PostgreSQL readiness probes."
        ),
    )
    allowed_cors_origins = get_settings().cors_origins
    if allowed_cors_origins:
        # Added before RequestIdMiddleware so RequestId remains outermost and
        # preflight responses also carry X-Request-ID. Browser auth is always
        # an explicit Authorization/X-Platform-Admin-Key header, never cookies,
        # so credentials are deliberately disabled.
        application.add_middleware(
            CORSMiddleware,
            allow_origins=list(allowed_cors_origins),
            allow_credentials=False,
            allow_methods=["GET", "POST", "OPTIONS"],
            allow_headers=[
                "Authorization",
                "Content-Type",
                "X-Platform-Admin-Key",
            ],
            expose_headers=["X-Request-ID"],
            max_age=600,
        )
    application.add_middleware(RequestIdMiddleware)

    @application.exception_handler(RequestValidationError)
    async def validation_exception_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        del request
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={"detail": _validation_error_detail(exc)},
        )

    @application.exception_handler(SQLAlchemyError)
    async def database_exception_handler(
        request: Request, exc: SQLAlchemyError
    ) -> JSONResponse:
        if is_database_unavailable_error(exc):
            log_database_failure(logger, request, exc)
            return JSONResponse(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                content={"detail": SERVICE_UNAVAILABLE_DETAIL},
            )

        logger.error(
            "Unhandled database failure (%s).",
            type(exc).__name__,
            extra=request_log_context(
                request,
                category="database_error",
                exc=exc,
            ),
        )
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"detail": _INTERNAL_SERVER_ERROR_DETAIL},
        )

    application.include_router(api_router)
    return application


app = create_app()


def main() -> str:
    return get_settings().app_name


if __name__ == "__main__":
    print(main())
