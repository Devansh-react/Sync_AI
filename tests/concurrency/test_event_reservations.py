"""Concurrent event-reservation tests using real PostgreSQL connections."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from threading import Barrier
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.engine import Engine

from app.db.models import IngestionEvent
from tests.concurrency.helpers import (
    backend_pid,
    reserve_event_worker,
    wait_until_lock_wait,
)
from tests.fixtures.data import insert_company, insert_document, insert_event

PAYLOAD_A: dict[str, Any] = {
    "document_id": "DOC-101",
    "revision": 1,
    "operation": "upsert",
    "supplier": "Acme Supply",
    "visibility": "finance",
    "excerpt": "Net 30 payment terms.",
}
PAYLOAD_B: dict[str, Any] = {
    **PAYLOAD_A,
    "revision": 2,
    "excerpt": "Changed payload that is only accepted if the first transaction rolls back.",
}


def _event_rows(engine: Engine) -> list[Any]:
    with engine.connect() as connection:
        return connection.execute(
            select(
                IngestionEvent.id,
                IngestionEvent.company_id,
                IngestionEvent.document_id,
                IngestionEvent.event_id,
                IngestionEvent.revision,
                IngestionEvent.payload,
                IngestionEvent.status,
            ).order_by(IngestionEvent.event_id)
        ).all()


def test_simultaneous_reservations_of_same_event_have_exactly_one_winner(
    committed_engine: Engine,
) -> None:
    with committed_engine.begin() as connection:
        company_id = insert_company(connection, "Alder", "alder")
        document_id = insert_document(connection, company_id, "DOC-101")

    barrier = Barrier(2)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(
                reserve_event_worker,
                committed_engine,
                company_id=company_id,
                document_id=document_id,
                event_id="EVT-RACE",
                revision=1,
                payload=PAYLOAD_A,
                barrier=barrier,
            )
            for _ in range(2)
        ]
        results = [future.result(timeout=15) for future in futures]

    assert len({result["pid"] for result in results}) == 2
    assert sum(1 for result in results if result["inserted"]) == 1
    assert len({result["id"] for result in results}) == 1
    assert all(result["status"] == "applied" for result in results)
    assert all(result["document_id"] == document_id for result in results)
    assert all(result["payload"] == PAYLOAD_A for result in results)

    rows = _event_rows(committed_engine)
    assert len(rows) == 1
    assert rows[0].id == results[0]["id"]
    assert rows[0].event_id == "EVT-RACE"
    assert rows[0].company_id == company_id
    assert rows[0].document_id == document_id
    assert rows[0].payload == PAYLOAD_A
    assert rows[0].status == "applied"


def test_competing_reservation_waits_and_identifies_committed_event(
    committed_engine: Engine,
) -> None:
    with committed_engine.begin() as connection:
        company_id = insert_company(connection, "Alder", "alder")
        document_id = insert_document(connection, company_id, "DOC-101")

    result_b: dict[str, Any] | None = None
    pool = ThreadPoolExecutor(max_workers=1)
    try:
        with committed_engine.connect() as connection_a:
            tx_a = connection_a.begin()
            try:
                pid_a = backend_pid(connection_a)
                event_a_id = insert_event(
                    connection_a,
                    company_id,
                    None,
                    "EVT-RACE-COMMIT",
                    revision=1,
                    payload=PAYLOAD_A,
                    status="processing",
                )
                ready: Queue[int] = Queue()
                future_b = pool.submit(
                    reserve_event_worker,
                    committed_engine,
                    company_id=company_id,
                    document_id=document_id,
                    event_id="EVT-RACE-COMMIT",
                    revision=1,
                    payload=PAYLOAD_A,
                    ready=ready,
                )
                pid_b = ready.get(timeout=5)
                assert pid_b != pid_a
                wait_until_lock_wait(committed_engine, pid_b)
                assert not future_b.done()  # B is waiting for A's outcome

                # A finalizes and commits; only now may B's reservation proceed.
                connection_a.execute(
                    update(IngestionEvent)
                    .where(IngestionEvent.id == event_a_id)
                    .values(status="applied", document_id=document_id)
                )
                tx_a.commit()
                result_b = future_b.result(timeout=10)
            finally:
                if tx_a.is_active:
                    tx_a.rollback()
    finally:
        pool.shutdown(wait=True, cancel_futures=True)

    assert result_b is not None
    assert result_b["inserted"] is False
    assert result_b["id"] == event_a_id
    assert result_b["payload"] == PAYLOAD_A
    assert result_b["status"] == "applied"

    rows = _event_rows(committed_engine)
    assert len(rows) == 1
    assert rows[0].id == event_a_id
    assert rows[0].payload == PAYLOAD_A
    assert rows[0].status == "applied"
    assert rows[0].document_id == document_id


def test_rollback_releases_reservation_so_competing_transaction_can_win(
    committed_engine: Engine,
) -> None:
    with committed_engine.begin() as connection:
        company_id = insert_company(connection, "Alder", "alder")
        document_id = insert_document(connection, company_id, "DOC-101")

    pool = ThreadPoolExecutor(max_workers=1)
    try:
        with committed_engine.connect() as connection_a:
            tx_a = connection_a.begin()
            try:
                pid_a = backend_pid(connection_a)
                event_a_id = insert_event(
                    connection_a,
                    company_id,
                    None,
                    "EVT-RACE-ROLLBACK",
                    revision=1,
                    payload=PAYLOAD_A,
                    status="processing",
                )
                ready: Queue[int] = Queue()
                future_b = pool.submit(
                    reserve_event_worker,
                    committed_engine,
                    company_id=company_id,
                    document_id=document_id,
                    event_id="EVT-RACE-ROLLBACK",
                    revision=2,
                    payload=PAYLOAD_B,
                    ready=ready,
                )
                pid_b = ready.get(timeout=5)
                assert pid_b != pid_a
                wait_until_lock_wait(committed_engine, pid_b)
                assert not future_b.done()

                # A aborts: its uncommitted reservation must disappear completely.
                tx_a.rollback()
                result_b = future_b.result(timeout=10)
            finally:
                if tx_a.is_active:
                    tx_a.rollback()
    finally:
        pool.shutdown(wait=True, cancel_futures=True)

    assert result_b["inserted"] is True
    assert result_b["id"] != event_a_id
    assert result_b["payload"] == PAYLOAD_B
    assert result_b["status"] == "applied"

    rows = _event_rows(committed_engine)
    assert len(rows) == 1
    assert rows[0].id == result_b["id"]
    assert rows[0].id != event_a_id
    assert rows[0].revision == 2
    assert rows[0].payload == PAYLOAD_B
    assert rows[0].status == "applied"
    assert rows[0].document_id == document_id
