"""Ingestion event ledger, JSONB, composite FK, and commit-guard tests."""

from __future__ import annotations

import json
from uuid import uuid4

import pytest
from sqlalchemy import insert, select, text, update
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import IntegrityError

from app.db.models import Company, Document, IngestionEvent
from tests.fixtures.data import (
    event_values,
    expect_db_error,
    insert_company,
    insert_document,
    insert_event,
)


# --------------------------------------------------------------------- transactional (rolled back)


def test_event_id_is_unique_within_company_but_reusable_across_companies(
    db_conn: Connection,
) -> None:
    alder_id = insert_company(db_conn, "Alder", "alder")
    birch_id = insert_company(db_conn, "Birch", "birch")
    alder_doc = insert_document(db_conn, alder_id, "DOC-101")
    birch_doc = insert_document(db_conn, birch_id, "DOC-101")

    first = insert_event(db_conn, alder_id, alder_doc, "EVT-001", revision=1)
    second = insert_event(db_conn, birch_id, birch_doc, "EVT-001", revision=1)
    assert first != second

    duplicate_in_alder = event_values(
        alder_id, alder_doc, event_id="EVT-001", revision=2
    )
    expect_db_error(
        db_conn,
        "23505",
        lambda: db_conn.execute(insert(IngestionEvent).values(**duplicate_in_alder)),
    )

    found = db_conn.execute(
        select(IngestionEvent.company_id, IngestionEvent.event_id)
        .where(IngestionEvent.company_id.in_([alder_id, birch_id]))
        .order_by(IngestionEvent.event_id, IngestionEvent.company_id)
    ).all()
    assert len(found) == 2
    assert {row.company_id for row in found} == {alder_id, birch_id}


@pytest.mark.parametrize("revision_number", [0, -1, -50])
def test_event_revision_must_be_greater_than_zero_in_database(
    db_conn: Connection,
    revision_number: int,
) -> None:
    company_id = insert_company(db_conn)
    document_id = insert_document(db_conn, company_id)
    invalid = event_values(
        company_id, document_id, event_id="EVT-BAD-REV", revision=revision_number
    )
    expect_db_error(
        db_conn,
        "23514",
        lambda: db_conn.execute(insert(IngestionEvent).values(**invalid)),
    )


@pytest.mark.parametrize("status", ["failed", "rejected", "completed", "APPLIED", ""])
def test_event_status_check_constraint(db_conn: Connection, status: str) -> None:
    company_id = insert_company(db_conn)
    document_id = insert_document(db_conn, company_id)
    invalid = event_values(
        company_id, document_id, event_id="EVT-BAD-STATUS", status=status
    )
    expect_db_error(
        db_conn,
        "23514",
        lambda: db_conn.execute(insert(IngestionEvent).values(**invalid)),
    )


@pytest.mark.parametrize("status", ["applied", "stale", "duplicate_revision"])
def test_finalized_events_require_a_document_even_at_statement_time(
    db_conn: Connection,
    status: str,
) -> None:
    company_id = insert_company(db_conn)
    invalid = event_values(
        company_id, document_id=None, event_id=f"EVT-NO-DOC-{status}", status=status
    )
    # Immediate CHECK: only 'processing' may temporarily have document_id NULL.
    expect_db_error(
        db_conn,
        "23514",
        lambda: db_conn.execute(insert(IngestionEvent).values(**invalid)),
    )


def test_processing_reservation_can_be_linked_and_finalized_in_one_transaction(
    db_conn: Connection,
) -> None:
    company_id = insert_company(db_conn)
    document_id = insert_document(db_conn, company_id)

    reserved_id = insert_event(
        db_conn, company_id, None, "EVT-FLOW", revision=1, status="processing"
    )
    reserved = db_conn.execute(
        select(IngestionEvent.status, IngestionEvent.document_id).where(
            IngestionEvent.id == reserved_id
        )
    ).one()
    assert reserved.status == "processing"
    assert reserved.document_id is None

    db_conn.execute(
        update(IngestionEvent)
        .where(IngestionEvent.id == reserved_id)
        .values(status="applied", document_id=document_id)
    )
    finalized = db_conn.execute(
        select(IngestionEvent.status, IngestionEvent.document_id).where(
            IngestionEvent.id == reserved_id
        )
    ).one()
    assert finalized.status == "applied"
    assert finalized.document_id == document_id


@pytest.mark.parametrize("status", ["applied", "stale", "duplicate_revision"])
def test_each_final_status_is_accepted_with_a_document(
    db_conn: Connection,
    status: str,
) -> None:
    company_id = insert_company(db_conn)
    document_id = insert_document(db_conn, company_id)
    row = db_conn.execute(
        insert(IngestionEvent)
        .values(
            **event_values(
                company_id,
                document_id,
                event_id=f"EVT-{status}",
                revision=1,
                status=status,
            )
        )
        .returning(IngestionEvent.status, IngestionEvent.document_id)
    ).one()
    assert row.status == status
    assert row.document_id == document_id


def test_composite_fk_rejects_document_from_another_company(db_conn: Connection) -> None:
    alder_id = insert_company(db_conn, "Alder", "alder")
    birch_id = insert_company(db_conn, "Birch", "birch")
    birch_doc = insert_document(db_conn, birch_id, "DOC-BIRCH")

    # Alder event referencing Birch's document must be rejected even though both
    # the company and the document exist individually.
    cross_company = event_values(
        alder_id, birch_doc, event_id="EVT-CROSS", revision=1, status="applied"
    )
    expect_db_error(
        db_conn,
        "23503",
        lambda: db_conn.execute(insert(IngestionEvent).values(**cross_company)),
    )

    # Unknown company with no document is rejected by the company FK.
    unknown_company = event_values(
        uuid4(), None, event_id="EVT-ORPHAN", revision=1, status="processing"
    )
    expect_db_error(
        db_conn,
        "23503",
        lambda: db_conn.execute(insert(IngestionEvent).values(**unknown_company)),
    )


def test_jsonb_payload_comparison_is_key_order_independent(db_conn: Connection) -> None:
    company_id = insert_company(db_conn)
    document_id = insert_document(db_conn, company_id)
    payload_a = {
        "document_id": "DOC-101",
        "revision": 1,
        "nested": {"supplier": "Acme", "visibility": "finance"},
        "tags": ["one", "two"],
    }
    payload_b = {
        "tags": ["one", "two"],
        "nested": {"visibility": "finance", "supplier": "Acme"},
        "revision": 1,
        "document_id": "DOC-101",
    }
    payload_changed = {**payload_a, "revision": 2}

    event_id = insert_event(
        db_conn,
        company_id,
        document_id,
        "EVT-JSONB",
        revision=1,
        payload=payload_a,
        status="applied",
    )
    equal_in_db = db_conn.execute(
        text(
            """
            SELECT payload = CAST(CAST(:other AS text) AS jsonb) AS is_equal,
                   pg_typeof(payload)::text AS payload_type
            FROM ingestion_events
            WHERE id = :id
            """
        ),
        {"other": json.dumps(payload_b), "id": event_id},
    ).one()
    assert equal_in_db.is_equal is True
    assert equal_in_db.payload_type == "jsonb"

    changed_in_db = db_conn.execute(
        text(
            """
            SELECT payload = CAST(CAST(:other AS text) AS jsonb) AS is_equal
            FROM ingestion_events
            WHERE id = :id
            """
        ),
        {"other": json.dumps(payload_changed), "id": event_id},
    ).scalar_one()
    assert changed_in_db is False

    stored = db_conn.execute(
        select(IngestionEvent.payload).where(IngestionEvent.id == event_id)
    ).scalar_one()
    assert stored == payload_b == payload_a


def test_event_history_can_be_inspected_by_company_and_document(db_conn: Connection) -> None:
    company_id = insert_company(db_conn)
    other_company_id = insert_company(db_conn, "Birch", "birch")
    document_id = insert_document(db_conn, company_id, "DOC-HISTORY")
    other_document_id = insert_document(db_conn, company_id, "DOC-OTHER")
    foreign_document_id = insert_document(db_conn, other_company_id, "DOC-FOREIGN")

    insert_event(db_conn, company_id, document_id, "EVT-1", 1, status="applied")
    insert_event(db_conn, company_id, document_id, "EVT-2", 2, status="stale")
    insert_event(
        db_conn, company_id, document_id, "EVT-3", 3, status="duplicate_revision"
    )
    insert_event(db_conn, company_id, other_document_id, "EVT-4", 1, status="applied")
    insert_event(
        db_conn, other_company_id, foreign_document_id, "EVT-5", 1, status="applied"
    )

    history = db_conn.execute(
        select(IngestionEvent.event_id, IngestionEvent.revision, IngestionEvent.status)
        .where(
            IngestionEvent.company_id == company_id,
            IngestionEvent.document_id == document_id,
        )
        .order_by(IngestionEvent.revision)
    ).all()
    assert [(row.revision, row.event_id, row.status) for row in history] == [
        (1, "EVT-1", "applied"),
        (2, "EVT-2", "stale"),
        (3, "EVT-3", "duplicate_revision"),
    ]


# --------------------------------------------------------------------- committed (deferred trigger)


def test_finalized_event_commits_successfully(committed_engine: Engine) -> None:
    with committed_engine.begin() as connection:
        company_id = insert_company(connection)
        document_id = insert_document(connection, company_id)
        event_id = insert_event(
            connection, company_id, document_id, "EVT-COMMIT-OK", status="applied"
        )

    with committed_engine.connect() as connection:
        row = connection.execute(
            select(
                IngestionEvent.status,
                IngestionEvent.document_id,
                IngestionEvent.company_id,
            ).where(IngestionEvent.id == event_id)
        ).one()
        assert row.status == "applied"
        assert row.document_id == document_id
        assert row.company_id == company_id


def test_processing_event_without_document_cannot_be_committed(
    committed_engine: Engine,
) -> None:
    with pytest.raises(IntegrityError) as exc_info:
        with committed_engine.begin() as connection:
            company_id = insert_company(connection)
            insert_event(
                connection, company_id, None, "EVT-PROC-NULL", status="processing"
            )

    assert exc_info.value.orig.sqlstate == "23514"
    with committed_engine.connect() as connection:
        assert connection.execute(select(Company.id)).all() == []
        assert connection.execute(select(IngestionEvent.id)).all() == []


def test_processing_event_with_document_cannot_be_committed(
    committed_engine: Engine,
) -> None:
    with pytest.raises(IntegrityError) as exc_info:
        with committed_engine.begin() as connection:
            company_id = insert_company(connection)
            document_id = insert_document(connection, company_id)
            insert_event(
                connection,
                company_id,
                document_id,
                "EVT-PROC-DOC",
                status="processing",
            )

    assert exc_info.value.orig.sqlstate == "23514"
    with committed_engine.connect() as connection:
        assert connection.execute(select(IngestionEvent.id)).all() == []
        assert connection.execute(select(Document.id)).all() == []


def test_processing_reservation_commits_once_finalized_before_commit(
    committed_engine: Engine,
) -> None:
    event_id: object = None
    with committed_engine.begin() as connection:
        company_id = insert_company(connection)
        document_id = insert_document(connection, company_id)
        event_id = insert_event(
            connection, company_id, None, "EVT-RESERVE-THEN-FINALIZE", status="processing"
        )
        connection.execute(
            update(IngestionEvent)
            .where(IngestionEvent.id == event_id)
            .values(status="applied", document_id=document_id)
        )

    with committed_engine.connect() as connection:
        row = connection.execute(
            select(IngestionEvent.status, IngestionEvent.document_id).where(
                IngestionEvent.id == event_id
            )
        ).one()
        assert row.status == "applied"
        assert row.document_id == document_id


def test_finalized_event_reverted_to_processing_cannot_be_committed(
    committed_engine: Engine,
) -> None:
    with pytest.raises(IntegrityError) as exc_info:
        with committed_engine.begin() as connection:
            company_id = insert_company(connection)
            document_id = insert_document(connection, company_id)
            event_id = insert_event(
                connection, company_id, document_id, "EVT-REVERT", status="applied"
            )
            connection.execute(
                update(IngestionEvent)
                .where(IngestionEvent.id == event_id)
                .values(status="processing")
            )

    assert exc_info.value.orig.sqlstate == "23514"
    with committed_engine.connect() as connection:
        assert connection.execute(select(IngestionEvent.id)).all() == []
        assert connection.execute(select(Document.id)).all() == []


def test_finalized_event_without_document_fails_immediately(
    committed_engine: Engine,
) -> None:
    with pytest.raises(IntegrityError) as exc_info:
        with committed_engine.begin() as connection:
            company_id = insert_company(connection)
            insert_event(
                connection, company_id, None, "EVT-FINAL-NULL", status="applied"
            )

    assert exc_info.value.orig.sqlstate == "23514"
    with committed_engine.connect() as connection:
        assert connection.execute(select(IngestionEvent.id)).all() == []
