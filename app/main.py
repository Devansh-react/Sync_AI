"""FastAPI application entrypoint for Stage 3 event ingestion."""

from __future__ import annotations

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.api.router import api_router
from app.core.config import get_settings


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
        version="0.3.0",
        description=(
            "Stage 3: authenticated, idempotent supplier event ingestion with "
            "per-document locking, revision conflict detection, and atomic "
            "ledger finalization. Stage 2 authentication and provisioning "
            "remain in place."
        ),
    )

    @application.exception_handler(RequestValidationError)
    async def validation_exception_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        del request
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={"detail": _validation_error_detail(exc)},
        )

    application.include_router(api_router)
    return application


app = create_app()


def main() -> str:
    return get_settings().app_name


if __name__ == "__main__":
    print(main())
