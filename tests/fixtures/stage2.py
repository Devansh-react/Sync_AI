"""Shared helpers for Stage 2 authentication, admin API, CLI, and seed tests."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import FastAPI
from sqlalchemy.orm import Session, sessionmaker

from app.auth.dependencies import get_current_principal
from app.auth.permissions import require_feed_identity, require_reader_identity
from app.core.config import Settings
from app.db.session import get_session_factory
from app.main import create_app
from app.services.company_provisioning import (
    CompanyProvisioningInput,
    CompanyProvisioningResult,
    provision_company,
)
from app.services.credential_service import IssuedCredential

HMAC_SECRET = "stage2-integration-hmac-secret-0123456789abcdef"
PLATFORM_ADMIN_KEY = "stage2-platform-admin-key-0123456789abcdef"

_DEFAULT_SETTINGS: dict[str, object] = {
    "app_env": "test",
    "database_url": None,
    "postgres_host": "localhost",
    "postgres_port": 5432,
    "postgres_db": "unused_stage2_test",
    "postgres_user": "unused",
    "postgres_password": "unused",
    "credential_hmac_secret": HMAC_SECRET,
    "platform_admin_api_key": PLATFORM_ADMIN_KEY,
    "credential_default_ttl_days": 30,
    "credential_allow_non_expiring": False,
    "credential_last_used_update_interval_seconds": 0,
    "credential_rotation_grace_minutes": 15,
}


def make_stage2_settings(**overrides: object) -> Settings:
    """Build deterministic test settings without reading the local ``.env``."""

    values = dict(_DEFAULT_SETTINGS)
    values.update(overrides)
    return Settings(_env_file=None, **values)  # type: ignore[arg-type]


def bearer_headers(api_key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {api_key}"}


def admin_headers(api_key: str = PLATFORM_ADMIN_KEY) -> dict[str, str]:
    return {"X-Platform-Admin-Key": api_key}


def principal_dict(principal: Any) -> dict[str, Any]:
    return {
        "identity_id": str(principal.identity_id),
        "company_id": str(principal.company_id),
        "identity_type": principal.identity_type,
        "role": principal.role,
        "credential_id": str(principal.credential_id),
    }


def build_protected_test_app(
    session_factory: sessionmaker[Session],
    settings: Settings,
) -> FastAPI:
    """Build isolated auth/permission endpoints with no Stage 3 business logic.

    These routes exist only in tests to prove the shared dependencies without
    implementing the real ``/events`` or ``/answers`` endpoints.
    """

    test_app = FastAPI()

    @test_app.post("/whoami")
    def whoami(
        principal: Any = __import__(
            "fastapi", fromlist=["Depends"]
        ).Depends(get_current_principal),
    ) -> dict[str, Any]:
        return principal_dict(principal)

    @test_app.post("/events")
    def events_probe(
        principal: Any = __import__(
            "fastapi", fromlist=["Depends"]
        ).Depends(require_feed_identity),
    ) -> dict[str, Any]:
        return principal_dict(principal)

    @test_app.post("/answers")
    def answers_probe(
        principal: Any = __import__(
            "fastapi", fromlist=["Depends"]
        ).Depends(require_reader_identity),
    ) -> dict[str, Any]:
        return principal_dict(principal)

    test_app.dependency_overrides[get_session_factory] = lambda: session_factory
    test_app.dependency_overrides[app_settings_dependency()] = lambda: settings
    return test_app


def app_settings_dependency() -> Any:
    from app.core.config import get_settings

    return get_settings


def build_admin_test_app(
    session_factory: sessionmaker[Session],
    settings: Settings,
) -> FastAPI:
    """Build the production app with test DB/settings dependency overrides."""

    test_app = create_app()
    test_app.dependency_overrides[get_session_factory] = lambda: session_factory
    test_app.dependency_overrides[app_settings_dependency()] = lambda: settings
    return test_app


def provision_test_company(
    session_factory: sessionmaker[Session],
    settings: Settings,
    *,
    name: str = "Acme Manufacturing",
    slug: str = "acme-manufacturing",
    hmac_secret: str | None = None,
    **input_overrides: Any,
) -> CompanyProvisioningResult:
    request = CompanyProvisioningInput(name=name, slug=slug, **input_overrides)
    secret = hmac_secret or settings.require_credential_hmac_secret()
    return provision_company(session_factory, request, secret, settings)


def identity_credential_map(
    result: CompanyProvisioningResult,
) -> dict[tuple[str, str | None], tuple[UUID, IssuedCredential]]:
    """Map ``(identity_type, role)`` to ``(identity_id, issued credential)``."""

    return {
        (item.identity_type, item.role): (item.identity_id, item.credential)
        for item in result.identities
    }
