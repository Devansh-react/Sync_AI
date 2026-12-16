"""FastAPI application entrypoint for Stage 2 authentication and provisioning."""

from __future__ import annotations

from fastapi import FastAPI

from app.api.router import api_router
from app.core.config import get_settings


def create_app() -> FastAPI:
    """Build the application; importing/creating it never opens a DB connection."""

    application = FastAPI(
        title="Synq AI API",
        version="0.2.0",
        description=(
            "Stage 2: API-key authentication, authorization, credential "
            "lifecycle, and protected company provisioning."
        ),
    )
    application.include_router(api_router)
    return application


app = create_app()


def main() -> str:
    return get_settings().app_name


if __name__ == "__main__":
    print(main())
