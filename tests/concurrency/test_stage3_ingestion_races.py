"""Stage 3 concurrency tests exercising the real ingestion service.

Every worker runs in its own thread with its own real PostgreSQL connection,
using the same ``ingest_event`` transaction code as the HTTP endpoint.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from threading import Barrier
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.db.models import Document
from app.services.event_ingestion_service import (
    EventConflictError,
    ingest_event,
)
from tests.concurrency.helpers import backend_pid, wait_until_lock_wait
from tests.fixtures.data import insert_company
from tests.fixtures.stage3 import (
    count_documents,
    count_events,
    count_revisions,
    document_snapshot,
    event_snapshot,
    event_snapshots,
    make_event_input,
    run_ingest,
    upsert_payload,
)


def ingest_worker(
    engine: Engine,
    company_id: UUID,
    payload: dict[str, Any],
    *,
    ready: Queue[int] | None = None,
    barrier: Barrier | None = None,
) -> dict[str, Any]:
    """Run one full ingestion transaction and return a safe result summary.

    The worker checks out a single Connection, reads its backend PID, ends the
    PID query's transaction, and passes that still-checked-out Connection to a
    Session. The subsequent ingestion transaction therefore runs on the same
    observed PostgreSQL backend.
    """

    with engine.connect() as connection:
        pid = backend_pid(connection)
        connection.rollback()
        if ready is not None:
            ready.put(pid)
        if barrier is not None:
            barrier.wait(timeout=10)

        with Session(bind=connection) as session:
            try:
                result = ingest_event(
                    session, company_id, make_event_input(payload)
                )
                return {
                    "pid": pid,
                    "outcome": "ok",
                    "status": result.status,
                    "document_id": result.document_id,
                    "revision": result.revision,
                }
            except EventConflictError as exc:
                return {
                    "pid": pid,
                    "outcome": "conflict",
                    "message": str(exc),
                }


def _run_race(
    engine: Engine,
    company_id: UUID,
    payloads: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    barrier = Barrier(len(payloads))
    with ThreadPoolExecutor(max_workers=len(payloads)) as pool:
        futures = [
            pool.submit(
                ingest_worker,
                engine,
                company_id,
                payload,
                barrier=barrier,
            )
            for payload in payloads
        ]
        return [future.result(timeout=20) for future in futures]


def _document_lock(
    connection: Any,
    company_id: UUID,
    external_document_id: str,
) -> UUID:
    return connection.execute(
        select(Document.id)
        .where(
            Document.company_id == company_id,
            Document.external_document_id == external_document_id,
        )
        .with_for_update()
    ).scalar_one()


def test_concurrent_initial_document_creation_converges_on_one_document(
    committed_engine: Engine,
    session_factory: Any,
) -> None:
    with committed_engine.begin() as connection:
        company_id = insert_company(connection, "Alder", "alder")

    payloads = [
        upsert_payload(
            event_id="evt-doc-rev1",
            document_id="DOC-DOC-RACE",
            revision=1,
            excerpt="First revision.",
        ),
        upsert_payload(
            event_id="evt-doc-rev2",
            document_id="DOC-DOC-RACE",
            revision=2,
            excerpt="Second revision.",
        ),
    ]
    results = _run_race(committed_engine, company_id, payloads)

    assert len({result["pid"] for result in results}) == 2
    assert all(result["outcome"] == "ok" for result in results)
    by_revision = {result["revision"]: result["status"] for result in results}
    assert by_revision[2] == "applied"
    assert by_revision[1] in {"applied", "stale"}
    assert all(
        result["document_id"] == "DOC-DOC-RACE" for result in results
    )

    assert count_documents(session_factory) == 1
    snapshot = document_snapshot(
        session_factory, company_id, "DOC-DOC-RACE"
    )
    assert snapshot is not None
    assert snapshot.latest_revision == 2
    assert [item.revision for item in snapshot.revisions] == [1, 2]
    assert snapshot.latest_revision_id == snapshot.revisions[-1].id

    events = event_snapshots(session_factory, company_id)
    assert len(events) == 2
    assert {event.event_id: event.status for event in events} == {
        "evt-doc-rev1": by_revision[1],
        "evt-doc-rev2": "applied",
    }
    assert {event.document_id for event in events} == {snapshot.document_id}


def test_concurrent_higher_revisions_never_move_pointer_backwards(
    committed_engine: Engine,
    session_factory: Any,
) -> None:
    with committed_engine.begin() as connection:
        company_id = insert_company(connection, "Alder", "alder")

    run_ingest(
        session_factory,
        company_id,
        upsert_payload(
            event_id="evt-seed",
            document_id="DOC-REV-RACE",
            revision=1,
            excerpt="Seed revision.",
        ),
    )
    payloads = [
        upsert_payload(
            event_id="evt-rev2",
            document_id="DOC-REV-RACE",
            revision=2,
            excerpt="Second revision.",
        ),
        upsert_payload(
            event_id="evt-rev3",
            document_id="DOC-REV-RACE",
            revision=3,
            excerpt="Third revision.",
        ),
    ]
    results = _run_race(committed_engine, company_id, payloads)

    assert len({result["pid"] for result in results}) == 2
    assert all(result["outcome"] == "ok" for result in results)
    by_revision = {result["revision"]: result["status"] for result in results}
    assert by_revision[3] == "applied"
    assert by_revision[2] in {"applied", "stale"}

    snapshot = document_snapshot(session_factory, company_id, "DOC-REV-RACE")
    assert snapshot is not None
    assert snapshot.latest_revision == 3
    assert [item.revision for item in snapshot.revisions] == [1, 2, 3]
    assert snapshot.latest_revision_id == snapshot.revisions[-1].id
    events = event_snapshots(session_factory, company_id)
    assert {event.event_id: event.status for event in events} == {
        "evt-seed": "applied",
        "evt-rev2": by_revision[2],
        "evt-rev3": "applied",
    }
    assert all(event.status != "processing" for event in events)


def test_concurrent_identical_event_and_payload_yields_one_applied_one_retry(
    committed_engine: Engine,
    session_factory: Any,
) -> None:
    with committed_engine.begin() as connection:
        company_id = insert_company(connection, "Alder", "alder")

    payload = upsert_payload(
        event_id="evt-idempotent",
        document_id="DOC-EVENT-RACE",
        revision=1,
        excerpt="Payment terms: net 45.",
    )
    results = _run_race(committed_engine, company_id, [payload, payload])

    assert len({result["pid"] for result in results}) == 2
    assert all(result["outcome"] == "ok" for result in results)
    assert sorted(result["status"] for result in results) == [
        "applied",
        "retry",
    ]
    assert all(
        result["document_id"] == "DOC-EVENT-RACE" for result in results
    )
    assert count_documents(session_factory) == 1
    assert count_revisions(session_factory) == 1
    assert count_events(session_factory) == 1

    stored = event_snapshot(session_factory, company_id, "evt-idempotent")
    assert stored is not None
    assert stored.status == "applied"
    assert stored.payload == payload
    snapshot = document_snapshot(session_factory, company_id, "DOC-EVENT-RACE")
    assert snapshot is not None
    assert snapshot.latest_revision == 1
    assert len(snapshot.revisions) == 1


def test_concurrent_same_event_different_payload_yields_one_winner_one_409(
    committed_engine: Engine,
    session_factory: Any,
) -> None:
    with committed_engine.begin() as connection:
        company_id = insert_company(connection, "Alder", "alder")

    first = upsert_payload(
        event_id="evt-same-id",
        document_id="DOC-EVENT-CONFLICT",
        revision=1,
        excerpt="Payload one.",
    )
    second = {
        **first,
        "excerpt": "Payload two.",
    }
    results = _run_race(committed_engine, company_id, [first, second])

    assert len({result["pid"] for result in results}) == 2
    outcomes = sorted(result["outcome"] for result in results)
    assert outcomes == ["conflict", "ok"]
    winner = next(result for result in results if result["outcome"] == "ok")
    loser = next(result for result in results if result["outcome"] == "conflict")
    assert loser["message"] == "Event ID conflicts with a previously accepted event."
    assert winner["status"] == "applied"

    expected_payload = (
        first if results[0]["outcome"] == "ok" else second
    )
    stored = event_snapshot(session_factory, company_id, "evt-same-id")
    assert stored is not None
    assert stored.status == "applied"
    assert stored.payload == expected_payload
    assert count_events(session_factory) == 1
    assert count_revisions(session_factory) == 1
    assert count_documents(session_factory) == 1
    snapshot = document_snapshot(
        session_factory, company_id, "DOC-EVENT-CONFLICT"
    )
    assert snapshot is not None
    assert snapshot.latest_revision == 1
    assert snapshot.revisions[0].excerpt == expected_payload["excerpt"]


def test_concurrent_same_revision_different_content_has_one_winner_and_rolls_back_loser(
    committed_engine: Engine,
    session_factory: Any,
) -> None:
    with committed_engine.begin() as connection:
        company_id = insert_company(connection, "Alder", "alder")

    run_ingest(
        session_factory,
        company_id,
        upsert_payload(
            event_id="evt-seed",
            document_id="DOC-REV-CONFLICT",
            revision=1,
            excerpt="Seed revision.",
        ),
    )
    alpha = upsert_payload(
        event_id="evt-rev2-alpha",
        document_id="DOC-REV-CONFLICT",
        revision=2,
        excerpt="Alpha terms.",
    )
    beta = {
        **alpha,
        "event_id": "evt-rev2-beta",
        "excerpt": "Beta terms.",
    }
    results = _run_race(committed_engine, company_id, [alpha, beta])

    assert len({result["pid"] for result in results}) == 2
    assert sorted(result["outcome"] for result in results) == [
        "conflict",
        "ok",
    ]
    winner = next(result for result in results if result["outcome"] == "ok")
    loser = next(result for result in results if result["outcome"] == "conflict")
    assert winner["status"] == "applied"
    assert loser["message"] == "Revision 2 conflicts with an existing revision."

    expected = alpha if results[0]["outcome"] == "ok" else beta
    discarded = beta if expected is alpha else alpha
    snapshot = document_snapshot(
        session_factory, company_id, "DOC-REV-CONFLICT"
    )
    assert snapshot is not None
    assert snapshot.latest_revision == 2
    assert [item.revision for item in snapshot.revisions] == [1, 2]
    assert snapshot.revisions[1].excerpt == expected["excerpt"]
    events = event_snapshots(session_factory, company_id)
    assert {event.event_id: event.status for event in events} == {
        "evt-seed": "applied",
        expected["event_id"]: "applied",
    }
    assert event_snapshot(
        session_factory, company_id, discarded["event_id"]
    ) is None
    assert count_revisions(session_factory) == 2
    assert count_events(session_factory) == 2


def test_concurrent_same_revision_identical_content_yields_applied_and_duplicate(
    committed_engine: Engine,
    session_factory: Any,
) -> None:
    with committed_engine.begin() as connection:
        company_id = insert_company(connection, "Alder", "alder")

    run_ingest(
        session_factory,
        company_id,
        upsert_payload(
            event_id="evt-seed",
            document_id="DOC-REV-DUP",
            revision=1,
            excerpt="Seed revision.",
        ),
    )
    first = upsert_payload(
        event_id="evt-dup-a",
        document_id="DOC-REV-DUP",
        revision=2,
        excerpt="Same second revision.",
    )
    second = {**first, "event_id": "evt-dup-b"}
    results = _run_race(committed_engine, company_id, [first, second])

    assert len({result["pid"] for result in results}) == 2
    assert all(result["outcome"] == "ok" for result in results)
    assert sorted(result["status"] for result in results) == [
        "applied",
        "duplicate_revision",
    ]

    snapshot = document_snapshot(session_factory, company_id, "DOC-REV-DUP")
    assert snapshot is not None
    assert snapshot.latest_revision == 2
    assert [item.revision for item in snapshot.revisions] == [1, 2]
    assert snapshot.revisions[1].excerpt == "Same second revision."
    events = event_snapshots(session_factory, company_id)
    by_id = {event.event_id: event.status for event in events}
    assert by_id["evt-seed"] == "applied"
    assert sorted([by_id["evt-dup-a"], by_id["evt-dup-b"]]) == [
        "applied",
        "duplicate_revision",
    ]
    assert count_events(session_factory) == 3
    assert count_revisions(session_factory) == 2


def test_ingestion_waits_for_document_row_lock_before_classifying_revision(
    committed_engine: Engine,
    session_factory: Any,
) -> None:
    with committed_engine.begin() as connection:
        company_id = insert_company(connection, "Alder", "alder")

    run_ingest(
        session_factory,
        company_id,
        upsert_payload(
            event_id="evt-seed",
            document_id="DOC-LOCKED",
            revision=1,
            excerpt="Seed revision.",
        ),
    )
    payload = upsert_payload(
        event_id="evt-waiting",
        document_id="DOC-LOCKED",
        revision=2,
        excerpt="Waits for the document lock.",
    )

    ready: Queue[int] = Queue()
    with ThreadPoolExecutor(max_workers=1) as pool:
        with committed_engine.connect() as holder:
            transaction = holder.begin()
            try:
                _document_lock(holder, company_id, "DOC-LOCKED")
                future = pool.submit(
                    ingest_worker,
                    committed_engine,
                    company_id,
                    payload,
                    ready=ready,
                )
                worker_pid = ready.get(timeout=10)
                wait_until_lock_wait(committed_engine, worker_pid)
                assert not future.done()

                # The worker's revision has not been inserted while it waits.
                while_locked = event_snapshot(
                    session_factory, company_id, "evt-waiting"
                )
                assert while_locked is None
            finally:
                transaction.rollback()

            result = future.result(timeout=15)

    assert result["outcome"] == "ok"
    assert result["status"] == "applied"
    snapshot = document_snapshot(session_factory, company_id, "DOC-LOCKED")
    assert snapshot is not None
    assert snapshot.latest_revision == 2
    assert [item.revision for item in snapshot.revisions] == [1, 2]
    assert event_snapshot(
        session_factory, company_id, "evt-waiting"
    ).status == "applied"


def test_locked_document_does_not_block_ingestion_for_a_different_document(
    committed_engine: Engine,
    session_factory: Any,
) -> None:
    with committed_engine.begin() as connection:
        company_id = insert_company(connection, "Alder", "alder")

    for external_id in ("DOC-LOCKED-A", "DOC-OTHER-B"):
        run_ingest(
            session_factory,
            company_id,
            upsert_payload(
                event_id=f"evt-seed-{external_id}",
                document_id=external_id,
                revision=1,
                excerpt="Seed revision.",
            ),
        )
    other_payload = upsert_payload(
        event_id="evt-other-doc",
        document_id="DOC-OTHER-B",
        revision=2,
        excerpt="Unrelated document proceeds.",
    )

    with ThreadPoolExecutor(max_workers=1) as pool:
        with committed_engine.connect() as holder:
            transaction = holder.begin()
            try:
                _document_lock(holder, company_id, "DOC-LOCKED-A")
                future = pool.submit(
                    ingest_worker,
                    committed_engine,
                    company_id,
                    other_payload,
                )
                # Different documents never share a lock; this completes while
                # DOC-LOCKED-A remains locked by the holder connection.
                result = future.result(timeout=10)
                assert result["outcome"] == "ok"
                assert result["status"] == "applied"
            finally:
                transaction.rollback()

    snapshot = document_snapshot(session_factory, company_id, "DOC-OTHER-B")
    assert snapshot is not None
    assert snapshot.latest_revision == 2
    assert event_snapshot(
        session_factory, company_id, "evt-other-doc"
    ).status == "applied"
