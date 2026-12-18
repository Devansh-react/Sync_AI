"""Stage 4 snapshot-consistency tests against real PostgreSQL connections."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import insert, text, update
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import Document, DocumentRevision
from app.services.event_ingestion_service import ingest_event
from tests.concurrency.helpers import backend_pid, wait_until_lock_wait
from tests.fixtures.stage3 import make_event_input, upsert_payload
from tests.fixtures.stage4 import (
    Stage4Context,
    ask,
    document_id_for,
    reader_key,
    seed_upsert,
    stage4_context,
)


def _citation(
    document_id: str,
    revision: int,
    evidence: str,
    supplier: str = "Kite Bearings",
) -> dict[str, Any]:
    return {
        "document_id": document_id,
        "revision": revision,
        "supplier": supplier,
        "evidence": evidence,
    }


def _insert_revision_and_point_document(
    connection: Any,
    internal_document_id: UUID,
    *,
    revision: int,
    excerpt: str,
) -> None:
    revision_id = uuid4()
    connection.execute(
        insert(DocumentRevision).values(
            id=revision_id,
            document_id=internal_document_id,
            revision=revision,
            operation="upsert",
            supplier="Kite Bearings",
            visibility="finance",
            excerpt=excerpt,
        )
    )
    connection.execute(
        update(Document)
        .where(Document.id == internal_document_id)
        .values(latest_revision_id=revision_id)
    )


def test_answer_ignores_uncommitted_newer_revision_until_commit(
    stage4_context: Stage4Context,
    committed_engine: Engine,
    session_factory: sessionmaker[Session],
) -> None:
    context = stage4_context
    company_id = context.company.company_id
    key = reader_key(context, "finance")
    seed_upsert(
        session_factory,
        company_id,
        event_id="evt-snap-1",
        document_id="doc-snap",
        revision=1,
        excerpt="Payment terms: net 30 days.",
    )
    initial = ask(context.client, key)
    assert initial.status_code == 200
    assert initial.json() == {
        "status": "answered",
        "net_days": 30,
        "citations": [
            _citation("doc-snap", 1, "Payment terms: net 30 days.")
        ],
    }

    internal_id = document_id_for(session_factory, company_id, "doc-snap")
    with committed_engine.connect() as connection:
        transaction = connection.begin()
        try:
            _insert_revision_and_point_document(
                connection,
                internal_id,
                revision=2,
                excerpt="Payment terms: net 60 days.",
            )
            during = ask(context.client, key)
            assert during.status_code == 200
            assert during.json() == {
                "status": "answered",
                "net_days": 30,
                "citations": [
                    _citation("doc-snap", 1, "Payment terms: net 30 days.")
                ],
            }
            transaction.commit()
        finally:
            if transaction.is_active:
                transaction.rollback()

    after_commit = ask(context.client, key)
    assert after_commit.status_code == 200
    assert after_commit.json() == {
        "status": "answered",
        "net_days": 60,
        "citations": [
            _citation("doc-snap", 2, "Payment terms: net 60 days.")
        ],
    }

    with committed_engine.connect() as connection:
        transaction = connection.begin()
        try:
            _insert_revision_and_point_document(
                connection,
                internal_id,
                revision=3,
                excerpt="Payment terms: net 90 days.",
            )
            during_rollback = ask(context.client, key)
            assert during_rollback.status_code == 200
            assert during_rollback.json()["net_days"] == 60
            transaction.rollback()
        finally:
            if transaction.is_active:
                transaction.rollback()

    after_rollback = ask(context.client, key)
    assert after_rollback.status_code == 200
    assert after_rollback.json() == {
        "status": "answered",
        "net_days": 60,
        "citations": [
            _citation("doc-snap", 2, "Payment terms: net 60 days.")
        ],
    }


def test_answer_never_observes_partial_multi_document_transaction(
    stage4_context: Stage4Context,
    committed_engine: Engine,
    session_factory: sessionmaker[Session],
) -> None:
    context = stage4_context
    company_id = context.company.company_id
    key = reader_key(context, "finance")
    for document_id, event_id in (
        ("doc-a", "evt-a-1"),
        ("doc-b", "evt-b-1"),
    ):
        seed_upsert(
            session_factory,
            company_id,
            event_id=event_id,
            document_id=document_id,
            revision=1,
            excerpt="Payment terms: net 30 days.",
        )

    initial = ask(context.client, key)
    assert initial.status_code == 200
    assert initial.json() == {
        "status": "answered",
        "net_days": 30,
        "citations": [
            _citation("doc-a", 1, "Payment terms: net 30 days."),
            _citation("doc-b", 1, "Payment terms: net 30 days."),
        ],
    }

    doc_a_id = document_id_for(session_factory, company_id, "doc-a")
    doc_b_id = document_id_for(session_factory, company_id, "doc-b")
    with committed_engine.connect() as connection:
        transaction = connection.begin()
        try:
            _insert_revision_and_point_document(
                connection,
                doc_a_id,
                revision=2,
                excerpt="Payment terms: net 45 days.",
            )
            _insert_revision_and_point_document(
                connection,
                doc_b_id,
                revision=2,
                excerpt="Payment terms: net 60 days.",
            )
            during = ask(context.client, key)
            assert during.status_code == 200
            assert during.json() == {
                "status": "answered",
                "net_days": 30,
                "citations": [
                    _citation("doc-a", 1, "Payment terms: net 30 days."),
                    _citation("doc-b", 1, "Payment terms: net 30 days."),
                ],
            }
            transaction.commit()
        finally:
            if transaction.is_active:
                transaction.rollback()

    after = ask(context.client, key)
    assert after.status_code == 200
    assert after.json() == {
        "status": "conflicting_evidence",
        "net_days": None,
        "citations": [
            _citation("doc-a", 2, "Payment terms: net 45 days."),
            _citation("doc-b", 2, "Payment terms: net 60 days."),
        ],
    }


def _stage3_ingest_worker(
    engine: Engine,
    company_id: UUID,
    payload: dict[str, Any],
    ready: Queue[int],
) -> dict[str, Any]:
    with engine.connect() as connection:
        pid = backend_pid(connection)
        connection.rollback()
        ready.put(pid)
        with Session(bind=connection) as session:
            result = ingest_event(
                session, company_id, make_event_input(payload)
            )
            return {
                "status": result.status,
                "document_id": result.document_id,
                "revision": result.revision,
            }


def _install_pause_trigger(engine: Engine) -> tuple[str, str, int]:
    suffix = uuid4().hex[:12]
    function = f"fn_synq_test_pause_{suffix}"
    trigger = f"trg_synq_test_pause_{suffix}"
    lock_key = int.from_bytes(uuid4().bytes[:4], "big") % 2_000_000_000 + 1
    with engine.begin() as connection:
        connection.execute(
            text(
                f"""
                CREATE FUNCTION {function}() RETURNS trigger
                LANGUAGE plpgsql
                AS $$
                BEGIN
                    PERFORM pg_advisory_xact_lock({lock_key});
                    RETURN NEW;
                END;
                $$;
                """
            )
        )
        connection.execute(
            text(
                f"""
                CREATE TRIGGER {trigger} BEFORE INSERT
                ON document_revisions
                FOR EACH ROW
                EXECUTE FUNCTION {function}();
                """
            )
        )
    return trigger, function, lock_key


def _drop_pause_trigger(
    engine: Engine,
    trigger: str,
    function: str,
) -> None:
    with engine.begin() as connection:
        connection.execute(
            text(f"DROP TRIGGER IF EXISTS {trigger} ON document_revisions")
        )
        connection.execute(text(f"DROP FUNCTION IF EXISTS {function}()"))


def test_answer_consistent_while_real_stage3_ingestion_is_paused(
    stage4_context: Stage4Context,
    committed_engine: Engine,
    session_factory: sessionmaker[Session],
) -> None:
    context = stage4_context
    company_id = context.company.company_id
    key = reader_key(context, "finance")
    seed_upsert(
        session_factory,
        company_id,
        event_id="evt-paused-1",
        document_id="doc-paused",
        revision=1,
        excerpt="Payment terms: net 30 days.",
    )
    initial = ask(context.client, key)
    assert initial.status_code == 200
    assert initial.json()["net_days"] == 30

    trigger, function, lock_key = _install_pause_trigger(committed_engine)
    ready: Queue[int] = Queue()
    payload = upsert_payload(
        event_id="evt-paused-2",
        document_id="doc-paused",
        revision=2,
        excerpt="Payment terms: net 60 days.",
    )
    pool = ThreadPoolExecutor(max_workers=1)
    future = None
    try:
        with committed_engine.connect() as locker:
            locker.execute(
                text("SELECT pg_advisory_lock(:key)"),
                {"key": lock_key},
            )
            try:
                future = pool.submit(
                    _stage3_ingest_worker,
                    committed_engine,
                    company_id,
                    payload,
                    ready,
                )
                worker_pid = ready.get(timeout=5)
                wait_until_lock_wait(committed_engine, worker_pid)

                during = ask(context.client, key)
                assert during.status_code == 200
                assert during.json() == {
                    "status": "answered",
                    "net_days": 30,
                    "citations": [
                        _citation(
                            "doc-paused",
                            1,
                            "Payment terms: net 30 days.",
                        )
                    ],
                }
            finally:
                unlocked = locker.execute(
                    text("SELECT pg_advisory_unlock(:key)"),
                    {"key": lock_key},
                ).scalar_one()
                locker.commit()
            assert unlocked is True

        assert future is not None
        result = future.result(timeout=20)
        assert result == {
            "status": "applied",
            "document_id": "doc-paused",
            "revision": 2,
        }

        after = ask(context.client, key)
        assert after.status_code == 200
        assert after.json() == {
            "status": "answered",
            "net_days": 60,
            "citations": [
                _citation(
                    "doc-paused",
                    2,
                    "Payment terms: net 60 days.",
                )
            ],
        }
    finally:
        if future is not None:
            try:
                future.result(timeout=20)
            except Exception:
                pass
        pool.shutdown(wait=True, cancel_futures=True)
        _drop_pause_trigger(committed_engine, trigger, function)
