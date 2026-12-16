"""API credential schema constraint tests against PostgreSQL."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, insert, select, text
from sqlalchemy.engine import Connection

from app.db.models import ApiCredential, Identity
from tests.fixtures.data import (
    credential_values,
    expect_db_error,
    insert_company,
    insert_credential,
    insert_identity,
    seed_identity,
)


@pytest.mark.parametrize("identity_name", ["alder_feed", "alder_finance"])
def test_multiple_credentials_per_identity_are_allowed(
    db_conn: Connection,
    identity_name: str,
) -> None:
    company_id = insert_company(db_conn)
    identity_type = "feed" if identity_name.endswith("feed") else "reader"
    role = None if identity_type == "feed" else "finance"
    identity_id = insert_identity(db_conn, company_id, identity_name, identity_type, role)

    for index in range(3):
        insert_credential(db_conn, identity_id, credential_hash=bytes([index + 1]) * 32)

    rows = db_conn.execute(
        select(
            ApiCredential.key_id,
            ApiCredential.created_at,
            ApiCredential.expires_at,
            ApiCredential.revoked_at,
            ApiCredential.last_used_at,
        ).where(ApiCredential.identity_id == identity_id)
    ).all()
    assert len(rows) == 3
    assert len({row.key_id for row in rows}) == 3
    for row in rows:
        assert row.created_at.tzinfo is not None
        assert row.expires_at is None
        assert row.revoked_at is None
        assert row.last_used_at is None


def test_key_id_is_globally_unique_across_identities(db_conn: Connection) -> None:
    company_id = insert_company(db_conn)
    first_identity = insert_identity(db_conn, company_id, "alder_feed", "feed")
    second_identity = insert_identity(
        db_conn, company_id, "alder_finance", "reader", "finance"
    )
    shared_key_id = uuid4()

    insert_credential(db_conn, first_identity, key_id=shared_key_id)
    duplicate = credential_values(second_identity, key_id=shared_key_id)
    expect_db_error(
        db_conn,
        "23505",
        lambda: db_conn.execute(insert(ApiCredential).values(**duplicate)),
    )


def test_valid_32_byte_credential_hash_is_stored_as_bytea(db_conn: Connection) -> None:
    company_id = insert_company(db_conn)
    identity_id = seed_identity(db_conn, company_id)
    raw_hash = bytes(range(32))
    key_id = uuid4()

    db_conn.execute(
        insert(ApiCredential).values(
            identity_id=identity_id,
            key_id=key_id,
            credential_hash=raw_hash,
        )
    )

    row = db_conn.execute(
        select(
            ApiCredential.credential_hash,
            text("pg_typeof(api_credentials.credential_hash)::text"),
        ).where(ApiCredential.key_id == key_id)
    ).one()
    assert row[0] == raw_hash
    assert row[1] == "bytea"


@pytest.mark.parametrize("hash_length", [0, 1, 16, 31, 33, 64])
def test_credential_hash_length_check_constraint(
    db_conn: Connection,
    hash_length: int,
) -> None:
    company_id = insert_company(db_conn)
    identity_id = insert_identity(db_conn, company_id, "alder_feed", "feed")
    invalid = credential_values(identity_id, credential_hash=b"\x02" * hash_length)
    expect_db_error(
        db_conn,
        "23514",
        lambda: db_conn.execute(insert(ApiCredential).values(**invalid)),
    )


def test_credential_requires_existing_identity(db_conn: Connection) -> None:
    orphan = credential_values(uuid4())
    expect_db_error(
        db_conn,
        "23503",
        lambda: db_conn.execute(insert(ApiCredential).values(**orphan)),
    )


def test_expiration_revocation_and_last_used_timestamps_are_supported(
    db_conn: Connection,
) -> None:
    company_id = insert_company(db_conn)
    identity_id = seed_identity(db_conn, company_id)

    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(days=30)
    revoked_at = now - timedelta(minutes=5)
    last_used_at = now - timedelta(minutes=1)
    row = db_conn.execute(
        insert(ApiCredential)
        .values(
            identity_id=identity_id,
            key_id=uuid4(),
            credential_hash=b"\x03" * 32,
            expires_at=expires_at,
            revoked_at=revoked_at,
            last_used_at=last_used_at,
        )
        .returning(ApiCredential.expires_at, ApiCredential.revoked_at, ApiCredential.last_used_at)
    ).one()
    assert row.expires_at == expires_at
    assert row.revoked_at == revoked_at
    assert row.last_used_at == last_used_at


def test_deleting_identity_with_credentials_is_blocked(db_conn: Connection) -> None:
    company_id = insert_company(db_conn)
    identity_id = seed_identity(db_conn, company_id)
    expect_db_error(
        db_conn,
        "23503",
        lambda: db_conn.execute(delete(Identity).where(Identity.id == identity_id)),
    )
