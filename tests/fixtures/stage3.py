"""Shared helpers for Stage 3 event ingestion tests."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Iterator
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.db.models import Document, DocumentRevision, IngestionEvent
from app.services.company_provisioning import CompanyProvisioningResult
from app.services.event_ingestion_service import (
    EventConflictError,
    EventIngestionInput,
    EventIngestionResult,
    ingest_event,
)
from tests.fixtures.stage2 import (
    bearer_headers,
    build_admin_test_app,
    make_stage2_settings,
    provision_test_company,
)


@dataclass(frozen=True, slots=True)
class Stage3Context:
    company: CompanyProvisioningResult
    settings: Settings
    client: TestClient


@pytest.fixture
def stage3_context(
    committed_engine: Engine,
    session_factory: sessionmaker[Session],
) -> Iterator[Stage3Context]:
    """Provision one company and expose a TestClient with test DB overrides."""

    del committed_engine
    settings = make_stage2_settings(
        credential_last_used_update_interval_seconds=0
    )
    company = provision_test_company(session_factory, settings)
    app = build_admin_test_app(session_factory, settings)
    with TestClient(app) as client:
        yield Stage3Context(company=company, settings=settings, client=client)


def upsert_payload(
    *,
    event_id: str = "evt-1",
    document_id: str = "doc-1",
    revision: int = 1,
    supplier: str = "Kite Bearings",
    visibility: str = "finance",
    excerpt: str = "Payment terms: net 45 days.",
) -> dict[str, Any]:
    return {
        "event_id": event_id,
        "document_id": document_id,
        "revision": revision,
        "operation": "upsert",
        "supplier": supplier,
        "visibility": visibility,
        "excerpt": excerpt,
    }


def withdraw_payload(
    *,
    event_id: str = "evt-withdraw-1",
    document_id: str = "doc-1",
    revision: int = 2,
    **overrides: Any,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "event_id": event_id,
        "document_id": document_id,
        "revision": revision,
        "operation": "withdraw",
    }
    payload.update(overrides)
    return payload


def make_event_input(payload: dict[str, Any]) -> EventIngestionInput:
    return EventIngestionInput(
        event_id=payload["event_id"],
        document_id=payload["document_id"],
        revision=payload["revision"],
        operation=payload["operation"],
        supplier=payload.get("supplier"),
        visibility=payload.get("visibility"),
        excerpt=payload.get("excerpt"),
    )


def run_ingest(
    session_factory: sessionmaker[Session],
    company_id: UUID,
    payload: dict[str, Any],
) -> EventIngestionResult:
    with session_factory() as session:
        return ingest_event(session, company_id, make_event_input(payload))


def run_ingest_outcome(
    session_factory: sessionmaker[Session],
    company_id: UUID,
    payload: dict[str, Any],
) -> tuple[str, EventIngestionResult | str]:
    """Return ``("ok", result)`` or ``("conflict", message)`` for races."""

    try:
        return ("ok", run_ingest(session_factory, company_id, payload))
    except EventConflictError as exc:
        return ("conflict", str(exc))


def post_event(
    client: TestClient,
    api_key: str,
    payload: dict[str, Any],
    **kwargs: Any,
):
    return client.post(
        "/events",
        headers=bearer_headers(api_key),
        json=payload,
        **kwargs,
    )


@dataclass(frozen=True, slots=True)
class RevisionSnapshot:
    id: UUID
    revision: int
    operation: str
    supplier: str | None
    visibility: str | None
    excerpt: str | None


@dataclass(frozen=True, slots=True)
class DocumentSnapshot:
    document_id: UUID
    company_id: UUID
    external_document_id: str
    latest_revision_id: UUID | None
    latest_revision: int | None
    revisions: tuple[RevisionSnapshot, ...]


@dataclass(frozen=True, slots=True)
class EventSnapshot:
    event_id: str
    revision: int
    status: str
    payload: dict[str, Any]
    document_id: UUID | None


def document_snapshot(
    session_factory: sessionmaker[Session],
    company_id: UUID,
    external_document_id: str,
) -> DocumentSnapshot | None:
    with session_factory() as session:
        document = session.execute(
            select(Document).where(
                Document.company_id == company_id,
                Document.external_document_id == external_document_id,
            )
        ).scalar_one_or_none()
        if document is None:
            return None

        revisions = (
            session.execute(
                select(DocumentRevision)
                .where(DocumentRevision.document_id == document.id)
                .order_by(DocumentRevision.revision)
            )
            .scalars()
            .all()
        )
        latest_revision = None
        if document.latest_revision_id is not None:
            latest_revision = session.execute(
                select(DocumentRevision.revision).where(
                    DocumentRevision.id == document.latest_revision_id
                )
            ).scalar_one_or_none()

        return DocumentSnapshot(
            document_id=document.id,
            company_id=document.company_id,
            external_document_id=document.external_document_id,
            latest_revision_id=document.latest_revision_id,
            latest_revision=latest_revision,
            revisions=tuple(
                RevisionSnapshot(
                    id=row.id,
                    revision=row.revision,
                    operation=row.operation,
                    supplier=row.supplier,
                    visibility=row.visibility,
                    excerpt=row.excerpt,
                )
                for row in revisions
            ),
        )


def event_snapshots(
    session_factory: sessionmaker[Session],
    company_id: UUID,
) -> tuple[EventSnapshot, ...]:
    with session_factory() as session:
        rows = (
            session.execute(
                select(IngestionEvent)
                .where(IngestionEvent.company_id == company_id)
                .order_by(IngestionEvent.event_id)
            )
            .scalars()
            .all()
        )
        return tuple(
            EventSnapshot(
                event_id=row.event_id,
                revision=row.revision,
                status=row.status,
                payload=dict(row.payload),
                document_id=row.document_id,
            )
            for row in rows
        )


def event_snapshot(
    session_factory: sessionmaker[Session],
    company_id: UUID,
    event_id: str,
) -> EventSnapshot | None:
    for snapshot in event_snapshots(session_factory, company_id):
        if snapshot.event_id == event_id:
            return snapshot
    return None


def count_documents(session_factory: sessionmaker[Session]) -> int:
    with session_factory() as session:
        return session.execute(
            select(func.count()).select_from(Document)
        ).scalar_one()


def count_revisions(session_factory: sessionmaker[Session]) -> int:
    with session_factory() as session:
        return session.execute(
            select(func.count()).select_from(DocumentRevision)
        ).scalar_one()


def count_events(session_factory: sessionmaker[Session]) -> int:
    with session_factory() as session:
        return session.execute(
            select(func.count()).select_from(IngestionEvent)
        ).scalar_one()


@pytest.fixture
def inject_failure(
    committed_engine: Engine,
) -> Iterator[Callable[[str, str], None]]:
    """Create a real PostgreSQL trigger that raises at a chosen write point.

    ``table`` and ``timing`` are test-controlled constants. Generated
    identifiers are internal UUID hex strings, never request data.
    """

    created: list[tuple[str, str, str]] = []

    def _inject(table: str, timing: str) -> None:
        suffix = uuid4().hex[:12]
        function = f"fn_synq_test_fail_{suffix}"
        trigger = f"trg_synq_test_fail_{suffix}"
        with committed_engine.begin() as connection:
            connection.execute(
                text(
                    f"""
                    CREATE FUNCTION {function}() RETURNS trigger
                    LANGUAGE plpgsql
                    AS $$
                    BEGIN
                        RAISE EXCEPTION 'injected Stage 3 failure'
                            USING ERRCODE = 'P0001';
                    END;
                    $$;
                    """
                )
            )
            created.append((trigger, function, table))
            connection.execute(
                text(
                    f"""
                    CREATE TRIGGER {trigger} {timing}
                    ON {table}
                    FOR EACH ROW
                    EXECUTE FUNCTION {function}();
                    """
                )
            )

    try:
        yield _inject
    finally:
        if created:
            with committed_engine.begin() as connection:
                for trigger, function, table in reversed(created):
                    connection.execute(
                        text(f"DROP TRIGGER IF EXISTS {trigger} ON {table}")
                    )
                    connection.execute(
                        text(f"DROP FUNCTION IF EXISTS {function}()")
                    )
