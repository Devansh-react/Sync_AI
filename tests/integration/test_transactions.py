"""Explicit transaction rollback tests against real PostgreSQL."""

from __future__ import annotations

import pytest
from sqlalchemy import insert, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.db.models import ApiCredential, Company, Document, DocumentRevision, Identity, IngestionEvent
from tests.fixtures.data import (
    company_values,
    identity_values,
    insert_company,
    insert_credential,
    insert_document,
    insert_identity,
)


def _counts(engine: Engine) -> dict[str, int]:
    with engine.connect() as connection:
        return {
            "companies": connection.execute(select(Company.id)).all().__len__(),
            "identities": connection.execute(select(Identity.id)).all().__len__(),
            "api_credentials": connection.execute(select(ApiCredential.id)).all().__len__(),
            "documents": connection.execute(select(Document.id)).all().__len__(),
            "document_revisions": connection.execute(select(DocumentRevision.id)).all().__len__(),
            "ingestion_events": connection.execute(select(IngestionEvent.id)).all().__len__(),
        }


def test_commit_persists_related_rows(committed_engine: Engine) -> None:
    with committed_engine.begin() as connection:
        company_id = insert_company(connection, "Alder", "alder")
        identity_id = insert_identity(connection, company_id, "alder_feed", "feed")
        insert_credential(connection, identity_id)
        insert_document(connection, company_id, "DOC-COMMIT")

    assert _counts(committed_engine) == {
        "companies": 1,
        "identities": 1,
        "api_credentials": 1,
        "documents": 1,
        "document_revisions": 0,
        "ingestion_events": 0,
    }


def test_transaction_rollback_discards_writes_across_tables(committed_engine: Engine) -> None:
    with committed_engine.connect() as connection:
        transaction = connection.begin()
        company_id = insert_company(connection, "Alder", "alder")
        identity_id = insert_identity(connection, company_id, "alder_feed", "feed")
        insert_credential(connection, identity_id)
        insert_document(connection, company_id, "DOC-ROLLBACK")
        assert _counts(committed_engine)["companies"] == 0  # uncommitted rows are invisible elsewhere
        transaction.rollback()

    assert _counts(committed_engine) == {
        "companies": 0,
        "identities": 0,
        "api_credentials": 0,
        "documents": 0,
        "document_revisions": 0,
        "ingestion_events": 0,
    }


def test_failed_statement_aborts_transaction_and_rolls_back_earlier_work(
    committed_engine: Engine,
) -> None:
    with committed_engine.connect() as connection:
        transaction = connection.begin()
        insert_company(connection, "Alder", "alder")

        # Invalid reader (role NULL) violates the CHECK constraint.
        invalid_identity = identity_values(
            connection.execute(select(Company.id)).scalar_one(),
            identity_name="broken_reader",
            identity_type="reader",
            role=None,
        )
        with pytest.raises(IntegrityError) as exc_info:
            connection.execute(insert(Identity).values(**invalid_identity))
        assert exc_info.value.orig.sqlstate == "23514"

        # PostgreSQL aborts the whole transaction; earlier writes cannot commit.
        with pytest.raises(DBAPIError) as aborted_info:
            connection.execute(text("SELECT 1"))
        assert aborted_info.value.orig.sqlstate == "25P02"  # in_failed_sql_transaction

        transaction.rollback()
        assert connection.execute(text("SELECT 1")).scalar_one() == 1

    assert _counts(committed_engine)["companies"] == 0


def test_duplicate_company_slug_rolls_back_prior_inserts_in_same_transaction(
    committed_engine: Engine,
) -> None:
    with pytest.raises(IntegrityError) as exc_info:
        with committed_engine.begin() as connection:
            insert_company(connection, "Birch", "birch")
            first = insert_company(connection, "Alder", "alder")
            insert_identity(connection, first, "alder_feed", "feed")
            duplicate = company_values(name="Duplicate Alder", slug="alder")
            connection.execute(insert(Company).values(**duplicate))

    assert exc_info.value.orig.sqlstate == "23505"
    assert _counts(committed_engine)["companies"] == 0
    assert _counts(committed_engine)["identities"] == 0
