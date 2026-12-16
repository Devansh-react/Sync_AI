"""Worker functions and lock observation helpers for concurrency tests."""

from __future__ import annotations

import time
from queue import Queue
from threading import Barrier
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Engine, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError

from app.db.models import Document, IngestionEvent


def backend_pid(connection: Any) -> int:
    return int(connection.execute(text("SELECT pg_backend_pid()")).scalar_one())


def wait_until_lock_wait(engine: Engine, pid: int, timeout: float = 5.0) -> None:
    """Poll pg_stat_activity until ``pid`` is waiting on a heavyweight lock."""

    deadline = time.monotonic() + timeout
    last_seen: tuple[Any, Any, Any] | None = None
    while time.monotonic() < deadline:
        with engine.connect() as observer:
            row = observer.execute(
                text(
                    "SELECT wait_event_type, wait_event, state "
                    "FROM pg_stat_activity WHERE pid = :pid"
                ),
                {"pid": pid},
            ).one_or_none()
        if row is None:
            last_seen = None
        elif row.wait_event_type == "Lock":
            return
        else:
            last_seen = (row.wait_event_type, row.wait_event, row.state)
        time.sleep(0.02)

    raise AssertionError(
        f"Backend {pid} was not observed waiting on a lock within {timeout}s "
        f"(last seen: {last_seen!r})."
    )


def reserve_event_worker(
    engine: Engine,
    *,
    company_id: UUID,
    document_id: UUID,
    event_id: str,
    revision: int,
    payload: dict[str, Any],
    ready: Queue[int] | None = None,
    barrier: Barrier | None = None,
) -> dict[str, Any]:
    """Simulate the Stage 3 reservation primitive in one transaction.

    - INSERT ... ON CONFLICT DO NOTHING reserves (company_id, event_id).
    - The winner finalizes the reservation as 'applied' with document_id, so
      the deferred finalization trigger accepts its commit.
    - A loser waits for the winner's transaction outcome. If the winner
      committed, the loser sees the existing event; if it rolled back, the
      loser becomes the new winner.
    """

    with engine.connect() as connection:
        with connection.begin():
            pid = backend_pid(connection)
            if ready is not None:
                ready.put(pid)
            if barrier is not None:
                barrier.wait(timeout=10)

            inserted_id = connection.execute(
                pg_insert(IngestionEvent)
                .values(
                    company_id=company_id,
                    document_id=None,
                    event_id=event_id,
                    revision=revision,
                    payload=payload,
                    status="processing",
                )
                .on_conflict_do_nothing(index_elements=["company_id", "event_id"])
                .returning(IngestionEvent.id)
            ).scalar_one_or_none()

            if inserted_id is None:
                existing = connection.execute(
                    select(
                        IngestionEvent.id,
                        IngestionEvent.payload,
                        IngestionEvent.status,
                        IngestionEvent.document_id,
                    ).where(
                        IngestionEvent.company_id == company_id,
                        IngestionEvent.event_id == event_id,
                    )
                ).one()
                result: dict[str, Any] = {
                    "pid": pid,
                    "inserted": False,
                    "id": existing.id,
                    "payload": existing.payload,
                    "status": existing.status,
                    "document_id": existing.document_id,
                }
            else:
                connection.execute(
                    update(IngestionEvent)
                    .where(IngestionEvent.id == inserted_id)
                    .values(status="applied", document_id=document_id)
                )
                result = {
                    "pid": pid,
                    "inserted": True,
                    "id": inserted_id,
                    "payload": payload,
                    "status": "applied",
                    "document_id": document_id,
                }

        return result


def create_document_worker(
    engine: Engine,
    *,
    company_id: UUID,
    external_document_id: str,
    barrier: Barrier,
) -> dict[str, Any]:
    """Conflict-safe document creation: insert-or-select the existing row."""

    with engine.connect() as connection:
        with connection.begin():
            pid = backend_pid(connection)
            barrier.wait(timeout=10)
            inserted_id = connection.execute(
                pg_insert(Document)
                .values(
                    company_id=company_id,
                    external_document_id=external_document_id,
                )
                .on_conflict_do_nothing(
                    index_elements=["company_id", "external_document_id"]
                )
                .returning(Document.id)
            ).scalar_one_or_none()

            if inserted_id is None:
                inserted_id = connection.execute(
                    select(Document.id).where(
                        Document.company_id == company_id,
                        Document.external_document_id == external_document_id,
                    )
                ).scalar_one()
                return {"pid": pid, "id": inserted_id, "conflict_skipped": True}

            return {"pid": pid, "id": inserted_id, "conflict_skipped": False}


def plain_insert_document_worker(
    engine: Engine,
    *,
    company_id: UUID,
    external_document_id: str,
    barrier: Barrier,
) -> dict[str, Any]:
    """Insert a document without ON CONFLICT; loser must get SQLSTATE 23505."""

    pid: int | None = None
    document_id = uuid4()
    try:
        with engine.connect() as connection:
            with connection.begin():
                pid = backend_pid(connection)
                barrier.wait(timeout=10)
                connection.execute(
                    pg_insert(Document).values(
                        id=document_id,
                        company_id=company_id,
                        external_document_id=external_document_id,
                    )
                )
        return {"pid": pid, "inserted": True, "id": document_id, "sqlstate": None}
    except IntegrityError as exc:
        return {
            "pid": pid,
            "inserted": False,
            "id": None,
            "sqlstate": exc.orig.sqlstate,
        }


def lock_reader_worker(
    engine: Engine,
    ready: Queue[int],
    document_id: UUID,
) -> dict[str, Any]:
    """Acquire SELECT ... FOR UPDATE on a document and return its external ID."""

    with engine.connect() as connection:
        with connection.begin():
            pid = backend_pid(connection)
            ready.put(pid)
            row = connection.execute(
                select(Document.external_document_id)
                .where(Document.id == document_id)
                .with_for_update()
            ).one()
            return {"pid": pid, "external_document_id": row.external_document_id}
