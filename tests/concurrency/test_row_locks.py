"""Row-level lock behaviour tests with real PostgreSQL sessions."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from queue import Queue

import pytest
from sqlalchemy import select, update
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError

from app.db.models import Document
from tests.concurrency.helpers import (
    backend_pid,
    lock_reader_worker,
    wait_until_lock_wait,
)
from tests.fixtures.data import insert_company, insert_document


@pytest.mark.parametrize(
    ("outcome", "expected_external_id"),
    [
        ("commit", "DOC-UPDATED"),
        ("rollback", "DOC-LOCK"),
    ],
)
def test_select_for_update_blocks_competitors_until_commit_or_rollback(
    committed_engine: Engine,
    outcome: str,
    expected_external_id: str,
) -> None:
    with committed_engine.begin() as connection:
        company_id = insert_company(connection, "Alder", "alder")
        document_id = insert_document(connection, company_id, "DOC-LOCK")

    pool = ThreadPoolExecutor(max_workers=1)
    try:
        with committed_engine.connect() as connection_a:
            tx_a = connection_a.begin()
            try:
                pid_a = backend_pid(connection_a)
                locked_id = connection_a.execute(
                    select(Document.id)
                    .where(Document.id == document_id)
                    .with_for_update()
                ).scalar_one()
                assert locked_id == document_id

                # A non-blocking FOR UPDATE NOWAIT immediately reports the held lock.
                with committed_engine.connect() as connection_nowait:
                    tx_nowait = connection_nowait.begin()
                    try:
                        with pytest.raises(DBAPIError) as exc_info:
                            connection_nowait.execute(
                                select(Document.id)
                                .where(Document.id == document_id)
                                .with_for_update(nowait=True)
                            ).one()
                        assert exc_info.value.orig.sqlstate == "55P03"  # lock_not_available
                    finally:
                        tx_nowait.rollback()

                # A separate backend using blocking FOR UPDATE must wait for A.
                ready: Queue[int] = Queue()
                future = pool.submit(
                    lock_reader_worker, committed_engine, ready, document_id
                )
                pid_waiter = ready.get(timeout=5)
                assert pid_waiter != pid_a
                wait_until_lock_wait(committed_engine, pid_waiter)
                assert not future.done()

                connection_a.execute(
                    update(Document)
                    .where(Document.id == document_id)
                    .values(external_document_id="DOC-UPDATED")
                )
                if outcome == "commit":
                    tx_a.commit()
                else:
                    tx_a.rollback()

                waiter_result = future.result(timeout=10)
            finally:
                if tx_a.is_active:
                    tx_a.rollback()
    finally:
        pool.shutdown(wait=True, cancel_futures=True)

    assert waiter_result["external_document_id"] == expected_external_id
    with committed_engine.connect() as observer:
        stored = observer.execute(
            select(Document.external_document_id).where(Document.id == document_id)
        ).scalar_one()
    assert stored == expected_external_id
    if outcome == "rollback":
        assert stored == "DOC-LOCK"
    else:
        assert stored == "DOC-UPDATED"
