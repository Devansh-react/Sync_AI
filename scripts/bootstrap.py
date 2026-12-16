"""Idempotently seed demo companies, identities, and API credentials.

Run from the project root after applying migrations:

    python -m scripts.bootstrap

Behaviour:
- Missing companies and identities are created; existing rows are never modified.
- An identity receives a demo credential only when it has no credential rows at all.
  Existing credentials (active, expired, or revoked) are never rotated or replaced.
- Newly issued API keys are printed once under an explicit sensitive banner. Only
  ``key_id`` and the HMAC-SHA256 hash are stored in PostgreSQL.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from uuid import UUID

from sqlalchemy import inspect, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings
from app.core.credentials import generate_api_credential
from app.db.models import ApiCredential, Company, Identity
from app.db.session import dispose_engine, get_engine, get_session_factory

DEMO_COMPANIES: tuple[tuple[str, str], ...] = (
    ("Alder", "alder"),
    ("Birch", "birch"),
)

# (company_slug, identity_name, identity_type, role)
DEMO_IDENTITIES: tuple[tuple[str, str, str, str | None], ...] = (
    ("alder", "alder_feed", "feed", None),
    ("birch", "birch_feed", "feed", None),
    ("alder", "alder_finance", "reader", "finance"),
    ("alder", "alder_operations", "reader", "operations"),
    ("birch", "birch_finance", "reader", "finance"),
    ("birch", "birch_operations", "reader", "operations"),
)

REQUIRED_TABLES = frozenset(
    {
        "companies",
        "identities",
        "api_credentials",
        "documents",
        "document_revisions",
        "ingestion_events",
    }
)


@dataclass(frozen=True, slots=True)
class IssuedCredential:
    company_slug: str
    identity_name: str
    key_id: UUID
    api_key: str = field(repr=False)


@dataclass(slots=True)
class BootstrapResult:
    created_companies: list[str] = field(default_factory=list)
    existing_companies: list[str] = field(default_factory=list)
    created_identities: list[str] = field(default_factory=list)
    existing_identities: list[str] = field(default_factory=list)
    issued_credentials: list[IssuedCredential] = field(default_factory=list)
    skipped_identities_with_credentials: list[str] = field(default_factory=list)


class SchemaNotInitializedError(RuntimeError):
    """Raised when bootstrap runs against a database without the Stage 1 schema."""


def ensure_required_tables(engine: Engine) -> None:
    """Fail with an actionable message if migrations have not been applied."""

    present = set(inspect(engine).get_table_names())
    missing = sorted(REQUIRED_TABLES - present)
    if missing:
        raise SchemaNotInitializedError(
            "Database schema is not initialized. Run `alembic upgrade head` first. "
            f"Missing tables: {', '.join(missing)}."
        )


def bootstrap_database(
    session_factory: sessionmaker[Session],
    hmac_secret: str,
) -> BootstrapResult:
    """Create missing demo records in one transaction and return a summary.

    ``hmac_secret`` is used only to derive credential hashes; it is never stored
    in the database or included in the result.
    """

    if len(hmac_secret) < 32:
        raise ValueError("HMAC secret must be at least 32 characters.")

    result = BootstrapResult()

    with session_factory() as session:
        with session.begin():
            company_ids: dict[str, UUID] = {}

            for company_name, slug in DEMO_COMPANIES:
                inserted_id = session.execute(
                    pg_insert(Company)
                    .values(name=company_name, slug=slug)
                    .on_conflict_do_nothing(index_elements=["slug"])
                    .returning(Company.id)
                ).scalar_one_or_none()

                if inserted_id is not None:
                    company_ids[slug] = inserted_id
                    result.created_companies.append(company_name)
                else:
                    company_ids[slug] = session.execute(
                        select(Company.id).where(Company.slug == slug)
                    ).scalar_one()
                    result.existing_companies.append(company_name)

            identity_ids: dict[tuple[str, str], UUID] = {}

            for company_slug, identity_name, identity_type, role in DEMO_IDENTITIES:
                company_id = company_ids[company_slug]
                label = f"{company_slug}/{identity_name}"

                inserted_id = session.execute(
                    pg_insert(Identity)
                    .values(
                        company_id=company_id,
                        identity_name=identity_name,
                        identity_type=identity_type,
                        role=role,
                        is_active=True,
                    )
                    .on_conflict_do_nothing(
                        index_elements=["company_id", "identity_name"]
                    )
                    .returning(Identity.id)
                ).scalar_one_or_none()

                if inserted_id is not None:
                    identity_ids[(company_slug, identity_name)] = inserted_id
                    result.created_identities.append(label)
                else:
                    identity_ids[(company_slug, identity_name)] = session.execute(
                        select(Identity.id).where(
                            Identity.company_id == company_id,
                            Identity.identity_name == identity_name,
                        )
                    ).scalar_one()
                    result.existing_identities.append(label)

            for company_slug, identity_name, _identity_type, _role in DEMO_IDENTITIES:
                label = f"{company_slug}/{identity_name}"
                identity_id = identity_ids[(company_slug, identity_name)]

                # Serialize concurrent bootstrap runs for the same identity so
                # they cannot both decide that no credential exists.
                session.execute(
                    select(Identity.id)
                    .where(Identity.id == identity_id)
                    .with_for_update()
                ).scalar_one()

                has_any_credential = (
                    session.execute(
                        select(ApiCredential.id)
                        .where(ApiCredential.identity_id == identity_id)
                        .limit(1)
                    ).scalar_one_or_none()
                    is not None
                )
                if has_any_credential:
                    result.skipped_identities_with_credentials.append(label)
                    continue

                generated = generate_api_credential(hmac_secret)
                session.add(
                    ApiCredential(
                        identity_id=identity_id,
                        key_id=generated.key_id,
                        credential_hash=generated.credential_hash,
                    )
                )
                session.flush()
                result.issued_credentials.append(
                    IssuedCredential(
                        company_slug=company_slug,
                        identity_name=identity_name,
                        key_id=generated.key_id,
                        api_key=generated.api_key,
                    )
                )

    return result


def format_bootstrap_output(result: BootstrapResult) -> str:
    """Render a summary. Newly issued API keys appear once, under a warning."""

    lines = [
        "Bootstrap complete.",
        f"  Companies: created={len(result.created_companies)}, "
        f"existing={len(result.existing_companies)}",
        f"  Identities: created={len(result.created_identities)}, "
        f"existing={len(result.existing_identities)}",
        f"  Credentials: issued={len(result.issued_credentials)}, "
        f"existing left unchanged={len(result.skipped_identities_with_credentials)}",
    ]

    if result.issued_credentials:
        lines.extend(
            [
                "",
                "SENSITIVE: The demo API keys below are shown ONCE and cannot be recovered.",
                "Store them securely. Do not commit this output or write it to shared logs.",
                "",
            ]
        )
        for credential in result.issued_credentials:
            lines.append(
                f"  {credential.company_slug}/{credential.identity_name} "
                f"key_id={credential.key_id} api_key={credential.api_key}"
            )

    return "\n".join(lines)


def main() -> int:
    settings = get_settings()
    try:
        hmac_secret = settings.require_credential_hmac_secret()
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    engine: Engine | None = None
    try:
        engine = get_engine()
        ensure_required_tables(engine)
        result = bootstrap_database(get_session_factory(), hmac_secret)
    except SchemaNotInitializedError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    except SQLAlchemyError as exc:
        print(
            f"ERROR: Bootstrap failed and was rolled back ({type(exc).__name__}).",
            file=sys.stderr,
        )
        return 1
    finally:
        dispose_engine()

    print(format_bootstrap_output(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
