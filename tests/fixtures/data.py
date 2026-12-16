"""Reusable Alder/Birch sample data and Core insert builders.

These helpers use SQLAlchemy Core so they bypass the ORM before_flush validator
and exercise the real PostgreSQL schema.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import insert, update
from sqlalchemy.engine import Connection
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.db.models import (
    ApiCredential,
    Company,
    Document,
    DocumentRevision,
    Identity,
    IngestionEvent,
)

ALDER_NAME = "Alder"
ALDER_SLUG = "alder"
BIRCH_NAME = "Birch"
BIRCH_SLUG = "birch"

DEMO_IDENTITY_SPECS: tuple[tuple[str, str, str, str | None], ...] = (
    ("alder", "alder_feed", "feed", None),
    ("birch", "birch_feed", "feed", None),
    ("alder", "alder_finance", "reader", "finance"),
    ("alder", "alder_operations", "reader", "operations"),
    ("birch", "birch_finance", "reader", "finance"),
    ("birch", "birch_operations", "reader", "operations"),
)

UPSERT_FIELDS: dict[str, Any] = {
    "operation": "upsert",
    "supplier": "Acme Supply",
    "visibility": "finance",
    "excerpt": "Net 30 payment terms.",
}
WITHDRAW_FIELDS: dict[str, Any] = {
    "operation": "withdraw",
    "supplier": None,
    "visibility": None,
    "excerpt": None,
}


# --------------------------------------------------------------------- row factories


def company_values(name: str = ALDER_NAME, slug: str | None = None, **overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "id": uuid4(),
        "name": name,
        "slug": slug if slug is not None else name.lower(),
    }
    row.update(overrides)
    return row


def identity_values(
    company_id: UUID,
    identity_name: str = "alder_feed",
    identity_type: str = "feed",
    role: str | None = None,
    **overrides: Any,
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "id": uuid4(),
        "company_id": company_id,
        "identity_name": identity_name,
        "identity_type": identity_type,
        "role": role,
    }
    row.update(overrides)
    return row


def credential_values(
    identity_id: UUID,
    key_id: UUID | None = None,
    credential_hash: bytes | None = None,
    **overrides: Any,
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "id": uuid4(),
        "identity_id": identity_id,
        "key_id": key_id if key_id is not None else uuid4(),
        "credential_hash": credential_hash if credential_hash is not None else b"\x01" * 32,
    }
    row.update(overrides)
    return row


def document_values(
    company_id: UUID,
    external_document_id: str = "DOC-101",
    latest_revision_id: UUID | None = None,
    **overrides: Any,
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "id": uuid4(),
        "company_id": company_id,
        "external_document_id": external_document_id,
        "latest_revision_id": latest_revision_id,
    }
    row.update(overrides)
    return row


def revision_values(
    document_id: UUID,
    revision: int = 1,
    operation: str = "upsert",
    supplier: str | None = "Acme Supply",
    visibility: str | None = "finance",
    excerpt: str | None = "Net 30 payment terms.",
    **overrides: Any,
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "id": uuid4(),
        "document_id": document_id,
        "revision": revision,
        "operation": operation,
        "supplier": supplier,
        "visibility": visibility,
        "excerpt": excerpt,
    }
    row.update(overrides)
    return row


def event_values(
    company_id: UUID,
    document_id: UUID | None = None,
    event_id: str = "EVT-001",
    revision: int = 1,
    payload: dict[str, Any] | None = None,
    status: str = "applied",
    **overrides: Any,
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "id": uuid4(),
        "company_id": company_id,
        "document_id": document_id,
        "event_id": event_id,
        "revision": revision,
        "payload": payload
        if payload is not None
        else {
            "document_id": "DOC-101",
            "revision": revision,
            "operation": "upsert",
            "supplier": "Acme Supply",
            "visibility": "finance",
            "excerpt": "Net 30 payment terms.",
        },
        "status": status,
    }
    row.update(overrides)
    return row


# --------------------------------------------------------------------- insert helpers


def insert_company(
    conn: Connection,
    name: str = ALDER_NAME,
    slug: str | None = None,
) -> UUID:
    row = company_values(name=name, slug=slug)
    conn.execute(insert(Company).values(**row))
    return row["id"]


def insert_identity(
    conn: Connection,
    company_id: UUID,
    identity_name: str = "alder_feed",
    identity_type: str = "feed",
    role: str | None = None,
) -> UUID:
    row = identity_values(
        company_id,
        identity_name=identity_name,
        identity_type=identity_type,
        role=role,
    )
    conn.execute(insert(Identity).values(**row))
    return row["id"]


def insert_credential(
    conn: Connection,
    identity_id: UUID,
    key_id: UUID | None = None,
    credential_hash: bytes | None = None,
) -> UUID:
    row = credential_values(
        identity_id,
        key_id=key_id,
        credential_hash=credential_hash,
    )
    conn.execute(insert(ApiCredential).values(**row))
    return row["id"]


def insert_document(
    conn: Connection,
    company_id: UUID,
    external_document_id: str = "DOC-101",
    latest_revision_id: UUID | None = None,
) -> UUID:
    row = document_values(
        company_id,
        external_document_id=external_document_id,
        latest_revision_id=latest_revision_id,
    )
    conn.execute(insert(Document).values(**row))
    return row["id"]


def insert_revision(
    conn: Connection,
    document_id: UUID,
    revision: int = 1,
    operation: str = "upsert",
    supplier: str | None = "Acme Supply",
    visibility: str | None = "finance",
    excerpt: str | None = "Net 30 payment terms.",
) -> UUID:
    row = revision_values(
        document_id,
        revision=revision,
        operation=operation,
        supplier=supplier,
        visibility=visibility,
        excerpt=excerpt,
    )
    conn.execute(insert(DocumentRevision).values(**row))
    return row["id"]


def insert_document_with_revisions(
    conn: Connection,
    company_id: UUID,
    external_document_id: str = "DOC-101",
    revisions: list[dict[str, Any]] | None = None,
) -> tuple[UUID, list[UUID]]:
    """Insert a document and ordered revisions, pointing at the last one."""

    document_id = insert_document(conn, company_id, external_document_id)
    specs = revisions if revisions is not None else [{"revision": 1, **UPSERT_FIELDS}]
    revision_ids: list[UUID] = []
    for spec in specs:
        revision_id = insert_revision(conn, document_id, **spec)
        revision_ids.append(revision_id)
        conn.execute(
            update(Document)
            .where(Document.id == document_id)
            .values(latest_revision_id=revision_id)
        )
    return document_id, revision_ids


def insert_event(
    conn: Connection,
    company_id: UUID,
    document_id: UUID | None,
    event_id: str = "EVT-001",
    revision: int = 1,
    payload: dict[str, Any] | None = None,
    status: str = "applied",
) -> UUID:
    row = event_values(
        company_id,
        document_id=document_id,
        event_id=event_id,
        revision=revision,
        payload=payload,
        status=status,
    )
    conn.execute(insert(IngestionEvent).values(**row))
    return row["id"]


def seed_identity(
    conn: Connection,
    company_id: UUID,
    identity_name: str = "alder_feed",
    identity_type: str = "feed",
    role: str | None = None,
) -> UUID:
    """Insert identity and one valid 32-byte credential for convenience."""

    identity_id = insert_identity(
        conn,
        company_id,
        identity_name=identity_name,
        identity_type=identity_type,
        role=role,
    )
    insert_credential(conn, identity_id)
    return identity_id


# --------------------------------------------------------------------- error helpers


def expect_db_error(
    conn: Connection,
    sqlstate: str,
    operation: Callable[[], Any],
    *,
    exc_type: type[DBAPIError] = IntegrityError,
) -> DBAPIError:
    """Run an operation in a savepoint and assert its PostgreSQL SQLSTATE."""

    with pytest.raises(exc_type) as exc_info:
        with conn.begin_nested():
            operation()
    orig = getattr(exc_info.value, "orig", None)
    actual_sqlstate = getattr(orig, "sqlstate", None)
    assert actual_sqlstate == sqlstate, (
        f"Expected SQLSTATE {sqlstate}, got {actual_sqlstate}: {exc_info.value}"
    )
    return exc_info.value
