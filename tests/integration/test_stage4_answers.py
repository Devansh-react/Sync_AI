"""Stage 4 end-to-end deterministic answer tests against real PostgreSQL."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

import app.api.routes.answers as answers_route
from app.core.security import utc_now
from app.db.models import ApiCredential, Identity
from app.services.answer_service import (
    InvalidAnswerInputError,
)
from tests.fixtures.stage2 import identity_credential_map, provision_test_company
from tests.fixtures.stage4 import (
    Stage4Context,
    answer_payload,
    ask,
    document_id_for,
    feed_key,
    post_answer,
    reader_key,
    seed_upsert,
    seed_withdraw,
    set_stored_supplier,
    stage4_context,
)

GENERIC_AUTH_FAILURE = {"detail": "Authentication failed."}
FORBIDDEN = {"detail": "Insufficient permissions."}
GENERIC_500 = {"detail": "Answer processing failed."}


def assert_answer_shape(body: dict[str, Any]) -> None:
    assert set(body) == {"status", "net_days", "citations"}
    assert isinstance(body["citations"], list)
    for citation in body["citations"]:
        assert set(citation) == {
            "document_id",
            "revision",
            "supplier",
            "evidence",
        }


# ------------------------------------------------------------------ A. basics


def test_finance_reader_answers_payment_terms_question(
    stage4_context: Stage4Context,
    session_factory: sessionmaker[Session],
) -> None:
    context = stage4_context
    seed_upsert(
        session_factory,
        context.company.company_id,
        event_id="evt-1",
        document_id="DOC-101",
        revision=1,
        supplier="Kite Bearings",
        visibility="finance",
        excerpt="Payment terms: net 45 days.",
    )

    response = ask(context.client, reader_key(context, "finance"))

    assert response.status_code == 200
    body = response.json()
    assert body == {
        "status": "answered",
        "net_days": 45,
        "citations": [
            {
                "document_id": "DOC-101",
                "revision": 1,
                "supplier": "Kite Bearings",
                "evidence": "Payment terms: net 45 days.",
            }
        ],
    }
    assert_answer_shape(body)
    internal_id = document_id_for(
        session_factory, context.company.company_id, "DOC-101"
    )
    assert str(internal_id) not in response.text


def test_visibility_rules_for_operations_and_finance_readers(
    stage4_context: Stage4Context,
    session_factory: sessionmaker[Session],
) -> None:
    context = stage4_context
    seed_upsert(
        session_factory,
        context.company.company_id,
        event_id="evt-ops",
        document_id="DOC-OPS",
        supplier="Kite Bearings",
        visibility="operations",
        excerpt="Payment terms: net 30 days.",
    )
    seed_upsert(
        session_factory,
        context.company.company_id,
        event_id="evt-fin",
        document_id="DOC-FIN",
        supplier="Kite Bearings",
        visibility="finance",
        excerpt="Payment terms: net 45 days.",
    )

    operations_response = ask(
        context.client, reader_key(context, "operations")
    )
    assert operations_response.status_code == 200
    assert operations_response.json() == {
        "status": "answered",
        "net_days": 30,
        "citations": [
            {
                "document_id": "DOC-OPS",
                "revision": 1,
                "supplier": "Kite Bearings",
                "evidence": "Payment terms: net 30 days.",
            }
        ],
    }

    finance_response = ask(context.client, reader_key(context, "finance"))
    assert finance_response.status_code == 200
    finance_body = finance_response.json()
    assert finance_body["status"] == "conflicting_evidence"
    assert finance_body["net_days"] is None
    assert [item["document_id"] for item in finance_body["citations"]] == [
        "DOC-FIN",
        "DOC-OPS",
    ]
    assert [item["evidence"] for item in finance_body["citations"]] == [
        "Payment terms: net 45 days.",
        "Payment terms: net 30 days.",
    ]
    assert_answer_shape(finance_body)


# ---------------------------------------------------------- B. supplier match


def test_supplier_matching_is_exact_case_insensitive_and_trimmed(
    stage4_context: Stage4Context,
    session_factory: sessionmaker[Session],
) -> None:
    context = stage4_context
    seed_upsert(
        session_factory,
        context.company.company_id,
        event_id="evt-exact",
        document_id="doc-exact",
        supplier="Kite Bearings",
        excerpt="Payment terms: net 45 days.",
    )
    seed_upsert(
        session_factory,
        context.company.company_id,
        event_id="evt-ltd",
        document_id="doc-ltd",
        supplier="Kite Bearings Ltd",
        excerpt="Payment terms: net 60 days.",
    )
    key = reader_key(context, "finance")

    trimmed = ask(context.client, key, "  kite bearings  ")
    assert trimmed.status_code == 200
    assert trimmed.json() == {
        "status": "answered",
        "net_days": 45,
        "citations": [
            {
                "document_id": "doc-exact",
                "revision": 1,
                "supplier": "Kite Bearings",
                "evidence": "Payment terms: net 45 days.",
            }
        ],
    }

    upper = ask(context.client, key, "KITE BEARINGS")
    assert upper.status_code == 200
    assert upper.json()["net_days"] == 45

    for non_matching in (
        "Kite",
        "Bearings",
        "Kite  Bearings",
        "Kite Bearings Ltd.",
    ):
        response = ask(context.client, key, non_matching)
        assert response.status_code == 200
        assert response.json() == {
            "status": "insufficient_evidence",
            "net_days": None,
            "citations": [],
        }

    ltd = ask(context.client, key, "  kite bearings ltd  ")
    assert ltd.status_code == 200
    assert ltd.json()["status"] == "answered"
    assert ltd.json()["net_days"] == 60
    assert [item["document_id"] for item in ltd.json()["citations"]] == [
        "doc-ltd"
    ]


def test_supplier_matching_uses_sql_lower_btrim_on_stored_supplier(
    stage4_context: Stage4Context,
    session_factory: sessionmaker[Session],
) -> None:
    context = stage4_context
    seed_upsert(
        session_factory,
        context.company.company_id,
        event_id="evt-stored",
        document_id="doc-stored",
        supplier="Kite Bearings",
        excerpt="Payment terms: net 45 days.",
    )
    set_stored_supplier(
        session_factory,
        context.company.company_id,
        "doc-stored",
        "  KITE BEARINGS  ",
    )

    response = ask(
        context.client, reader_key(context, "finance"), "kite bearings"
    )

    assert response.status_code == 200
    assert response.json() == {
        "status": "answered",
        "net_days": 45,
        "citations": [
            {
                "document_id": "doc-stored",
                "revision": 1,
                "supplier": "  KITE BEARINGS  ",
                "evidence": "Payment terms: net 45 days.",
            }
        ],
    }


def test_supplier_answers_are_company_scoped(
    stage4_context: Stage4Context,
    session_factory: sessionmaker[Session],
) -> None:
    context = stage4_context
    other = provision_test_company(
        session_factory,
        context.settings,
        name="Birch Holdings",
        slug="birch-holdings",
    )
    seed_upsert(
        session_factory,
        context.company.company_id,
        event_id="evt-own",
        document_id="doc-shared",
        supplier="Kite Bearings",
        excerpt="Payment terms: net 45 days.",
    )
    seed_upsert(
        session_factory,
        other.company_id,
        event_id="evt-other",
        document_id="doc-shared",
        supplier="Kite Bearings",
        excerpt="Payment terms: net 90 days.",
    )
    seed_upsert(
        session_factory,
        other.company_id,
        event_id="evt-other-only",
        document_id="doc-other-only",
        supplier="Other Only",
        excerpt="Payment terms: net 30 days.",
    )

    own = ask(context.client, reader_key(context, "finance"))
    assert own.status_code == 200
    assert own.json()["status"] == "answered"
    assert own.json()["net_days"] == 45
    assert [item["document_id"] for item in own.json()["citations"]] == [
        "doc-shared"
    ]

    other_key = identity_credential_map(other)[("reader", "finance")][1].api_key
    other_response = ask(context.client, other_key)
    assert other_response.status_code == 200
    assert other_response.json()["status"] == "answered"
    assert other_response.json()["net_days"] == 90
    assert other_response.json()["citations"] == [
        {
            "document_id": "doc-shared",
            "revision": 1,
            "supplier": "Kite Bearings",
            "evidence": "Payment terms: net 90 days.",
        }
    ]

    own_only = ask(context.client, reader_key(context, "finance"), "Other Only")
    assert own_only.status_code == 200
    assert own_only.json() == {
        "status": "insufficient_evidence",
        "net_days": None,
        "citations": [],
    }


def test_company_id_and_role_never_come_from_request_fields_or_query(
    stage4_context: Stage4Context,
    session_factory: sessionmaker[Session],
) -> None:
    context = stage4_context
    other = provision_test_company(
        session_factory,
        context.settings,
        name="Birch Holdings",
        slug="birch-holdings",
    )
    seed_upsert(
        session_factory,
        context.company.company_id,
        event_id="evt-own",
        document_id="doc-own",
        supplier="Kite Bearings",
        excerpt="Payment terms: net 45 days.",
    )
    seed_upsert(
        session_factory,
        other.company_id,
        event_id="evt-other",
        document_id="doc-other",
        supplier="Kite Bearings",
        excerpt="Payment terms: net 90 days.",
    )
    key = reader_key(context, "finance")

    for extra in (
        {"company_id": str(other.company_id)},
        {"role": "operations"},
    ):
        response = post_answer(
            context.client,
            key,
            {**answer_payload(), **extra},
        )
        assert response.status_code == 422
        assert isinstance(response.json()["detail"], list)
        assert "doc-own" not in response.text
        assert "doc-other" not in response.text

    query_attempt = ask(
        context.client,
        key,
        params={"company_id": str(other.company_id), "role": "operations"},
    )
    assert query_attempt.status_code == 200
    assert query_attempt.json()["status"] == "answered"
    assert query_attempt.json()["net_days"] == 45
    assert [item["document_id"] for item in query_attempt.json()["citations"]] == [
        "doc-own"
    ]


def test_role_query_parameter_is_ignored_for_visibility(
    stage4_context: Stage4Context,
    session_factory: sessionmaker[Session],
) -> None:
    context = stage4_context
    seed_upsert(
        session_factory,
        context.company.company_id,
        event_id="evt-ops",
        document_id="doc-ops",
        visibility="operations",
        excerpt="Payment terms: net 30 days.",
    )
    seed_upsert(
        session_factory,
        context.company.company_id,
        event_id="evt-fin",
        document_id="doc-fin",
        visibility="finance",
        excerpt="Payment terms: net 45 days.",
    )

    ops = ask(
        context.client,
        reader_key(context, "operations"),
        params={"role": "finance"},
    )
    assert ops.status_code == 200
    assert ops.json() == {
        "status": "answered",
        "net_days": 30,
        "citations": [
            {
                "document_id": "doc-ops",
                "revision": 1,
                "supplier": "Kite Bearings",
                "evidence": "Payment terms: net 30 days.",
            }
        ],
    }

    finance = ask(
        context.client,
        reader_key(context, "finance"),
        params={"role": "operations"},
    )
    assert finance.status_code == 200
    assert finance.json()["status"] == "conflicting_evidence"
    assert [item["document_id"] for item in finance.json()["citations"]] == [
        "doc-fin",
        "doc-ops",
    ]


# ------------------------------------------------------- C. latest revisions


def test_latest_revision_replaces_older_content(
    stage4_context: Stage4Context,
    session_factory: sessionmaker[Session],
) -> None:
    context = stage4_context
    seed_upsert(
        session_factory,
        context.company.company_id,
        event_id="evt-1",
        document_id="doc-latest",
        revision=1,
        excerpt="Payment terms: net 30 days.",
    )
    seed_upsert(
        session_factory,
        context.company.company_id,
        event_id="evt-2",
        document_id="doc-latest",
        revision=2,
        excerpt="Payment terms: net 45 days.",
    )

    response = ask(context.client, reader_key(context, "finance"))

    assert response.status_code == 200
    assert response.json() == {
        "status": "answered",
        "net_days": 45,
        "citations": [
            {
                "document_id": "doc-latest",
                "revision": 2,
                "supplier": "Kite Bearings",
                "evidence": "Payment terms: net 45 days.",
            }
        ],
    }


def test_latest_inaccessible_revision_does_not_fall_back_to_older_revision(
    stage4_context: Stage4Context,
    session_factory: sessionmaker[Session],
) -> None:
    context = stage4_context
    seed_upsert(
        session_factory,
        context.company.company_id,
        event_id="evt-1",
        document_id="doc-visibility",
        revision=1,
        visibility="operations",
        excerpt="Payment terms: net 30 days.",
    )
    seed_upsert(
        session_factory,
        context.company.company_id,
        event_id="evt-2",
        document_id="doc-visibility",
        revision=2,
        visibility="finance",
        excerpt="Payment terms: net 45 days.",
    )

    operations = ask(context.client, reader_key(context, "operations"))
    assert operations.status_code == 200
    assert operations.json() == {
        "status": "insufficient_evidence",
        "net_days": None,
        "citations": [],
    }

    finance = ask(context.client, reader_key(context, "finance"))
    assert finance.status_code == 200
    assert finance.json() == {
        "status": "answered",
        "net_days": 45,
        "citations": [
            {
                "document_id": "doc-visibility",
                "revision": 2,
                "supplier": "Kite Bearings",
                "evidence": "Payment terms: net 45 days.",
            }
        ],
    }


def test_latest_operations_revision_is_visible_to_finance_without_old_content(
    stage4_context: Stage4Context,
    session_factory: sessionmaker[Session],
) -> None:
    context = stage4_context
    seed_upsert(
        session_factory,
        context.company.company_id,
        event_id="evt-1",
        document_id="doc-ops-latest",
        revision=1,
        supplier="Other Supplier",
        visibility="finance",
        excerpt="Payment terms: net 30 days.",
    )
    seed_upsert(
        session_factory,
        context.company.company_id,
        event_id="evt-2",
        document_id="doc-ops-latest",
        revision=2,
        supplier="Other Supplier",
        visibility="operations",
        excerpt="Payment terms: net 60 days.",
    )

    for role in ("operations", "finance"):
        response = ask(
            context.client, reader_key(context, role), "Other Supplier"
        )
        assert response.status_code == 200
        assert response.json() == {
            "status": "answered",
            "net_days": 60,
            "citations": [
                {
                    "document_id": "doc-ops-latest",
                    "revision": 2,
                    "supplier": "Other Supplier",
                    "evidence": "Payment terms: net 60 days.",
                }
            ],
        }


def test_withdrawn_latest_revision_excludes_document_and_higher_upsert_restores(
    stage4_context: Stage4Context,
    session_factory: sessionmaker[Session],
) -> None:
    context = stage4_context
    company_id = context.company.company_id
    seed_upsert(
        session_factory,
        company_id,
        event_id="evt-1",
        document_id="doc-withdraw",
        revision=1,
        excerpt="Payment terms: net 30 days.",
    )
    seed_withdraw(
        session_factory,
        company_id,
        event_id="evt-2",
        document_id="doc-withdraw",
        revision=2,
    )

    withdrawn = ask(context.client, reader_key(context, "finance"))
    assert withdrawn.status_code == 200
    assert withdrawn.json() == {
        "status": "insufficient_evidence",
        "net_days": None,
        "citations": [],
    }

    seed_upsert(
        session_factory,
        company_id,
        event_id="evt-3",
        document_id="doc-withdraw",
        revision=3,
        visibility="operations",
        excerpt="Payment terms: net 60 days.",
    )
    for role in ("operations", "finance"):
        restored = ask(context.client, reader_key(context, role))
        assert restored.status_code == 200
        assert restored.json() == {
            "status": "answered",
            "net_days": 60,
            "citations": [
                {
                    "document_id": "doc-withdraw",
                    "revision": 3,
                    "supplier": "Kite Bearings",
                    "evidence": "Payment terms: net 60 days.",
                }
            ],
        }


def test_withdrawn_and_inaccessible_evidence_do_not_affect_status_or_conflicts(
    stage4_context: Stage4Context,
    session_factory: sessionmaker[Session],
) -> None:
    context = stage4_context
    company_id = context.company.company_id
    seed_upsert(
        session_factory,
        company_id,
        event_id="evt-a",
        document_id="doc-a",
        excerpt="Payment terms: net 30 days.",
    )
    seed_upsert(
        session_factory,
        company_id,
        event_id="evt-b-1",
        document_id="doc-b",
        excerpt="Payment terms: net 45 days.",
    )
    seed_withdraw(
        session_factory,
        company_id,
        event_id="evt-b-2",
        document_id="doc-b",
        revision=2,
    )

    finance = ask(context.client, reader_key(context, "finance"))
    assert finance.status_code == 200
    assert finance.json() == {
        "status": "answered",
        "net_days": 30,
        "citations": [
            {
                "document_id": "doc-a",
                "revision": 1,
                "supplier": "Kite Bearings",
                "evidence": "Payment terms: net 30 days.",
            }
        ],
    }

    seed_upsert(
        session_factory,
        company_id,
        event_id="evt-c-1",
        document_id="doc-c",
        revision=1,
        supplier="Other Supplier",
        visibility="operations",
        excerpt="Payment terms: net 30 days.",
    )
    seed_upsert(
        session_factory,
        company_id,
        event_id="evt-c-2",
        document_id="doc-c",
        revision=2,
        supplier="Other Supplier",
        visibility="finance",
        excerpt="Payment terms: net 45 days.",
    )
    seed_upsert(
        session_factory,
        company_id,
        event_id="evt-d",
        document_id="doc-d",
        supplier="Other Supplier",
        visibility="operations",
        excerpt="Payment terms: net 60 days.",
    )

    operations = ask(
        context.client, reader_key(context, "operations"), "Other Supplier"
    )
    assert operations.status_code == 200
    assert operations.json() == {
        "status": "answered",
        "net_days": 60,
        "citations": [
            {
                "document_id": "doc-d",
                "revision": 1,
                "supplier": "Other Supplier",
                "evidence": "Payment terms: net 60 days.",
            }
        ],
    }


# ---------------------------------------------------------- D. extraction


def test_extraction_uses_exact_full_lines_and_cites_trimmed_evidence(
    stage4_context: Stage4Context,
    session_factory: sessionmaker[Session],
) -> None:
    context = stage4_context
    excerpt = (
        "Payment terms: net 0 days.\n"
        "Payment terms: net 030 days.\n"
        "Payment terms: net 2147483648 days.\n"
        "Payment terms: net 45 days\n"
        "payment terms: net 45 days.\n"
        "Payment Terms: net 45 days.\n"
        "Payment terms:  net 45 days.\n"
        "Payment terms: net 45 days. extra\n"
        "  Payment terms: net 45 days.  \n"
    )
    seed_upsert(
        session_factory,
        context.company.company_id,
        event_id="evt-extract",
        document_id="doc-extract",
        excerpt=excerpt,
    )

    response = ask(context.client, reader_key(context, "finance"))

    assert response.status_code == 200
    assert response.json() == {
        "status": "answered",
        "net_days": 45,
        "citations": [
            {
                "document_id": "doc-extract",
                "revision": 1,
                "supplier": "Kite Bearings",
                "evidence": "Payment terms: net 45 days.",
            }
        ],
    }


def test_extraction_only_invalid_or_missing_evidence_returns_insufficient(
    stage4_context: Stage4Context,
    session_factory: sessionmaker[Session],
) -> None:
    context = stage4_context
    seed_upsert(
        session_factory,
        context.company.company_id,
        event_id="evt-invalid",
        document_id="doc-invalid",
        excerpt=(
            "Payment terms: net 0 days.\n"
            "Payment terms: net -30 days.\n"
            "Payment terms: net 30 days\n"
            "Payment terms: net 2147483648 days.\n"
        ),
    )
    key = reader_key(context, "finance")

    invalid_only = ask(context.client, key)
    assert invalid_only.status_code == 200
    assert invalid_only.json() == {
        "status": "insufficient_evidence",
        "net_days": None,
        "citations": [],
    }

    no_documents = ask(context.client, key, "Supplier Without Documents")
    assert no_documents.status_code == 200
    assert no_documents.json() == {
        "status": "insufficient_evidence",
        "net_days": None,
        "citations": [],
    }


def test_extraction_accepts_postgresql_integer_max_and_rejects_overflow(
    stage4_context: Stage4Context,
    session_factory: sessionmaker[Session],
) -> None:
    context = stage4_context
    seed_upsert(
        session_factory,
        context.company.company_id,
        event_id="evt-max",
        document_id="doc-max",
        supplier="Max Supplier",
        excerpt="Payment terms: net 2147483647 days.",
    )
    seed_upsert(
        session_factory,
        context.company.company_id,
        event_id="evt-over",
        document_id="doc-over",
        supplier="Overflow Supplier",
        excerpt="Payment terms: net 2147483648 days.",
    )
    key = reader_key(context, "finance")

    max_response = ask(context.client, key, "Max Supplier")
    assert max_response.status_code == 200
    assert max_response.json()["status"] == "answered"
    assert max_response.json()["net_days"] == 2147483647

    overflow_response = ask(context.client, key, "Overflow Supplier")
    assert overflow_response.status_code == 200
    assert overflow_response.json() == {
        "status": "insufficient_evidence",
        "net_days": None,
        "citations": [],
    }


# ---------------------------------------------------------- E. resolution


def test_conflicting_evidence_across_documents_returns_null_net_days_and_all_citations(
    stage4_context: Stage4Context,
    session_factory: sessionmaker[Session],
) -> None:
    context = stage4_context
    seed_upsert(
        session_factory,
        context.company.company_id,
        event_id="evt-b",
        document_id="doc-b",
        excerpt="Payment terms: net 45 days.",
    )
    seed_upsert(
        session_factory,
        context.company.company_id,
        event_id="evt-a",
        document_id="doc-a",
        excerpt="Payment terms: net 30 days.",
    )

    response = ask(context.client, reader_key(context, "finance"))

    assert response.status_code == 200
    assert response.json() == {
        "status": "conflicting_evidence",
        "net_days": None,
        "citations": [
            {
                "document_id": "doc-a",
                "revision": 1,
                "supplier": "Kite Bearings",
                "evidence": "Payment terms: net 30 days.",
            },
            {
                "document_id": "doc-b",
                "revision": 1,
                "supplier": "Kite Bearings",
                "evidence": "Payment terms: net 45 days.",
            },
        ],
    }
    assert '"net_days":null' in response.text


def test_conflicting_evidence_within_one_document_cites_both_lines(
    stage4_context: Stage4Context,
    session_factory: sessionmaker[Session],
) -> None:
    context = stage4_context
    seed_upsert(
        session_factory,
        context.company.company_id,
        event_id="evt-one",
        document_id="doc-one",
        excerpt=(
            "Payment terms: net 30 days.\n"
            "Payment terms: net 45 days.\n"
        ),
    )

    response = ask(context.client, reader_key(context, "finance"))

    assert response.status_code == 200
    assert response.json() == {
        "status": "conflicting_evidence",
        "net_days": None,
        "citations": [
            {
                "document_id": "doc-one",
                "revision": 1,
                "supplier": "Kite Bearings",
                "evidence": "Payment terms: net 30 days.",
            },
            {
                "document_id": "doc-one",
                "revision": 1,
                "supplier": "Kite Bearings",
                "evidence": "Payment terms: net 45 days.",
            },
        ],
    }


def test_multiple_documents_with_same_terms_answer_and_cite_all(
    stage4_context: Stage4Context,
    session_factory: sessionmaker[Session],
) -> None:
    context = stage4_context
    for event_id, document_id in (
        ("evt-c", "doc-c"),
        ("evt-a", "doc-a"),
        ("evt-b", "doc-b"),
    ):
        seed_upsert(
            session_factory,
            context.company.company_id,
            event_id=event_id,
            document_id=document_id,
            excerpt="Payment terms: net 30 days.",
        )

    response = ask(context.client, reader_key(context, "finance"))

    assert response.status_code == 200
    assert response.json() == {
        "status": "answered",
        "net_days": 30,
        "citations": [
            {
                "document_id": document_id,
                "revision": 1,
                "supplier": "Kite Bearings",
                "evidence": "Payment terms: net 30 days.",
            }
            for document_id in ("doc-a", "doc-b", "doc-c")
        ],
    }


# ----------------------------------------------------- F. auth and errors


def test_feed_identities_are_forbidden_from_answering(
    stage4_context: Stage4Context,
    session_factory: sessionmaker[Session],
) -> None:
    context = stage4_context
    seed_upsert(
        session_factory,
        context.company.company_id,
        event_id="evt-1",
        document_id="doc-1",
        excerpt="Payment terms: net 45 days.",
    )

    response = ask(context.client, feed_key(context))

    assert response.status_code == 403
    assert response.json() == FORBIDDEN
    assert "doc-1" not in response.text
    assert "net 45" not in response.text


def test_missing_invalid_and_malformed_credentials_return_generic_401(
    stage4_context: Stage4Context,
) -> None:
    context = stage4_context
    key = reader_key(context, "finance")
    payload = answer_payload()
    wrong_secret = key[:-1] + ("A" if key[-1] != "A" else "B")
    unknown = f"synq_{uuid4()}.{'A' * 43}"

    responses = [
        context.client.post("/answers", json=payload),
        context.client.post(
            "/answers",
            headers={"Authorization": f"Token {key}"},
            json=payload,
        ),
        context.client.post(
            "/answers",
            headers={"Authorization": "Bearer"},
            json=payload,
        ),
        post_answer(context.client, "not-a-key", payload),
        post_answer(context.client, wrong_secret, payload),
        post_answer(context.client, unknown, payload),
    ]

    for response in responses:
        assert response.status_code == 401
        assert response.json() == GENERIC_AUTH_FAILURE
        assert response.headers["www-authenticate"] == "Bearer"
        for secret in (key, wrong_secret, unknown):
            assert secret not in response.text


def test_expired_revoked_and_inactive_reader_credentials_return_generic_401(
    stage4_context: Stage4Context,
    session_factory: sessionmaker[Session],
) -> None:
    context = stage4_context
    identity_id, credential = identity_credential_map(context.company)[
        ("reader", "finance")
    ]
    payload = answer_payload()

    with session_factory() as session, session.begin():
        session.execute(
            update(ApiCredential)
            .where(ApiCredential.id == credential.credential_id)
            .values(expires_at=utc_now() - timedelta(seconds=1))
        )
    expired = post_answer(context.client, credential.api_key, payload)
    assert expired.status_code == 401
    assert expired.json() == GENERIC_AUTH_FAILURE

    with session_factory() as session, session.begin():
        session.execute(
            update(ApiCredential)
            .where(ApiCredential.id == credential.credential_id)
            .values(expires_at=None, revoked_at=utc_now())
        )
    revoked = post_answer(context.client, credential.api_key, payload)
    assert revoked.status_code == 401
    assert revoked.json() == GENERIC_AUTH_FAILURE

    with session_factory() as session, session.begin():
        session.execute(
            update(ApiCredential)
            .where(ApiCredential.id == credential.credential_id)
            .values(revoked_at=None, expires_at=None)
        )
        session.execute(
            update(Identity)
            .where(Identity.id == identity_id)
            .values(is_active=False)
        )
    inactive = post_answer(context.client, credential.api_key, payload)
    assert inactive.status_code == 401
    assert inactive.json() == GENERIC_AUTH_FAILURE
    for response in (expired, revoked, inactive):
        assert response.headers["www-authenticate"] == "Bearer"
        assert credential.api_key not in response.text


@pytest.mark.parametrize(
    "payload",
    [
        {"question": "What are the payment terms?"},
        {"supplier": "Kite Bearings"},
        {"supplier": "", "question": "What are the payment terms?"},
        {"supplier": "   ", "question": "What are the payment terms?"},
        {"supplier": 123, "question": "What are the payment terms?"},
        {"supplier": True, "question": "What are the payment terms?"},
        {"supplier": None, "question": "What are the payment terms?"},
        {"supplier": ["Kite Bearings"], "question": "What are the payment terms?"},
        {"supplier": "Kite Bearings", "question": ""},
        {"supplier": "Kite Bearings", "question": "   "},
        {"supplier": "Kite Bearings", "question": 123},
        {"supplier": "Kite Bearings", "question": "What are the payment terms"},
        {
            "supplier": "Kite Bearings",
            "question": "What is the payment terms?",
        },
        {
            "supplier": "Kite Bearings",
            "question": "What are the payment terms? please",
        },
        {
            **answer_payload(),
            "company_id": "11111111-1111-1111-1111-111111111111",
        },
        {**answer_payload(), "role": "finance"},
        {**answer_payload(), "unexpected": "field"},
    ],
)
def test_invalid_answer_requests_return_422_without_leaking_data(
    stage4_context: Stage4Context,
    session_factory: sessionmaker[Session],
    payload: dict[str, Any],
) -> None:
    context = stage4_context
    seed_upsert(
        session_factory,
        context.company.company_id,
        event_id="evt-1",
        document_id="doc-secret-id",
        excerpt="Payment terms: net 45 days.",
    )
    key = reader_key(context, "finance")

    response = post_answer(context.client, key, payload)

    assert response.status_code == 422
    detail = response.json()["detail"]
    assert isinstance(detail, list) and detail
    for error in detail:
        assert set(error) == {"type", "loc", "msg"}
    assert "errors.pydantic.dev" not in response.text
    assert "postgresql" not in response.text.lower()
    assert "doc-secret-id" not in response.text
    assert "net 45 days" not in response.text
    assert "Kite Bearings" not in response.text
    assert key not in response.text

    still_valid = ask(context.client, key)
    assert still_valid.status_code == 200
    assert still_valid.json()["status"] == "answered"


@pytest.mark.parametrize("body", [[], ["Kite Bearings"], "text", 123, None])
def test_non_object_answer_requests_return_422(
    stage4_context: Stage4Context,
    body: Any,
) -> None:
    context = stage4_context
    response = context.client.post(
        "/answers",
        headers={"Authorization": f"Bearer {reader_key(context, 'finance')}"},
        json=body,
    )

    assert response.status_code == 422
    detail = response.json()["detail"]
    assert isinstance(detail, list) and detail
    for error in detail:
        assert set(error) == {"type", "loc", "msg"}


def test_invalid_json_answer_request_returns_safe_422(
    stage4_context: Stage4Context,
) -> None:
    context = stage4_context
    response = context.client.post(
        "/answers",
        headers={
            "Authorization": f"Bearer {reader_key(context, 'finance')}",
            "Content-Type": "application/json",
        },
        content="{not-json",
    )

    assert response.status_code == 422
    detail = response.json()["detail"]
    assert isinstance(detail, list) and detail
    for error in detail:
        assert set(error) == {"type", "loc", "msg"}
    assert "errors.pydantic.dev" not in response.text
    assert "not-json" not in response.text


def test_question_matching_is_case_insensitive_after_trim(
    stage4_context: Stage4Context,
    session_factory: sessionmaker[Session],
) -> None:
    context = stage4_context
    seed_upsert(
        session_factory,
        context.company.company_id,
        event_id="evt-question",
        document_id="doc-question",
        excerpt="Payment terms: net 45 days.",
    )
    key = reader_key(context, "finance")
    expected = {
        "status": "answered",
        "net_days": 45,
        "citations": [
            {
                "document_id": "doc-question",
                "revision": 1,
                "supplier": "Kite Bearings",
                "evidence": "Payment terms: net 45 days.",
            }
        ],
    }

    for question in (
        "What are the payment terms?",
        "what are the payment terms?",
        "  WHAT ARE THE PAYMENT TERMS?  ",
    ):
        response = ask(
            context.client,
            key,
            supplier="  kItE bEaRiNgS  ",
            question=question,
        )
        assert response.status_code == 200
        assert response.json() == expected


@pytest.mark.parametrize(
    ("failure", "expected_log", "expected_body"),
    [
        (
            SQLAlchemyError(
                "SELECT secret_excerpt FROM document_revisions "
                "WHERE supplier = 'Kite Bearings'"
            ),
            "Answer database failure (SQLAlchemyError).",
            GENERIC_500,
        ),
        (
            RuntimeError("sensitive payment terms net 45 days"),
            "Answer processing failure (RuntimeError).",
            GENERIC_500,
        ),
    ],
)
def test_database_and_unexpected_failures_return_sanitized_500_and_safe_logs(
    stage4_context: Stage4Context,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    failure: Exception,
    expected_log: str,
    expected_body: dict[str, str],
) -> None:
    context = stage4_context
    key = reader_key(context, "finance")

    def fail_answer(*args: object, **kwargs: object) -> object:
        raise failure

    monkeypatch.setattr(
        answers_route, "answer_supplier_question", fail_answer
    )

    with caplog.at_level(logging.ERROR, logger="app.api.routes.answers"):
        response = ask(context.client, key)

    assert response.status_code == 500
    assert response.json() == expected_body
    assert "secret_excerpt" not in response.text
    assert "SELECT" not in response.text
    assert "Kite Bearings" not in response.text
    assert "net 45 days" not in response.text
    assert key not in response.text
    messages = [
        record.getMessage()
        for record in caplog.records
        if record.name == "app.api.routes.answers"
    ]
    assert messages == [expected_log]
    for record in caplog.records:
        assert record.exc_info is None
    assert "secret_excerpt" not in caplog.text
    assert "net 45 days" not in caplog.text
    assert key not in caplog.text


def test_route_maps_service_invalid_input_error_to_422(
    stage4_context: Stage4Context,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    context = stage4_context
    key = reader_key(context, "finance")

    def invalid_answer(*args: object, **kwargs: object) -> object:
        raise InvalidAnswerInputError("Unsupported question.")

    monkeypatch.setattr(
        answers_route, "answer_supplier_question", invalid_answer
    )

    response = ask(context.client, key)

    assert response.status_code == 422
    assert response.json() == {"detail": "Unsupported question."}
    assert key not in response.text


# ----------------------------------------------------- G. citations


def test_citations_use_external_id_latest_revision_and_exact_stored_evidence(
    stage4_context: Stage4Context,
    session_factory: sessionmaker[Session],
) -> None:
    context = stage4_context
    company_id = context.company.company_id
    seed_upsert(
        session_factory,
        company_id,
        event_id="evt-1",
        document_id="DOC-CITE",
        revision=1,
        excerpt="Payment terms: net 30 days.",
    )
    seed_upsert(
        session_factory,
        company_id,
        event_id="evt-2",
        document_id="DOC-CITE",
        revision=2,
        excerpt="Intro\n  Payment terms: net 45 days.  \nOutro",
    )

    response = ask(context.client, reader_key(context, "finance"))

    assert response.status_code == 200
    body = response.json()
    assert body == {
        "status": "answered",
        "net_days": 45,
        "citations": [
            {
                "document_id": "DOC-CITE",
                "revision": 2,
                "supplier": "Kite Bearings",
                "evidence": "Payment terms: net 45 days.",
            }
        ],
    }
    assert_answer_shape(body)
    internal_id = document_id_for(session_factory, company_id, "DOC-CITE")
    assert str(internal_id) not in response.text
    assert str(internal_id) not in body["citations"][0]["document_id"]


def test_citations_are_deterministic_ordered_and_include_every_valid_line(
    stage4_context: Stage4Context,
    session_factory: sessionmaker[Session],
) -> None:
    context = stage4_context
    company_id = context.company.company_id
    seed_upsert(
        session_factory,
        company_id,
        event_id="evt-z",
        document_id="doc-z",
        excerpt=(
            "Payment terms: net 30 days.\n"
            "Payment terms: net 30 days.\n"
        ),
    )
    seed_upsert(
        session_factory,
        company_id,
        event_id="evt-m",
        document_id="doc-m",
        excerpt="Payment terms: net 30 days.",
    )
    seed_upsert(
        session_factory,
        company_id,
        event_id="evt-a",
        document_id="doc-a",
        excerpt=(
            "Payment terms: net 30 days.\n"
            "Payment terms: net 30 days.\n"
        ),
    )

    response = ask(context.client, reader_key(context, "finance"))

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "answered"
    assert body["net_days"] == 30
    assert [
        (item["document_id"], item["evidence"])
        for item in body["citations"]
    ] == [
        ("doc-a", "Payment terms: net 30 days."),
        ("doc-a", "Payment terms: net 30 days."),
        ("doc-m", "Payment terms: net 30 days."),
        ("doc-z", "Payment terms: net 30 days."),
        ("doc-z", "Payment terms: net 30 days."),
    ]
    assert all(item["revision"] == 1 for item in body["citations"])
    assert all(item["supplier"] == "Kite Bearings" for item in body["citations"])


def test_citations_exclude_withdrawn_inaccessible_and_historical_revisions(
    stage4_context: Stage4Context,
    session_factory: sessionmaker[Session],
) -> None:
    context = stage4_context
    company_id = context.company.company_id
    seed_upsert(
        session_factory,
        company_id,
        event_id="evt-history-1",
        document_id="doc-history",
        revision=1,
        excerpt="Payment terms: net 30 days.",
    )
    seed_upsert(
        session_factory,
        company_id,
        event_id="evt-history-2",
        document_id="doc-history",
        revision=2,
        excerpt="Payment terms: net 45 days.",
    )
    seed_upsert(
        session_factory,
        company_id,
        event_id="evt-withdrawn-1",
        document_id="doc-withdrawn",
        revision=1,
        visibility="operations",
        excerpt="Payment terms: net 30 days.",
    )
    seed_withdraw(
        session_factory,
        company_id,
        event_id="evt-withdrawn-2",
        document_id="doc-withdrawn",
        revision=2,
    )
    seed_upsert(
        session_factory,
        company_id,
        event_id="evt-finance-only",
        document_id="doc-finance-only",
        excerpt="Payment terms: net 30 days.",
    )
    seed_upsert(
        session_factory,
        company_id,
        event_id="evt-ops-1",
        document_id="doc-latest-ops",
        revision=1,
        excerpt="Payment terms: net 30 days.",
    )
    seed_upsert(
        session_factory,
        company_id,
        event_id="evt-ops-2",
        document_id="doc-latest-ops",
        revision=2,
        visibility="operations",
        excerpt="Payment terms: net 30 days.",
    )

    operations = ask(context.client, reader_key(context, "operations"))
    assert operations.status_code == 200
    assert operations.json() == {
        "status": "answered",
        "net_days": 30,
        "citations": [
            {
                "document_id": "doc-latest-ops",
                "revision": 2,
                "supplier": "Kite Bearings",
                "evidence": "Payment terms: net 30 days.",
            }
        ],
    }

    finance = ask(context.client, reader_key(context, "finance"))
    assert finance.status_code == 200
    body = finance.json()
    assert body["status"] == "conflicting_evidence"
    assert body["net_days"] is None
    assert [
        (item["document_id"], item["revision"], item["evidence"])
        for item in body["citations"]
    ] == [
        ("doc-finance-only", 1, "Payment terms: net 30 days."),
        ("doc-history", 2, "Payment terms: net 45 days."),
        ("doc-latest-ops", 2, "Payment terms: net 30 days."),
    ]
    assert "doc-withdrawn" not in finance.text
    assert "doc-finance-only" not in operations.text
    assert "doc-latest-ops" in finance.text


# ----------------------------------------------------- OpenAPI integration


def test_openapi_document_is_generated_with_answers_endpoint(
    stage4_context: Stage4Context,
) -> None:
    response = stage4_context.client.get("/openapi.json")

    assert response.status_code == 200
    schema = response.json()
    assert schema["info"]["version"] == "0.4.0"
    assert "/events" in schema["paths"]
    assert "/answers" in schema["paths"]
    post = schema["paths"]["/answers"]["post"]
    for code in ("200", "401", "403", "422", "500"):
        assert code in post["responses"]
