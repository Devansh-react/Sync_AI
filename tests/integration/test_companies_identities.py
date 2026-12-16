"""Company and identity constraint tests against PostgreSQL."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, insert, select, update
from sqlalchemy.engine import Connection

from app.db.models import Company, Identity
from tests.fixtures.data import (
    company_values,
    expect_db_error,
    identity_values,
    insert_company,
    insert_identity,
)


def test_company_defaults_generate_uuid_and_timezone_aware_created_at(
    db_conn: Connection,
) -> None:
    before = datetime.now(timezone.utc) - timedelta(seconds=5)
    row = db_conn.execute(
        insert(Company)
        .values(name="Alder", slug="alder")
        .returning(Company.id, Company.created_at)
    ).one()
    after = datetime.now(timezone.utc) + timedelta(seconds=5)
    assert isinstance(row.id, UUID)
    assert row.created_at.tzinfo is not None
    assert before <= row.created_at <= after


def test_company_slug_is_globally_unique_but_name_is_not(db_conn: Connection) -> None:
    insert_company(db_conn, name="Alder", slug="alder")

    # Same name, different slug is allowed.
    other_id = insert_company(db_conn, name="Alder", slug="alder-two")
    assert isinstance(other_id, UUID)

    # Same slug, different name is rejected by UNIQUE(slug).
    duplicate = company_values(name="Other Alder", slug="alder")
    expect_db_error(
        db_conn,
        "23505",
        lambda: db_conn.execute(insert(Company).values(**duplicate)),
    )


def test_identity_name_is_scoped_to_company(db_conn: Connection) -> None:
    alder_id = insert_company(db_conn, "Alder", "alder")
    birch_id = insert_company(db_conn, "Birch", "birch")

    insert_identity(db_conn, alder_id, "shared_feed", "feed", None)
    insert_identity(db_conn, birch_id, "shared_feed", "feed", None)

    rows = db_conn.execute(
        select(Identity.company_id, Identity.identity_name).where(
            Identity.identity_name == "shared_feed"
        )
    ).all()
    assert {row.company_id for row in rows} == {alder_id, birch_id}

    duplicate_in_alder = identity_values(
        alder_id, identity_name="shared_feed", identity_type="reader", role="finance"
    )
    expect_db_error(
        db_conn,
        "23505",
        lambda: db_conn.execute(insert(Identity).values(**duplicate_in_alder)),
    )


def test_identity_requires_an_existing_company(db_conn: Connection) -> None:
    orphan = identity_values(uuid4(), identity_name="orphan_feed", identity_type="feed")
    expect_db_error(
        db_conn,
        "23503",
        lambda: db_conn.execute(insert(Identity).values(**orphan)),
    )


@pytest.mark.parametrize(
    ("identity_type", "role"),
    [
        ("feed", None),
        ("reader", "finance"),
        ("reader", "operations"),
    ],
)
def test_valid_identity_combinations_and_defaults(
    db_conn: Connection,
    identity_type: str,
    role: str | None,
) -> None:
    company_id = insert_company(db_conn)
    row = db_conn.execute(
        insert(Identity)
        .values(
            company_id=company_id,
            identity_name=f"valid_{identity_type}_{role}",
            identity_type=identity_type,
            role=role,
        )
        .returning(Identity.id, Identity.is_active, Identity.created_at)
    ).one()
    assert isinstance(row.id, UUID)
    assert row.is_active is True
    assert row.created_at.tzinfo is not None
    assert row.id is not None


@pytest.mark.parametrize(
    ("identity_type", "role"),
    [
        ("feed", "finance"),
        ("feed", "operations"),
        ("reader", None),
        ("reader", "admin"),
        ("reader", ""),
        ("service", None),
        ("FEED", None),
        ("READER", "finance"),
    ],
)
def test_identity_type_and_role_check_constraint(
    db_conn: Connection,
    identity_type: str,
    role: str | None,
) -> None:
    company_id = insert_company(db_conn)
    invalid = identity_values(
        company_id,
        identity_name="invalid_identity",
        identity_type=identity_type,
        role=role,
    )
    expect_db_error(
        db_conn,
        "23514",
        lambda: db_conn.execute(insert(Identity).values(**invalid)),
    )


def test_identity_is_active_can_be_disabled(db_conn: Connection) -> None:
    company_id = insert_company(db_conn)
    identity_id = insert_identity(db_conn, company_id, "alder_feed", "feed", None)
    db_conn.execute(update(Identity).where(Identity.id == identity_id).values(is_active=False))
    is_active = db_conn.execute(
        select(Identity.is_active).where(Identity.id == identity_id)
    ).scalar_one()
    assert is_active is False


def test_company_with_identity_cannot_be_deleted(db_conn: Connection) -> None:
    company_id = insert_company(db_conn)
    insert_identity(db_conn, company_id, "alder_feed", "feed", None)
    expect_db_error(
        db_conn,
        "23503",
        lambda: db_conn.execute(delete(Company).where(Company.id == company_id)),
    )
