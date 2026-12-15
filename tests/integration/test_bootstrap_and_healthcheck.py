"""Integration tests for bootstrap idempotency and database health checks."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, select, update
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.credentials import derive_credential_hash
from app.db.models import ApiCredential, Company, Identity
from scripts.bootstrap import (
    DEMO_IDENTITIES,
    BootstrapResult,
    SchemaNotInitializedError,
    bootstrap_database,
    ensure_required_tables,
    format_bootstrap_output,
)
from scripts.db_healthcheck import (
    REQUIRED_TABLES,
    check_database,
    wait_for_database,
)
from tests.fixtures.data import (
    insert_company,
    insert_credential,
    insert_identity,
)
from tests.fixtures.database import (
    create_disposable_database,
    drop_disposable_database,
)

HMAC_SECRET = "integration-test-hmac-secret-0123456789abcdef"


def _company_snapshot(
    session_factory: sessionmaker[Session],
) -> list[tuple[str, str, str]]:
    with session_factory() as session:
        rows = session.execute(
            select(Identity.identity_name, Identity.identity_type, Identity.role, Company.slug)
            .join(Company, Company.id == Identity.company_id)
            .order_by(Company.slug, Identity.identity_name)
        ).all()
    return [(row.slug, row.identity_name, f"{row.identity_type}:{row.role}") for row in rows]


def test_bootstrap_creates_expected_demo_data_and_verifiable_hmac_credentials(
    committed_engine: Engine,
    session_factory: sessionmaker[Session],
) -> None:
    del committed_engine  # ensures truncation/isolation of committed tables
    result = bootstrap_database(session_factory, HMAC_SECRET)

    assert result.created_companies == ["Alder", "Birch"]
    assert result.existing_companies == []
    assert len(result.created_identities) == 6
    assert set(result.created_identities) == {
        f"{company}/{identity}" for company, identity, _, _ in DEMO_IDENTITIES
    }
    assert result.existing_identities == []
    assert len(result.issued_credentials) == 6
    assert result.skipped_identities_with_credentials == []

    with session_factory() as session:
        companies = session.execute(
            select(Company.name, Company.slug).order_by(Company.slug)
        ).all()
        assert [(row.name, row.slug) for row in companies] == [
            ("Alder", "alder"),
            ("Birch", "birch"),
        ]

        identities = session.execute(
            select(
                Company.slug,
                Identity.identity_name,
                Identity.identity_type,
                Identity.role,
                Identity.is_active,
            )
            .join(Company, Company.id == Identity.company_id)
            .order_by(Company.slug, Identity.identity_name)
        ).all()
        assert {
            (row.slug, row.identity_name, row.identity_type, row.role, row.is_active)
            for row in identities
        } == {(slug, name, kind, role, True) for slug, name, kind, role in DEMO_IDENTITIES}

        credentials = session.execute(select(ApiCredential)).scalars().all()
        assert len(credentials) == 6
        by_key_id = {credential.key_id: credential for credential in credentials}
        assert len(by_key_id) == 6
        for issued in result.issued_credentials:
            stored = by_key_id[issued.key_id]
            assert len(stored.credential_hash) == 32
            assert stored.credential_hash == derive_credential_hash(issued.api_key, HMAC_SECRET)
            assert stored.credential_hash != issued.api_key.encode("utf-8")
            assert stored.expires_at is None
            assert stored.revoked_at is None
            assert stored.created_at.tzinfo is not None

        # One credential per identity, and every credential belongs to a distinct identity.
        assert len({credential.identity_id for credential in credentials}) == 6


def test_bootstrap_output_marks_new_api_keys_as_sensitive_once(
    committed_engine: Engine,
    session_factory: sessionmaker[Session],
) -> None:
    del committed_engine
    result = bootstrap_database(session_factory, HMAC_SECRET)
    output = format_bootstrap_output(result)

    assert "SENSITIVE" in output
    assert "shown ONCE" in output
    assert output.count("api_key=") == 6
    for issued in result.issued_credentials:
        assert issued.api_key in output
        assert str(issued.key_id) in output
        assert issued.api_key not in repr(issued)
        assert issued.api_key not in repr(result)


def test_bootstrap_is_idempotent_and_does_not_rotate_even_revoked_credentials(
    committed_engine: Engine,
    session_factory: sessionmaker[Session],
) -> None:
    del committed_engine
    first = bootstrap_database(session_factory, HMAC_SECRET)
    assert len(first.issued_credentials) == 6

    revoked_key_id = first.issued_credentials[0].key_id
    now = datetime.now(timezone.utc)
    with session_factory() as session, session.begin():
        session.execute(
            update(ApiCredential)
            .where(ApiCredential.key_id == revoked_key_id)
            .values(revoked_at=now, expires_at=now - timedelta(days=1))
        )

    with session_factory() as session:
        before = sorted(
            (
                credential.key_id,
                credential.identity_id,
                credential.credential_hash,
                credential.revoked_at,
                credential.expires_at,
                credential.last_used_at,
            )
            for credential in session.execute(select(ApiCredential)).scalars().all()
        )

    second = bootstrap_database(session_factory, HMAC_SECRET)

    assert second.created_companies == []
    assert second.created_identities == []
    assert second.issued_credentials == []
    assert len(second.skipped_identities_with_credentials) == 6
    assert set(second.existing_companies) == {"Alder", "Birch"}
    assert len(second.existing_identities) == 6

    with session_factory() as session:
        after = sorted(
            (
                credential.key_id,
                credential.identity_id,
                credential.credential_hash,
                credential.revoked_at,
                credential.expires_at,
                credential.last_used_at,
            )
            for credential in session.execute(select(ApiCredential)).scalars().all()
        )
        assert after == before
        assert session.execute(select(ApiCredential.key_id)).all().__len__() == 6
        revoked = session.execute(
            select(ApiCredential.revoked_at, ApiCredential.expires_at).where(
                ApiCredential.key_id == revoked_key_id
            )
        ).one()
        assert revoked.revoked_at == now
        assert revoked.expires_at == now - timedelta(days=1)

    second_output = format_bootstrap_output(second)
    assert "SENSITIVE" not in second_output
    assert "api_key=" not in second_output
    for credential in first.issued_credentials:
        assert credential.api_key not in second_output


def test_bootstrap_creates_only_missing_records_without_overwriting_existing(
    committed_engine: Engine,
    session_factory: sessionmaker[Session],
) -> None:
    # Pre-seed Alder under a custom name plus one existing identity/credential.
    with committed_engine.begin() as connection:
        alder_id = insert_company(connection, "Alder Custom", "alder")
        feed_id = insert_identity(connection, alder_id, "alder_feed", "feed", None)
        existing_key_id = uuid4()
        existing_hash = b"\xab" * 32
        existing_row_id = insert_credential(
            connection,
            feed_id,
            key_id=existing_key_id,
            credential_hash=existing_hash,
        )

    result = bootstrap_database(session_factory, HMAC_SECRET)

    assert result.created_companies == ["Birch"]
    assert result.existing_companies == ["Alder"]
    assert set(result.created_identities) == {
        "alder/alder_finance",
        "alder/alder_operations",
        "birch/birch_feed",
        "birch/birch_finance",
        "birch/birch_operations",
    }
    assert result.existing_identities == ["alder/alder_feed"]
    assert len(result.issued_credentials) == 5
    assert result.skipped_identities_with_credentials == ["alder/alder_feed"]

    with session_factory() as session:
        alder = session.execute(select(Company).where(Company.slug == "alder")).scalar_one()
        assert alder.name == "Alder Custom"  # existing row is not overwritten
        alder_feed_credentials = session.execute(
            select(ApiCredential).where(ApiCredential.identity_id == feed_id)
        ).scalars().all()
        assert len(alder_feed_credentials) == 1
        assert alder_feed_credentials[0].id == existing_row_id
        assert alder_feed_credentials[0].key_id == existing_key_id
        assert alder_feed_credentials[0].credential_hash == existing_hash

    assert len(_company_snapshot(session_factory)) == 6


def test_bootstrap_requires_migrated_schema(base_database_url: str) -> None:
    database = create_disposable_database(base_database_url)
    engine = create_engine(database.url)
    try:
        with pytest.raises(SchemaNotInitializedError, match="alembic upgrade head"):
            ensure_required_tables(engine)
    finally:
        engine.dispose()
        drop_disposable_database(base_database_url, database)


def test_format_empty_bootstrap_result_has_no_sensitive_output() -> None:
    output = format_bootstrap_output(BootstrapResult())
    assert "SENSITIVE" not in output
    assert "api_key=" not in output


def test_healthcheck_reports_ready_migrated_test_database(
    db_engine: Engine,
    test_database: object,
) -> None:
    health = check_database(db_engine)
    assert health.database == test_database.name  # type: ignore[attr-defined]
    assert health.tables_present == REQUIRED_TABLES
    assert health.tables_missing == ()
    assert health.alembic_revision == "0001_initial_schema"
    assert health.schema_ready is True
    assert health.server_version

    retried = wait_for_database(db_engine, wait_seconds=0.1, interval_seconds=0.01)
    assert retried == health


def test_healthcheck_reports_missing_schema_on_empty_database(
    base_database_url: str,
) -> None:
    database = create_disposable_database(base_database_url)
    engine = create_engine(database.url)
    try:
        health = check_database(engine)
        assert health.database == database.name
        assert health.tables_present == ()
        assert set(health.tables_missing) == set(REQUIRED_TABLES)
        assert health.alembic_revision is None
        assert health.schema_ready is False
    finally:
        engine.dispose()
        drop_disposable_database(base_database_url, database)
