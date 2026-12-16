"""Environment-restricted, idempotent Stage 2 seed data.

Run explicitly after migrations:

    python -m scripts.seed_data

The first run provisions one company with feed, operations, and finance
identities plus their initial credentials, and prints the new API keys once.
Later runs verify existing records without creating duplicates or rotating
credentials. Seeding is refused outside explicitly permitted environments.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings
from app.core.security import ensure_utc, utc_now
from app.db.session import dispose_engine, get_engine, get_session_factory
from app.services import company_provisioning
from app.services.company_provisioning import (
    CompanyInspection,
    CompanyNotFoundError,
    CompanyProvisioningInput,
    ProvisioningError,
)
from app.services.credential_service import (
    CredentialError,
    IssuedCredential,
    is_credential_active,
)
from scripts.bootstrap import SchemaNotInitializedError, ensure_required_tables

SEED_COMPANY_NAME = "Synq Demo"
SEED_COMPANY_SLUG = "synq-demo"
SEED_FEED_IDENTITY_NAME = "Synq Demo Feed"
SEED_OPERATIONS_IDENTITY_NAME = "Synq Demo Operations"
SEED_FINANCE_IDENTITY_NAME = "Synq Demo Finance"

SEED_EXPECTED_IDENTITIES: tuple[tuple[str, str, str | None], ...] = (
    ("Synq Demo Feed", "feed", None),
    ("Synq Demo Operations", "reader", "operations"),
    ("Synq Demo Finance", "reader", "finance"),
)

# Explicit allow-list. Anything else (including production, staging, or typos)
# fails closed before any database work.
SEED_ALLOWED_ENVIRONMENTS: frozenset[str] = frozenset(
    {"development", "local", "test", "testing"}
)


class SeedEnvironmentError(RuntimeError):
    """Seed data is not permitted in the configured application environment."""


class SeedDataError(RuntimeError):
    """Existing seed records failed verification."""


@dataclass(frozen=True, slots=True)
class SeedIssuedIdentity:
    identity_name: str
    identity_type: str
    role: str | None
    credential: IssuedCredential


@dataclass(frozen=True, slots=True)
class SeedDataResult:
    created: bool
    inspection: CompanyInspection
    new_credentials: tuple[SeedIssuedIdentity, ...]


def ensure_seed_environment(settings: Settings) -> None:
    """Fail closed unless APP_ENV is explicitly permitted for demo seeding."""

    environment = settings.app_env.strip().lower()
    if environment not in SEED_ALLOWED_ENVIRONMENTS:
        allowed = ", ".join(sorted(SEED_ALLOWED_ENVIRONMENTS))
        raise SeedEnvironmentError(
            f"Seed data is disabled in APP_ENV={settings.app_env!r}. "
            f"Permitted environments: {allowed}."
        )


def _verify_seed_company(
    inspection: CompanyInspection,
    *,
    now: datetime,
) -> None:
    identities = {
        identity.identity_name: identity for identity in inspection.identities
    }
    missing = [
        name
        for name, _identity_type, _role in SEED_EXPECTED_IDENTITIES
        if name not in identities
    ]
    if missing:
        raise SeedDataError(
            "Existing seed company is missing expected identities: "
            + ", ".join(missing)
            + ". No new credentials were created."
        )

    for name, identity_type, role in SEED_EXPECTED_IDENTITIES:
        identity = identities[name]
        if identity.identity_type != identity_type or identity.role != role:
            raise SeedDataError(
                f"Seed identity {name!r} has unexpected type/role."
            )
        if not identity.is_active:
            raise SeedDataError(f"Seed identity {name!r} is inactive.")
        if not any(
            is_credential_active(credential, now=now)
            for credential in identity.credentials
        ):
            raise SeedDataError(
                f"Seed identity {name!r} has no active credential. "
                "Existing credentials are never silently rotated; use the "
                "credential CLI or admin process to rotate or generate a new one."
            )


def _inspect_seed_company(
    session_factory: sessionmaker[Session],
) -> CompanyInspection | None:
    try:
        return company_provisioning.inspect_company(
            session_factory,
            company_slug=SEED_COMPANY_SLUG,
        )
    except CompanyNotFoundError:
        return None


def seed_demo_data(
    session_factory: sessionmaker[Session],
    settings: Settings,
    *,
    hmac_secret: str | None = None,
    now: datetime | None = None,
) -> SeedDataResult:
    """Provision seed data once, or verify existing seed data without mutation."""

    ensure_seed_environment(settings)
    now_utc = ensure_utc(now, field_name="now") if now is not None else utc_now()
    secret = hmac_secret or settings.require_credential_hmac_secret()

    existing = _inspect_seed_company(session_factory)
    if existing is not None:
        _verify_seed_company(existing, now=now_utc)
        return SeedDataResult(created=False, inspection=existing, new_credentials=())

    provisioned = company_provisioning.provision_company(
        session_factory,
        CompanyProvisioningInput(
            name=SEED_COMPANY_NAME,
            slug=SEED_COMPANY_SLUG,
            feed_identity_name=SEED_FEED_IDENTITY_NAME,
            operations_identity_name=SEED_OPERATIONS_IDENTITY_NAME,
            finance_identity_name=SEED_FINANCE_IDENTITY_NAME,
        ),
        secret,
        settings,
        now=now_utc,
    )

    inspection = company_provisioning.inspect_company(
        session_factory,
        company_id=provisioned.company_id,
    )
    _verify_seed_company(inspection, now=now_utc)
    assert inspection.company_slug == SEED_COMPANY_SLUG

    return SeedDataResult(
        created=True,
        inspection=inspection,
        new_credentials=tuple(
            SeedIssuedIdentity(
                identity_name=identity.identity_name,
                identity_type=identity.identity_type,
                role=identity.role,
                credential=identity.credential,
            )
            for identity in provisioned.identities
        ),
    )


def format_seed_output(result: SeedDataResult) -> str:
    """Render seed results, showing plaintext only for newly generated keys."""

    inspection = result.inspection
    lines = [
        "Seed data created." if result.created else (
            "Seed data already present; existing credentials preserved."
        ),
        f"  company_id={inspection.company_id}",
        f"  company_name={inspection.company_name}",
        f"  company_slug={inspection.company_slug}",
        "  identities=" + ", ".join(item.identity_name for item in inspection.identities),
    ]
    if not result.created:
        lines.append("  No new API keys were generated or displayed.")
        return "\n".join(lines)

    lines.extend(
        [
            "",
            "SENSITIVE: The seed API keys below are shown ONCE and cannot be recovered.",
            "Store them securely. Never commit this output or write it to shared logs.",
            "",
        ]
    )
    for item in result.new_credentials:
        lines.append(
            f"  {item.identity_name} ({item.identity_type}, "
            f"role={item.role if item.role is not None else 'none'}) "
            f"credential_id={item.credential.credential_id} "
            f"key_id={item.credential.key_id} "
            f"expires_at="
            f"{item.credential.expires_at.isoformat() if item.credential.expires_at else 'never'} "
            f"api_key={item.credential.api_key}"
        )
    return "\n".join(lines)


def main() -> int:
    settings = get_settings()
    try:
        ensure_seed_environment(settings)
        hmac_secret = settings.require_credential_hmac_secret()
    except (SeedEnvironmentError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    try:
        engine = get_engine()
        ensure_required_tables(engine)
        result = seed_demo_data(
            get_session_factory(),
            settings,
            hmac_secret=hmac_secret,
        )
    except (
        SeedDataError,
        SeedEnvironmentError,
        SchemaNotInitializedError,
        ProvisioningError,
        CredentialError,
    ) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    except SQLAlchemyError as exc:
        print(
            f"ERROR: Seed data failed and was rolled back ({type(exc).__name__}).",
            file=sys.stderr,
        )
        return 1
    finally:
        dispose_engine()

    print(format_seed_output(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
