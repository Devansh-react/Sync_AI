"""Concurrent document-creation tests using real PostgreSQL connections."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from sqlalchemy import func, select
from sqlalchemy.engine import Engine

from app.db.models import Document
from tests.concurrency.helpers import (
    create_document_worker,
    plain_insert_document_worker,
)
from tests.fixtures.data import insert_company


def _document_count(engine: Engine) -> int:
    with engine.connect() as connection:
        return connection.execute(
            select(func.count()).select_from(Document)
        ).scalar_one()


def test_two_connections_racing_to_create_same_document_converge_on_one_row(
    committed_engine: Engine,
) -> None:
    with committed_engine.begin() as connection:
        company_id = insert_company(connection, "Alder", "alder")

    barrier = Barrier(2)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(
                create_document_worker,
                committed_engine,
                company_id=company_id,
                external_document_id="DOC-RACE",
                barrier=barrier,
            )
            for _ in range(2)
        ]
        results = [future.result(timeout=15) for future in futures]

    # Both transactions ran on distinct real PostgreSQL backends.
    assert len({result["pid"] for result in results}) == 2
    # Exactly one transaction inserted; the other observed the unique conflict,
    # skipped its insert, and resolved the existing row.
    assert sorted(result["conflict_skipped"] for result in results) == [False, True]
    assert len({result["id"] for result in results}) == 1

    with committed_engine.connect() as connection:
        rows = connection.execute(
            select(Document.id, Document.external_document_id).where(
                Document.company_id == company_id,
                Document.external_document_id == "DOC-RACE",
            )
        ).all()
    assert len(rows) == 1
    assert rows[0].id == results[0]["id"] == results[1]["id"]
    assert _document_count(committed_engine) == 1


def test_simultaneous_plain_inserts_have_one_winner_and_one_unique_violation(
    committed_engine: Engine,
) -> None:
    with committed_engine.begin() as connection:
        company_id = insert_company(connection, "Alder", "alder")

    barrier = Barrier(2)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(
                plain_insert_document_worker,
                committed_engine,
                company_id=company_id,
                external_document_id="DOC-UNIQUE-RACE",
                barrier=barrier,
            )
            for _ in range(2)
        ]
        results = [future.result(timeout=15) for future in futures]

    assert len({result["pid"] for result in results}) == 2
    winners = [result for result in results if result["inserted"]]
    losers = [result for result in results if not result["inserted"]]
    assert len(winners) == 1
    assert len(losers) == 1
    assert losers[0]["sqlstate"] == "23505"  # unique_violation enforced by PostgreSQL
    assert losers[0]["id"] is None
    assert _document_count(committed_engine) == 1

    with committed_engine.connect() as connection:
        stored_id = connection.execute(
            select(Document.id).where(
                Document.company_id == company_id,
                Document.external_document_id == "DOC-UNIQUE-RACE",
            )
        ).scalar_one()
    assert stored_id == winners[0]["id"]
