"""Real-HTTP acceptance tests for ingestion, answers, extraction, and isolation."""

from __future__ import annotations

from typing import Any

from tests.fixtures.stage5 import (
    DEFAULT_SUPPLIER,
    SUPPORTED_QUESTION,
    LiveServer,
    answer_payload,
    ask_answer,
    assert_answer_shape,
    assert_database_integrity,
    citation,
    fetch_document,
    fetch_event,
    post_answer,
    post_event,
    provision_company,
    upsert_payload,
    withdraw_payload,
)


def _seed_upsert(
    server: LiveServer,
    feed_key: str,
    *,
    event_id: str,
    document_id: str,
    revision: int = 1,
    supplier: str = DEFAULT_SUPPLIER,
    visibility: str = "operations",
    excerpt: str = "Payment terms: net 30 days.",
) -> None:
    response = post_event(
        server,
        feed_key,
        upsert_payload(
            event_id=event_id,
            document_id=document_id,
            revision=revision,
            supplier=supplier,
            visibility=visibility,
            excerpt=excerpt,
        ),
    )
    assert response.status == 200, f"event seeding failed: {response.status}"
    assert response.json()["status"] == "applied"


def test_acceptance_event_workflow_and_database_state(
    acceptance_live_server: LiveServer,
) -> None:
    server = acceptance_live_server
    company = provision_company(
        server, "Acceptance Company A", "acceptance-company-a"
    )
    feed = company.api_key("feed")
    operations = company.api_key("reader", "operations")
    finance = company.api_key("reader", "finance")

    events = [
        (
            "evt-doc-a-r1",
            "DOC-A",
            1,
            "operations",
            "Payment terms: net 30 days.",
        ),
        (
            "evt-doc-a-r2",
            "DOC-A",
            2,
            "operations",
            "Payment terms: net 45 days.",
        ),
        (
            "evt-doc-b-r1",
            "DOC-B",
            1,
            "finance",
            "Payment terms: net 45 days.",
        ),
        (
            "evt-doc-c-r1",
            "DOC-C",
            1,
            "operations",
            "Payment terms: net 60 days.",
        ),
    ]
    for event_id, document_id, revision, visibility, excerpt in events:
        response = post_event(
            server,
            feed,
            upsert_payload(
                event_id=event_id,
                document_id=document_id,
                revision=revision,
                supplier="Kite Bearings",
                visibility=visibility,
                excerpt=excerpt,
            ),
        )
        assert response.status == 200
        assert response.json() == {
            "event_id": event_id,
            "document_id": document_id,
            "revision": revision,
            "status": "applied",
        }

    doc_a = fetch_document(server.engine, company.company_id, "DOC-A")
    assert doc_a is not None
    assert str(doc_a["company_id"]) == company.company_id
    assert len(doc_a["revisions"]) == 2
    assert [
        (
            row["revision"],
            row["operation"],
            row["supplier"],
            row["visibility"],
            row["excerpt"],
        )
        for row in doc_a["revisions"]
    ] == [
        (1, "upsert", "Kite Bearings", "operations", "Payment terms: net 30 days."),
        (2, "upsert", "Kite Bearings", "operations", "Payment terms: net 45 days."),
    ]
    assert doc_a["latest_revision_id"] == doc_a["revisions"][1]["id"]

    doc_b = fetch_document(server.engine, company.company_id, "DOC-B")
    assert doc_b is not None
    assert len(doc_b["revisions"]) == 1
    assert doc_b["revisions"][0]["visibility"] == "finance"
    assert doc_b["latest_revision_id"] == doc_b["revisions"][0]["id"]

    doc_c = fetch_document(server.engine, company.company_id, "DOC-C")
    assert doc_c is not None
    assert len(doc_c["revisions"]) == 1
    assert doc_c["revisions"][0]["excerpt"] == "Payment terms: net 60 days."
    assert doc_c["latest_revision_id"] == doc_c["revisions"][0]["id"]

    for event_id, document_id, revision in (
        ("evt-doc-a-r1", "DOC-A", 1),
        ("evt-doc-a-r2", "DOC-A", 2),
        ("evt-doc-b-r1", "DOC-B", 1),
        ("evt-doc-c-r1", "DOC-C", 1),
    ):
        event = fetch_event(server.engine, company.company_id, event_id)
        assert event is not None
        assert event["status"] == "applied"
        assert event["revision"] == revision
        assert str(event["document_id"]) == str(
            fetch_document(server.engine, company.company_id, document_id)["id"]
        )

    operations_answer = ask_answer(server, operations)
    assert operations_answer.status == 200
    assert operations_answer.json() == {
        "status": "conflicting_evidence",
        "net_days": None,
        "citations": [
            citation(
                "DOC-A",
                2,
                "Payment terms: net 45 days.",
                "Kite Bearings",
            ),
            citation(
                "DOC-C",
                1,
                "Payment terms: net 60 days.",
                "Kite Bearings",
            ),
        ],
    }
    assert_answer_shape(operations_answer.json())

    finance_answer = ask_answer(server, finance)
    assert finance_answer.status == 200
    assert finance_answer.json() == {
        "status": "conflicting_evidence",
        "net_days": None,
        "citations": [
            citation(
                "DOC-A",
                2,
                "Payment terms: net 45 days.",
                "Kite Bearings",
            ),
            citation(
                "DOC-B",
                1,
                "Payment terms: net 45 days.",
                "Kite Bearings",
            ),
            citation(
                "DOC-C",
                1,
                "Payment terms: net 60 days.",
                "Kite Bearings",
            ),
        ],
    }
    assert_answer_shape(finance_answer.json())
    assert str(doc_a["id"]) not in operations_answer.text
    assert str(doc_b["id"]) not in finance_answer.text

    assert_database_integrity(server.engine)


def test_acceptance_idempotency_conflicts_and_revision_ordering(
    acceptance_live_server: LiveServer,
) -> None:
    server = acceptance_live_server
    company = provision_company(
        server, "Acceptance Company A", "acceptance-company-a"
    )
    feed = company.api_key("feed")
    finance = company.api_key("reader", "finance")

    first_payload = upsert_payload(
        event_id="evt-idem-1",
        document_id="DOC-IDEM",
        revision=1,
        supplier="Idempotent Supplier",
        excerpt="Payment terms: net 30 days.",
    )
    first = post_event(server, feed, first_payload)
    assert first.status == 200
    assert first.json() == {
        "event_id": "evt-idem-1",
        "document_id": "DOC-IDEM",
        "revision": 1,
        "status": "applied",
    }

    retry = post_event(server, feed, first_payload)
    assert retry.status == 200
    assert retry.json() == {
        "event_id": "evt-idem-1",
        "document_id": "DOC-IDEM",
        "revision": 1,
        "status": "retry",
    }

    same_event_conflict = post_event(
        server,
        feed,
        {
            **first_payload,
            "excerpt": "Payment terms: net 45 days.",
        },
    )
    assert same_event_conflict.status == 409
    assert same_event_conflict.json() == {
        "detail": "Event ID conflicts with a previously accepted event."
    }

    duplicate_revision = post_event(
        server,
        feed,
        {**first_payload, "event_id": "evt-idem-duplicate"},
    )
    assert duplicate_revision.status == 200
    assert duplicate_revision.json() == {
        "event_id": "evt-idem-duplicate",
        "document_id": "DOC-IDEM",
        "revision": 1,
        "status": "duplicate_revision",
    }

    revision_conflict = post_event(
        server,
        feed,
        {
            **first_payload,
            "event_id": "evt-idem-rev-conflict",
            "excerpt": "Payment terms: net 60 days.",
        },
    )
    assert revision_conflict.status == 409
    assert revision_conflict.json() == {
        "detail": "Revision 1 conflicts with an existing revision."
    }
    assert (
        fetch_event(server.engine, company.company_id, "evt-idem-rev-conflict")
        is None
    )
    assert (
        fetch_event(server.engine, company.company_id, "evt-idem-1")["status"]
        == "applied"
    )
    assert (
        fetch_event(server.engine, company.company_id, "evt-idem-duplicate")[
            "status"
        ]
        == "duplicate_revision"
    )
    idem_doc = fetch_document(server.engine, company.company_id, "DOC-IDEM")
    assert idem_doc is not None
    assert len(idem_doc["revisions"]) == 1
    assert idem_doc["revisions"][0]["excerpt"] == "Payment terms: net 30 days."

    _seed_upsert(
        server,
        feed,
        event_id="evt-rev-3",
        document_id="DOC-REV",
        revision=3,
        supplier="Revision Supplier",
        excerpt="Payment terms: net 60 days.",
    )
    stale = post_event(
        server,
        feed,
        upsert_payload(
            event_id="evt-rev-2",
            document_id="DOC-REV",
            revision=2,
            supplier="Revision Supplier",
            excerpt="Payment terms: net 45 days.",
        ),
    )
    assert stale.status == 200
    assert stale.json()["status"] == "stale"
    rev_doc = fetch_document(server.engine, company.company_id, "DOC-REV")
    assert rev_doc is not None
    assert [row["revision"] for row in rev_doc["revisions"]] == [2, 3]
    assert rev_doc["latest_revision_id"] == rev_doc["revisions"][-1]["id"]
    assert (
        fetch_event(server.engine, company.company_id, "evt-rev-2")["status"]
        == "stale"
    )
    stale_answer = ask_answer(
        server, finance, supplier="Revision Supplier"
    )
    assert stale_answer.status == 200
    assert stale_answer.json() == {
        "status": "answered",
        "net_days": 60,
        "citations": [
            citation(
                "DOC-REV",
                3,
                "Payment terms: net 60 days.",
                "Revision Supplier",
            )
        ],
    }

    higher = post_event(
        server,
        feed,
        upsert_payload(
            event_id="evt-rev-4",
            document_id="DOC-REV",
            revision=4,
            supplier="Revision Supplier",
            excerpt="Payment terms: net 90 days.",
        ),
    )
    assert higher.status == 200
    assert higher.json()["status"] == "applied"

    older_unseen = post_event(
        server,
        feed,
        upsert_payload(
            event_id="evt-rev-1",
            document_id="DOC-REV",
            revision=1,
            supplier="Revision Supplier",
            excerpt="Payment terms: net 20 days.",
        ),
    )
    assert older_unseen.status == 200
    assert older_unseen.json()["status"] == "stale"
    rev_doc = fetch_document(server.engine, company.company_id, "DOC-REV")
    assert rev_doc is not None
    assert [row["revision"] for row in rev_doc["revisions"]] == [1, 2, 3, 4]
    assert rev_doc["latest_revision_id"] == rev_doc["revisions"][-1]["id"]
    assert [row["revision"] for row in rev_doc["revisions"] if row["revision"] == 4] == [4]

    latest_answer = ask_answer(
        server, finance, supplier="Revision Supplier"
    )
    assert latest_answer.status == 200
    assert latest_answer.json() == {
        "status": "answered",
        "net_days": 90,
        "citations": [
            citation(
                "DOC-REV",
                4,
                "Payment terms: net 90 days.",
                "Revision Supplier",
            )
        ],
    }

    assert_database_integrity(server.engine)


def test_acceptance_withdrawal_tombstone_restoration_and_stale_restore(
    acceptance_live_server: LiveServer,
) -> None:
    server = acceptance_live_server
    company = provision_company(
        server, "Acceptance Company A", "acceptance-company-a"
    )
    feed = company.api_key("feed")
    operations = company.api_key("reader", "operations")

    _seed_upsert(
        server,
        feed,
        event_id="evt-withdraw-r1",
        document_id="DOC-WITHDRAW",
        revision=1,
        supplier="Withdraw Supplier",
        excerpt="Payment terms: net 30 days.",
    )
    before = ask_answer(
        server, operations, supplier="Withdraw Supplier"
    )
    assert before.status == 200
    assert before.json() == {
        "status": "answered",
        "net_days": 30,
        "citations": [
            citation(
                "DOC-WITHDRAW",
                1,
                "Payment terms: net 30 days.",
                "Withdraw Supplier",
            )
        ],
    }

    withdraw = post_event(
        server,
        feed,
        withdraw_payload(
            event_id="evt-withdraw-r2",
            document_id="DOC-WITHDRAW",
            revision=2,
        ),
    )
    assert withdraw.status == 200
    assert withdraw.json() == {
        "event_id": "evt-withdraw-r2",
        "document_id": "DOC-WITHDRAW",
        "revision": 2,
        "status": "applied",
    }
    withdrawn_doc = fetch_document(
        server.engine, company.company_id, "DOC-WITHDRAW"
    )
    assert withdrawn_doc is not None
    assert len(withdrawn_doc["revisions"]) == 2
    assert withdrawn_doc["revisions"][0]["operation"] == "upsert"
    tombstone = withdrawn_doc["revisions"][1]
    assert (
        tombstone["revision"],
        tombstone["operation"],
        tombstone["supplier"],
        tombstone["visibility"],
        tombstone["excerpt"],
    ) == (2, "withdraw", None, None, None)
    assert withdrawn_doc["latest_revision_id"] == tombstone["id"]

    during = ask_answer(server, operations, supplier="Withdraw Supplier")
    assert during.status == 200
    assert during.json() == {
        "status": "insufficient_evidence",
        "net_days": None,
        "citations": [],
    }

    older_existing = post_event(
        server,
        feed,
        upsert_payload(
            event_id="evt-withdraw-old-duplicate",
            document_id="DOC-WITHDRAW",
            revision=1,
            supplier="Withdraw Supplier",
            excerpt="Payment terms: net 30 days.",
        ),
    )
    assert older_existing.status == 200
    assert older_existing.json()["status"] == "duplicate_revision"
    still_withdrawn = ask_answer(
        server, operations, supplier="Withdraw Supplier"
    )
    assert still_withdrawn.json() == {
        "status": "insufficient_evidence",
        "net_days": None,
        "citations": [],
    }
    assert fetch_document(
        server.engine, company.company_id, "DOC-WITHDRAW"
    )["latest_revision_id"] == tombstone["id"]

    restored = post_event(
        server,
        feed,
        upsert_payload(
            event_id="evt-withdraw-r3",
            document_id="DOC-WITHDRAW",
            revision=3,
            supplier="Withdraw Supplier",
            excerpt="Payment terms: net 60 days.",
        ),
    )
    assert restored.status == 200
    assert restored.json()["status"] == "applied"
    restored_doc = fetch_document(
        server.engine, company.company_id, "DOC-WITHDRAW"
    )
    assert restored_doc is not None
    assert [row["revision"] for row in restored_doc["revisions"]] == [1, 2, 3]
    assert [row["operation"] for row in restored_doc["revisions"]] == [
        "upsert",
        "withdraw",
        "upsert",
    ]
    assert restored_doc["latest_revision_id"] == restored_doc["revisions"][2]["id"]
    after = ask_answer(server, operations, supplier="Withdraw Supplier")
    assert after.status == 200
    assert after.json() == {
        "status": "answered",
        "net_days": 60,
        "citations": [
            citation(
                "DOC-WITHDRAW",
                3,
                "Payment terms: net 60 days.",
                "Withdraw Supplier",
            )
        ],
    }

    _seed_upsert(
        server,
        feed,
        event_id="evt-stale-withdraw-r3",
        document_id="DOC-STALE-WITHDRAW",
        revision=3,
        supplier="Stale Withdraw Supplier",
        excerpt="Payment terms: net 45 days.",
    )
    stale_withdraw = post_event(
        server,
        feed,
        withdraw_payload(
            event_id="evt-stale-withdraw-r4",
            document_id="DOC-STALE-WITHDRAW",
            revision=4,
        ),
    )
    assert stale_withdraw.status == 200
    assert stale_withdraw.json()["status"] == "applied"
    stale_withdrawn_doc = fetch_document(
        server.engine, company.company_id, "DOC-STALE-WITHDRAW"
    )
    assert stale_withdrawn_doc is not None
    assert stale_withdrawn_doc["latest_revision_id"] == stale_withdrawn_doc[
        "revisions"
    ][-1]["id"]
    pointer_before_stale_restore = stale_withdrawn_doc["latest_revision_id"]

    stale_restore = post_event(
        server,
        feed,
        upsert_payload(
            event_id="evt-stale-withdraw-lower-upsert",
            document_id="DOC-STALE-WITHDRAW",
            revision=2,
            supplier="Stale Withdraw Supplier",
            excerpt="Payment terms: net 90 days.",
        ),
    )
    assert stale_restore.status == 200
    assert stale_restore.json()["status"] == "stale"
    stale_withdrawn_doc = fetch_document(
        server.engine, company.company_id, "DOC-STALE-WITHDRAW"
    )
    assert stale_withdrawn_doc["latest_revision_id"] == pointer_before_stale_restore
    assert [row["revision"] for row in stale_withdrawn_doc["revisions"]] == [
        2,
        3,
        4,
    ]
    stale_answer = ask_answer(
        server, operations, supplier="Stale Withdraw Supplier"
    )
    assert stale_answer.status == 200
    assert stale_answer.json() == {
        "status": "insufficient_evidence",
        "net_days": None,
        "citations": [],
    }

    assert_database_integrity(server.engine)


def test_acceptance_answer_resolution_visibility_citations_and_validation(
    acceptance_live_server: LiveServer,
) -> None:
    server = acceptance_live_server
    company = provision_company(
        server, "Acceptance Company A", "acceptance-company-a"
    )
    feed = company.api_key("feed")
    operations = company.api_key("reader", "operations")
    finance = company.api_key("reader", "finance")

    empty = ask_answer(server, operations, supplier="Unknown Supplier")
    assert empty.status == 200
    assert empty.json() == {
        "status": "insufficient_evidence",
        "net_days": None,
        "citations": [],
    }

    _seed_upsert(
        server,
        feed,
        event_id="evt-no-evidence",
        document_id="DOC-NO-EVIDENCE",
        supplier="No Evidence Supplier",
        excerpt="No payment terms are stated in this document.",
    )
    no_evidence = ask_answer(
        server, operations, supplier="No Evidence Supplier"
    )
    assert no_evidence.json() == {
        "status": "insufficient_evidence",
        "net_days": None,
        "citations": [],
    }

    _seed_upsert(
        server,
        feed,
        event_id="evt-agree-a",
        document_id="DOC-AGREE-A",
        supplier="Agree Supplier",
        visibility="operations",
        excerpt="Payment terms: net 45 days.",
    )
    _seed_upsert(
        server,
        feed,
        event_id="evt-agree-b",
        document_id="DOC-AGREE-B",
        supplier="Agree Supplier",
        visibility="finance",
        excerpt="Payment terms: net 45 days.",
    )
    ops_agree = ask_answer(server, operations, supplier="Agree Supplier")
    assert ops_agree.status == 200
    assert ops_agree.json() == {
        "status": "answered",
        "net_days": 45,
        "citations": [
            citation(
                "DOC-AGREE-A",
                1,
                "Payment terms: net 45 days.",
                "Agree Supplier",
            )
        ],
    }
    fin_agree = ask_answer(server, finance, supplier="Agree Supplier")
    assert fin_agree.status == 200
    assert fin_agree.json() == {
        "status": "answered",
        "net_days": 45,
        "citations": [
            citation(
                "DOC-AGREE-A",
                1,
                "Payment terms: net 45 days.",
                "Agree Supplier",
            ),
            citation(
                "DOC-AGREE-B",
                1,
                "Payment terms: net 45 days.",
                "Agree Supplier",
            ),
        ],
    }

    _seed_upsert(
        server,
        feed,
        event_id="evt-conflict-a",
        document_id="DOC-CONFLICT-A",
        supplier="Conflict Supplier",
        visibility="operations",
        excerpt="Payment terms: net 30 days.",
    )
    _seed_upsert(
        server,
        feed,
        event_id="evt-conflict-b",
        document_id="DOC-CONFLICT-B",
        supplier="Conflict Supplier",
        visibility="finance",
        excerpt="Payment terms: net 45 days.",
    )
    ops_conflict = ask_answer(server, operations, supplier="Conflict Supplier")
    assert ops_conflict.status == 200
    assert ops_conflict.json() == {
        "status": "answered",
        "net_days": 30,
        "citations": [
            citation(
                "DOC-CONFLICT-A",
                1,
                "Payment terms: net 30 days.",
                "Conflict Supplier",
            )
        ],
    }
    fin_conflict = ask_answer(server, finance, supplier="Conflict Supplier")
    assert fin_conflict.status == 200
    assert fin_conflict.json() == {
        "status": "conflicting_evidence",
        "net_days": None,
        "citations": [
            citation(
                "DOC-CONFLICT-A",
                1,
                "Payment terms: net 30 days.",
                "Conflict Supplier",
            ),
            citation(
                "DOC-CONFLICT-B",
                1,
                "Payment terms: net 45 days.",
                "Conflict Supplier",
            ),
        ],
    }

    _seed_upsert(
        server,
        feed,
        event_id="evt-intra-conflict",
        document_id="DOC-INTRA",
        supplier="Intra Conflict Supplier",
        excerpt="Payment terms: net 30 days.\nPayment terms: net 40 days.",
    )
    intra = ask_answer(server, operations, supplier="Intra Conflict Supplier")
    assert intra.status == 200
    assert intra.json() == {
        "status": "conflicting_evidence",
        "net_days": None,
        "citations": [
            citation(
                "DOC-INTRA",
                1,
                "Payment terms: net 30 days.",
                "Intra Conflict Supplier",
            ),
            citation(
                "DOC-INTRA",
                1,
                "Payment terms: net 40 days.",
                "Intra Conflict Supplier",
            ),
        ],
    }

    _seed_upsert(
        server,
        feed,
        event_id="evt-duplicate-line",
        document_id="DOC-DUP-LINE",
        supplier="Duplicate Line Supplier",
        excerpt=(
            "Payment terms: net 45 days.\n"
            "Payment terms: net 45 days."
        ),
    )
    duplicate_line = ask_answer(
        server, operations, supplier="Duplicate Line Supplier"
    )
    assert duplicate_line.status == 200
    assert duplicate_line.json() == {
        "status": "answered",
        "net_days": 45,
        "citations": [
            citation(
                "DOC-DUP-LINE",
                1,
                "Payment terms: net 45 days.",
                "Duplicate Line Supplier",
            ),
            citation(
                "DOC-DUP-LINE",
                1,
                "Payment terms: net 45 days.",
                "Duplicate Line Supplier",
            ),
        ],
    }

    _seed_upsert(
        server,
        feed,
        event_id="evt-visibility-r1",
        document_id="DOC-VISIBILITY",
        revision=1,
        supplier="Visibility Switch Supplier",
        visibility="operations",
        excerpt="Payment terms: net 30 days.",
    )
    _seed_upsert(
        server,
        feed,
        event_id="evt-visibility-r2",
        document_id="DOC-VISIBILITY",
        revision=2,
        supplier="Visibility Switch Supplier",
        visibility="finance",
        excerpt="Payment terms: net 60 days.",
    )
    ops_inaccessible_latest = ask_answer(
        server, operations, supplier="Visibility Switch Supplier"
    )
    assert ops_inaccessible_latest.status == 200
    assert ops_inaccessible_latest.json() == {
        "status": "insufficient_evidence",
        "net_days": None,
        "citations": [],
    }
    fin_latest = ask_answer(
        server, finance, supplier="Visibility Switch Supplier"
    )
    assert fin_latest.status == 200
    assert fin_latest.json() == {
        "status": "answered",
        "net_days": 60,
        "citations": [
            citation(
                "DOC-VISIBILITY",
                2,
                "Payment terms: net 60 days.",
                "Visibility Switch Supplier",
            )
        ],
    }

    _seed_upsert(
        server,
        feed,
        event_id="evt-answer-withdraw-r1",
        document_id="DOC-ANSWER-WITHDRAW",
        revision=1,
        supplier="Answer Withdraw Supplier",
        excerpt="Payment terms: net 30 days.",
    )
    withdrawn = post_event(
        server,
        feed,
        withdraw_payload(
            event_id="evt-answer-withdraw-r2",
            document_id="DOC-ANSWER-WITHDRAW",
            revision=2,
        ),
    )
    assert withdrawn.status == 200
    assert ask_answer(
        server, operations, supplier="Answer Withdraw Supplier"
    ).json() == {
        "status": "insufficient_evidence",
        "net_days": None,
        "citations": [],
    }

    for supplier_text in (
        "  agree supplier  ",
        "AGREE SUPPLIER",
    ):
        normalized = ask_answer(server, operations, supplier=supplier_text)
        assert normalized.status == 200
        assert normalized.json()["status"] == "answered"
        assert normalized.json()["net_days"] == 45
    for non_match in (
        "Agree",
        "Supplier",
        "Agree Supplier Ltd",
        "Agree  Supplier",
    ):
        non_match_response = ask_answer(
            server, operations, supplier=non_match
        )
        assert non_match_response.status == 200
        assert non_match_response.json()["status"] == "insufficient_evidence"

    case_insensitive_question = ask_answer(
        server,
        operations,
        supplier="Agree Supplier",
        question="  wHaT aRe ThE pAyMeNt TeRmS?  ",
    )
    assert case_insensitive_question.status == 200
    assert case_insensitive_question.json()["status"] == "answered"

    sentinel = "ACCEPTANCE-SENSITIVE-SENTINEL"
    invalid_requests = [
        post_answer(
            server,
            operations,
            {
                "supplier": "Agree Supplier",
                "question": f"{SUPPORTED_QUESTION} {sentinel}",
            },
        ),
        post_answer(
            server, operations, answer_payload(supplier="   ")
        ),
        post_answer(
            server,
            operations,
            {
                "supplier": "Agree Supplier",
                "question": SUPPORTED_QUESTION,
                "company_id": sentinel,
            },
        ),
        post_answer(
            server,
            operations,
            {
                "supplier": "Agree Supplier",
                "question": SUPPORTED_QUESTION,
                "role": "finance",
            },
        ),
        post_answer(
            server,
            operations,
            {"supplier": 123, "question": SUPPORTED_QUESTION},
        ),
        post_answer(server, operations, ["not", "an", "object"]),
        post_answer(
            server,
            operations,
            None,
            raw_body=b'{"supplier": "Agree Supplier"',
        ),
    ]
    for response in invalid_requests:
        assert response.status == 422
        body = response.json()
        assert set(body) == {"detail"}
        assert isinstance(body["detail"], list) and body["detail"]
        for error in body["detail"]:
            assert set(error) == {"type", "loc", "msg"}
        assert "errors.pydantic.dev" not in response.text
        assert sentinel not in response.text
        assert "postgresql" not in response.text.lower()
        assert "Agree Supplier" not in response.text

    assert_database_integrity(server.engine)


def test_acceptance_evidence_extraction_exact_line_rules(
    acceptance_live_server: LiveServer,
) -> None:
    server = acceptance_live_server
    company = provision_company(
        server, "Acceptance Company A", "acceptance-company-a"
    )
    feed = company.api_key("feed")
    operations = company.api_key("reader", "operations")

    cases: list[tuple[str, str, str, int | None, list[str]]] = [
        (
            "exact",
            "Payment terms: net 30 days.",
            "answered",
            30,
            ["Payment terms: net 30 days."],
        ),
        (
            "leading",
            "  Payment terms: net 30 days.",
            "answered",
            30,
            ["Payment terms: net 30 days."],
        ),
        (
            "trailing",
            "Payment terms: net 45 days.   ",
            "answered",
            45,
            ["Payment terms: net 45 days."],
        ),
        (
            "both",
            "   Payment terms: net 60 days.   ",
            "answered",
            60,
            ["Payment terms: net 60 days."],
        ),
        (
            "inner-line-whitespace",
            "Intro line.\n\t  Payment terms: net 25 days.   \nOutro line.",
            "answered",
            25,
            ["Payment terms: net 25 days."],
        ),
        (
            "multiple-identical",
            "Payment terms: net 20 days.\n  Payment terms: net 20 days.  ",
            "answered",
            20,
            [
                "Payment terms: net 20 days.",
                "Payment terms: net 20 days.",
            ],
        ),
        (
            "max-int32",
            "Payment terms: net 2147483647 days.",
            "answered",
            2147483647,
            ["Payment terms: net 2147483647 days."],
        ),
        (
            "wrong-capitalization",
            "payment terms: net 30 days.",
            "insufficient_evidence",
            None,
            [],
        ),
        (
            "missing-period",
            "Payment terms: net 30 days",
            "insufficient_evidence",
            None,
            [],
        ),
        (
            "zero",
            "Payment terms: net 0 days.",
            "insufficient_evidence",
            None,
            [],
        ),
        (
            "negative",
            "Payment terms: net -30 days.",
            "insufficient_evidence",
            None,
            [],
        ),
        (
            "decimal",
            "Payment terms: net 30.5 days.",
            "insufficient_evidence",
            None,
            [],
        ),
        (
            "words",
            "Payment terms: net thirty days.",
            "insufficient_evidence",
            None,
            [],
        ),
        (
            "leading-zero",
            "Payment terms: net 030 days.",
            "insufficient_evidence",
            None,
            [],
        ),
        (
            "double-space",
            "Payment terms:  net 30 days.",
            "insufficient_evidence",
            None,
            [],
        ),
        (
            "additional-prefix",
            "Note: Payment terms: net 30 days.",
            "insufficient_evidence",
            None,
            [],
        ),
        (
            "additional-suffix",
            "Payment terms: net 30 days. Please pay promptly.",
            "insufficient_evidence",
            None,
            [],
        ),
        (
            "missing-days-word",
            "Payment terms: net 30.",
            "insufficient_evidence",
            None,
            [],
        ),
        (
            "plural-days",
            "Payment terms: net 30 dayss.",
            "insufficient_evidence",
            None,
            [],
        ),
        (
            "overflow-int32",
            "Payment terms: net 2147483648 days.",
            "insufficient_evidence",
            None,
            [],
        ),
        (
            "mixed-valid-and-invalid",
            "Payment terms: net 0 days.\n"
            "Payment terms: net 35 days.\n"
            "Payment terms: net 45 days",
            "answered",
            35,
            ["Payment terms: net 35 days."],
        ),
        (
            "intra-document-conflict",
            "Payment terms: net 30 days.\nPayment terms: net 45 days.",
            "conflicting_evidence",
            None,
            [
                "Payment terms: net 30 days.",
                "Payment terms: net 45 days.",
            ],
        ),
    ]

    for index, (
        case_name,
        excerpt,
        expected_status,
        expected_net_days,
        expected_evidence,
    ) in enumerate(cases):
        supplier = f"Extract Supplier {index}"
        document_id = f"DOC-EX-{index:02d}"
        event_response = post_event(
            server,
            feed,
            upsert_payload(
                event_id=f"evt-ex-{index:02d}",
                document_id=document_id,
                supplier=supplier,
                visibility="operations",
                excerpt=excerpt,
            ),
        )
        assert event_response.status == 200, case_name
        assert event_response.json()["status"] == "applied", case_name

        response = ask_answer(server, operations, supplier=supplier)
        assert response.status == 200, case_name
        body = response.json()
        assert_answer_shape(body)
        assert body["status"] == expected_status, case_name
        assert body["net_days"] == expected_net_days, case_name
        assert body["citations"] == [
            citation(document_id, 1, evidence, supplier)
            for evidence in expected_evidence
        ], case_name

    assert_database_integrity(server.engine)


def test_acceptance_company_isolation_shared_ids_and_request_tampering(
    acceptance_live_server: LiveServer,
) -> None:
    server = acceptance_live_server
    company_a = provision_company(
        server, "Acceptance Company A", "acceptance-company-a"
    )
    company_b = provision_company(
        server, "Acceptance Company B", "acceptance-company-b"
    )
    feed_a = company_a.api_key("feed")
    feed_b = company_b.api_key("feed")
    operations_a = company_a.api_key("reader", "operations")
    finance_a = company_a.api_key("reader", "finance")
    operations_b = company_b.api_key("reader", "operations")
    finance_b = company_b.api_key("reader", "finance")

    for company, feed, shared_excerpt, finance_excerpt in (
        (
            company_a,
            feed_a,
            "Payment terms: net 30 days.",
            "Payment terms: net 45 days.",
        ),
        (
            company_b,
            feed_b,
            "Payment terms: net 60 days.",
            "Payment terms: net 75 days.",
        ),
    ):
        shared = post_event(
            server,
            feed,
            upsert_payload(
                event_id="shared-event",
                document_id="SHARED-DOC",
                revision=1,
                supplier="Kite Bearings",
                visibility="operations",
                excerpt=shared_excerpt,
            ),
        )
        assert shared.status == 200
        assert shared.json()["status"] == "applied"
        finance_event = post_event(
            server,
            feed,
            upsert_payload(
                event_id="shared-finance-event",
                document_id=f"FIN-{company.slug}",
                revision=1,
                supplier="Kite Bearings",
                visibility="finance",
                excerpt=finance_excerpt,
            ),
        )
        assert finance_event.status == 200
        assert finance_event.json()["status"] == "applied"

    b_only = post_event(
        server,
        feed_b,
        upsert_payload(
            event_id="evt-b-only",
            document_id="DOC-B-ONLY",
            revision=1,
            supplier="B Only Supplier",
            visibility="operations",
            excerpt="Payment terms: net 15 days.",
        ),
    )
    assert b_only.status == 200
    assert b_only.json()["status"] == "applied"

    doc_a_shared = fetch_document(
        server.engine, company_a.company_id, "SHARED-DOC"
    )
    doc_b_shared = fetch_document(
        server.engine, company_b.company_id, "SHARED-DOC"
    )
    assert doc_a_shared is not None and doc_b_shared is not None
    assert doc_a_shared["id"] != doc_b_shared["id"]
    assert str(doc_a_shared["company_id"]) == company_a.company_id
    assert str(doc_b_shared["company_id"]) == company_b.company_id
    assert doc_a_shared["revisions"][0]["supplier"] == "Kite Bearings"
    assert doc_b_shared["revisions"][0]["supplier"] == "Kite Bearings"
    with server.engine.connect() as connection:
        from sqlalchemy import text

        assert int(
            connection.execute(
                text(
                    "SELECT count(*) FROM documents "
                    "WHERE external_document_id = 'SHARED-DOC'"
                )
            ).scalar_one()
        ) == 2
        assert int(
            connection.execute(
                text(
                    "SELECT count(*) FROM ingestion_events "
                    "WHERE event_id = 'shared-event'"
                )
            ).scalar_one()
        ) == 2

    tampered_query = (
        f"/answers?company_id={company_b.company_id}&role=finance"
    )
    a_ops = ask_answer(
        server,
        operations_a,
        supplier="Kite Bearings",
        path=tampered_query,
    )
    assert a_ops.status == 200
    assert a_ops.json() == {
        "status": "answered",
        "net_days": 30,
        "citations": [
            citation(
                "SHARED-DOC",
                1,
                "Payment terms: net 30 days.",
                "Kite Bearings",
            )
        ],
    }
    assert str(doc_b_shared["id"]) not in a_ops.text
    assert "net 60 days" not in a_ops.text
    assert "net 45 days" not in a_ops.text

    a_finance = ask_answer(server, finance_a, supplier="Kite Bearings")
    assert a_finance.status == 200
    assert a_finance.json() == {
        "status": "conflicting_evidence",
        "net_days": None,
        "citations": [
            citation(
                "FIN-acceptance-company-a",
                1,
                "Payment terms: net 45 days.",
                "Kite Bearings",
            ),
            citation(
                "SHARED-DOC",
                1,
                "Payment terms: net 30 days.",
                "Kite Bearings",
            ),
        ],
    }

    b_ops = ask_answer(
        server,
        operations_b,
        supplier="Kite Bearings",
        path=tampered_query,
    )
    assert b_ops.status == 200
    assert b_ops.json() == {
        "status": "answered",
        "net_days": 60,
        "citations": [
            citation(
                "SHARED-DOC",
                1,
                "Payment terms: net 60 days.",
                "Kite Bearings",
            )
        ],
    }
    assert str(doc_a_shared["id"]) not in b_ops.text

    b_finance = ask_answer(server, finance_b, supplier="Kite Bearings")
    assert b_finance.status == 200
    assert b_finance.json() == {
        "status": "conflicting_evidence",
        "net_days": None,
        "citations": [
            citation(
                "FIN-acceptance-company-b",
                1,
                "Payment terms: net 75 days.",
                "Kite Bearings",
            ),
            citation(
                "SHARED-DOC",
                1,
                "Payment terms: net 60 days.",
                "Kite Bearings",
            ),
        ],
    }

    b_only_answer = ask_answer(
        server, operations_b, supplier="B Only Supplier"
    )
    assert b_only_answer.status == 200
    assert b_only_answer.json()["net_days"] == 15
    a_cross = ask_answer(
        server, operations_a, supplier="B Only Supplier"
    )
    assert a_cross.status == 200
    assert a_cross.json() == {
        "status": "insufficient_evidence",
        "net_days": None,
        "citations": [],
    }

    tampering_payloads: list[Any] = [
        {
            "supplier": "Kite Bearings",
            "question": SUPPORTED_QUESTION,
            "company_id": company_b.company_id,
        },
        {
            "supplier": "Kite Bearings",
            "question": SUPPORTED_QUESTION,
            "role": "finance",
        },
    ]
    for payload in tampering_payloads:
        response = post_answer(server, operations_a, payload)
        assert response.status == 422
        assert company_b.company_id not in response.text
        assert "net 60 days" not in response.text
        assert "net 75 days" not in response.text

    assert_database_integrity(server.engine)
