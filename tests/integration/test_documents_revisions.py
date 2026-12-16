"""Document, latest-revision pointer, and revision-history constraint tests."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, func, insert, select, update
from sqlalchemy.engine import Connection

from app.db.models import Document, DocumentRevision
from tests.fixtures.data import (
    UPSERT_FIELDS,
    WITHDRAW_FIELDS,
    document_values,
    expect_db_error,
    insert_company,
    insert_document,
    insert_document_with_revisions,
    insert_revision,
    revision_values,
)


def test_document_can_start_without_revision_and_external_id_is_company_scoped(
    db_conn: Connection,
) -> None:
    alder_id = insert_company(db_conn, "Alder", "alder")
    birch_id = insert_company(db_conn, "Birch", "birch")

    before = datetime.now(timezone.utc) - timedelta(seconds=5)
    alder_doc = insert_document(db_conn, alder_id, "DOC-101")
    row = db_conn.execute(
        select(
            Document.latest_revision_id,
            Document.created_at,
            Document.updated_at,
        ).where(Document.id == alder_doc)
    ).one()
    after = datetime.now(timezone.utc) + timedelta(seconds=5)
    assert row.latest_revision_id is None
    assert row.created_at.tzinfo is not None and row.updated_at.tzinfo is not None
    assert before <= row.created_at <= after

    # Same external ID is allowed in another company and another external ID in Alder.
    birch_doc = insert_document(db_conn, birch_id, "DOC-101")
    alder_doc_two = insert_document(db_conn, alder_id, "DOC-102")
    assert len({alder_doc, birch_doc, alder_doc_two}) == 3

    duplicate = document_values(alder_id, external_document_id="DOC-101")
    expect_db_error(
        db_conn,
        "23505",
        lambda: db_conn.execute(insert(Document).values(**duplicate)),
    )


def test_document_primary_key_is_globally_unique(db_conn: Connection) -> None:
    alder_id = insert_company(db_conn, "Alder", "alder")
    birch_id = insert_company(db_conn, "Birch", "birch")
    shared_document_id = uuid4()

    db_conn.execute(
        insert(Document).values(
            id=shared_document_id,
            company_id=alder_id,
            external_document_id="DOC-101",
        )
    )
    duplicate_id_other_company = document_values(
        birch_id,
        external_document_id="DOC-101",
        id=shared_document_id,
    )
    expect_db_error(
        db_conn,
        "23505",
        lambda: db_conn.execute(insert(Document).values(**duplicate_id_other_company)),
    )


def test_document_requires_existing_company(db_conn: Connection) -> None:
    orphan = document_values(uuid4(), external_document_id="DOC-ORPHAN")
    expect_db_error(
        db_conn,
        "23503",
        lambda: db_conn.execute(insert(Document).values(**orphan)),
    )


def test_latest_revision_pointer_must_belong_to_the_same_document(
    db_conn: Connection,
) -> None:
    company_id = insert_company(db_conn)
    document_a = insert_document(db_conn, company_id, "DOC-A")
    document_b = insert_document(db_conn, company_id, "DOC-B")
    revision_a = insert_revision(db_conn, document_a, revision=1, **UPSERT_FIELDS)

    # Correct document and revision: accepted.
    db_conn.execute(
        update(Document)
        .where(Document.id == document_a)
        .values(latest_revision_id=revision_a)
    )
    pointer_a = db_conn.execute(
        select(Document.latest_revision_id).where(Document.id == document_a)
    ).scalar_one()
    assert pointer_a == revision_a

    # Revision belongs to document A, so document B cannot point at it.
    expect_db_error(
        db_conn,
        "23503",
        lambda: db_conn.execute(
            update(Document)
            .where(Document.id == document_b)
            .values(latest_revision_id=revision_a)
        ),
    )
    pointer_b = db_conn.execute(
        select(Document.latest_revision_id).where(Document.id == document_b)
    ).scalar_one()
    assert pointer_b is None

    # Completely unknown revision ID is also rejected.
    expect_db_error(
        db_conn,
        "23503",
        lambda: db_conn.execute(
            update(Document)
            .where(Document.id == document_a)
            .values(latest_revision_id=uuid4())
        ),
    )


def test_withdrawal_is_latest_revision_and_old_history_is_never_removed(
    db_conn: Connection,
) -> None:
    company_id = insert_company(db_conn)
    document_id, revision_ids = insert_document_with_revisions(
        db_conn,
        company_id,
        "DOC-101",
        revisions=[
            {"revision": 1, **UPSERT_FIELDS},
            {"revision": 2, **UPSERT_FIELDS, "excerpt": "Net 45 payment terms."},
            {"revision": 3, **WITHDRAW_FIELDS},
            {"revision": 4, **UPSERT_FIELDS, "excerpt": "Restored with Net 30."},
        ],
    )

    rows = db_conn.execute(
        select(
            DocumentRevision.id,
            DocumentRevision.revision,
            DocumentRevision.operation,
            DocumentRevision.supplier,
            DocumentRevision.visibility,
            DocumentRevision.excerpt,
        )
        .where(DocumentRevision.document_id == document_id)
        .order_by(DocumentRevision.revision)
    ).all()
    assert [row.revision for row in rows] == [1, 2, 3, 4]
    assert [row.operation for row in rows] == ["upsert", "upsert", "withdraw", "upsert"]
    assert rows[2].id == revision_ids[2]
    assert (rows[2].supplier, rows[2].visibility, rows[2].excerpt) == (None, None, None)

    latest = db_conn.execute(
        select(Document.latest_revision_id).where(Document.id == document_id)
    ).scalar_one()
    assert latest == revision_ids[3]

    # A withdrawal is a valid latest revision in its own right.
    withdrawal_id = revision_ids[2]
    db_conn.execute(
        update(Document)
        .where(Document.id == document_id)
        .values(latest_revision_id=withdrawal_id)
    )
    assert (
        db_conn.execute(
            select(Document.latest_revision_id).where(Document.id == document_id)
        ).scalar_one()
        == withdrawal_id
    )

    # The referenced withdrawal cannot be deleted: the pointer cannot silently fall back.
    expect_db_error(
        db_conn,
        "23503",
        lambda: db_conn.execute(
            delete(DocumentRevision).where(DocumentRevision.id == withdrawal_id)
        ),
    )
    remaining = db_conn.execute(
        select(func.count())
        .select_from(DocumentRevision)
        .where(DocumentRevision.document_id == document_id)
    ).scalar_one()
    assert remaining == 4


def test_revision_requires_existing_document(db_conn: Connection) -> None:
    orphan = revision_values(uuid4(), revision=1, **UPSERT_FIELDS)
    expect_db_error(
        db_conn,
        "23503",
        lambda: db_conn.execute(insert(DocumentRevision).values(**orphan)),
    )


@pytest.mark.parametrize("revision_number", [0, -1, -999])
def test_revision_must_be_greater_than_zero_in_database(
    db_conn: Connection,
    revision_number: int,
) -> None:
    company_id = insert_company(db_conn)
    document_id = insert_document(db_conn, company_id)
    invalid = revision_values(document_id, revision=revision_number, **WITHDRAW_FIELDS)
    expect_db_error(
        db_conn,
        "23514",
        lambda: db_conn.execute(insert(DocumentRevision).values(**invalid)),
    )


@pytest.mark.parametrize("operation", ["delete", "archive", "UPSERT", ""])
def test_operation_must_be_upsert_or_withdraw_in_database(
    db_conn: Connection,
    operation: str,
) -> None:
    company_id = insert_company(db_conn)
    document_id = insert_document(db_conn, company_id)
    invalid = revision_values(
        document_id,
        revision=1,
        **{**UPSERT_FIELDS, "operation": operation},
    )
    expect_db_error(
        db_conn,
        "23514",
        lambda: db_conn.execute(insert(DocumentRevision).values(**invalid)),
    )


@pytest.mark.parametrize("visibility", ["public", "FINANCE", "", " "])
def test_upsert_visibility_must_be_finance_or_operations(
    db_conn: Connection,
    visibility: str,
) -> None:
    company_id = insert_company(db_conn)
    document_id = insert_document(db_conn, company_id)
    invalid = revision_values(
        document_id,
        revision=1,
        **{**UPSERT_FIELDS, "visibility": visibility},
    )
    expect_db_error(
        db_conn,
        "23514",
        lambda: db_conn.execute(insert(DocumentRevision).values(**invalid)),
    )


@pytest.mark.parametrize(
    "override",
    [
        {"supplier": None},
        {"visibility": None},
        {"excerpt": None},
    ],
)
def test_upsert_requires_supplier_visibility_and_excerpt(
    db_conn: Connection,
    override: dict[str, str | None],
) -> None:
    company_id = insert_company(db_conn)
    document_id = insert_document(db_conn, company_id)
    invalid = revision_values(
        document_id,
        revision=1,
        **{**UPSERT_FIELDS, **override},
    )
    expect_db_error(
        db_conn,
        "23514",
        lambda: db_conn.execute(insert(DocumentRevision).values(**invalid)),
    )


@pytest.mark.parametrize(
    "override",
    [
        {"supplier": "Acme Supply"},
        {"visibility": "finance"},
        {"visibility": "public"},
        {"excerpt": "Net 30"},
        {"supplier": "Acme Supply", "visibility": "finance", "excerpt": "Net 30"},
        {"supplier": ""},
        {"visibility": ""},
        {"excerpt": ""},
    ],
)
def test_withdraw_requires_supplier_visibility_and_excerpt_to_be_null(
    db_conn: Connection,
    override: dict[str, str],
) -> None:
    company_id = insert_company(db_conn)
    document_id = insert_document(db_conn, company_id)
    invalid = revision_values(
        document_id,
        revision=2,
        **{**WITHDRAW_FIELDS, **override},
    )
    expect_db_error(
        db_conn,
        "23514",
        lambda: db_conn.execute(insert(DocumentRevision).values(**invalid)),
    )


def test_revision_number_is_unique_per_document_but_reusable_across_documents(
    db_conn: Connection,
) -> None:
    company_id = insert_company(db_conn)
    document_a = insert_document(db_conn, company_id, "DOC-A")
    document_b = insert_document(db_conn, company_id, "DOC-B")

    insert_revision(db_conn, document_a, revision=1, **UPSERT_FIELDS)
    insert_revision(db_conn, document_b, revision=1, **UPSERT_FIELDS)

    duplicate = revision_values(document_a, revision=1, **UPSERT_FIELDS)
    expect_db_error(
        db_conn,
        "23505",
        lambda: db_conn.execute(insert(DocumentRevision).values(**duplicate)),
    )


def test_revision_primary_key_is_globally_unique(db_conn: Connection) -> None:
    company_id = insert_company(db_conn)
    document_a = insert_document(db_conn, company_id, "DOC-A")
    document_b = insert_document(db_conn, company_id, "DOC-B")
    shared_revision_id = insert_revision(db_conn, document_a, revision=1, **UPSERT_FIELDS)

    duplicate = revision_values(document_b, revision=1, id=shared_revision_id, **UPSERT_FIELDS)
    expect_db_error(
        db_conn,
        "23505",
        lambda: db_conn.execute(insert(DocumentRevision).values(**duplicate)),
    )


def test_normalized_supplier_lookup_is_trimmed_and_case_insensitive_exact_match(
    db_conn: Connection,
) -> None:
    company_id = insert_company(db_conn)
    other_company_id = insert_company(db_conn, "Birch", "birch")
    insert_document_with_revisions(
        db_conn,
        company_id,
        "DOC-PADDED",
        [{"revision": 1, **UPSERT_FIELDS, "supplier": "  Acme Supply  "}],
    )
    insert_document_with_revisions(
        db_conn,
        company_id,
        "DOC-UPPER",
        [{"revision": 1, **UPSERT_FIELDS, "supplier": "ACME SUPPLY"}],
    )
    insert_document_with_revisions(
        db_conn,
        company_id,
        "DOC-PARTIAL",
        [{"revision": 1, **UPSERT_FIELDS, "supplier": "Acme Supply Co"}],
    )
    insert_document_with_revisions(
        db_conn,
        company_id,
        "DOC-WITHDRAWN",
        [
            {"revision": 1, **UPSERT_FIELDS, "supplier": "Acme Supply"},
            {"revision": 2, **WITHDRAW_FIELDS},
        ],
    )
    insert_document_with_revisions(
        db_conn,
        other_company_id,
        "DOC-OTHER-COMPANY",
        [{"revision": 1, **UPSERT_FIELDS, "supplier": "Acme Supply"}],
    )

    lookup = func.lower(func.btrim("  acme supply "))
    matched = db_conn.execute(
        select(Document.external_document_id)
        .join(DocumentRevision, DocumentRevision.id == Document.latest_revision_id)
        .where(
            Document.company_id == company_id,
            func.lower(func.btrim(DocumentRevision.supplier)) == lookup,
        )
        .order_by(Document.external_document_id)
    ).scalars().all()

    # Current revisions: padded/case variants match; partial names, withdrawn
    # documents (latest revision is a withdrawal), and other companies do not.
    assert matched == ["DOC-PADDED", "DOC-UPPER"]
