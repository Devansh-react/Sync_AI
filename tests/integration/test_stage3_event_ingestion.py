"""Stage 3 end-to-end event ingestion tests against real PostgreSQL."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import insert, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.core.security import utc_now
from app.db.models import ApiCredential, DocumentRevision, Identity
from tests.fixtures.stage2 import (
    identity_credential_map,
    provision_test_company,
)
from tests.fixtures.stage3 import (
    Stage3Context,
    count_documents,
    count_events,
    count_revisions,
    document_snapshot,
    event_snapshot,
    event_snapshots,
    inject_failure,
    post_event,
    stage3_context,
    upsert_payload,
    withdraw_payload,
)

GENERIC_AUTH_FAILURE = {"detail": "Authentication failed."}


def feed_key(context: Stage3Context) -> str:
    return identity_credential_map(context.company)[("feed", None)][1].api_key


def credential_map(context: Stage3Context):
    return identity_credential_map(context.company)


def without(payload: dict[str, Any], key: str) -> dict[str, Any]:
    return {name: value for name, value in payload.items() if name != key}


def test_upsert_creates_document_revision_pointer_and_applied_event(
    stage3_context: Stage3Context,
    session_factory: sessionmaker[Session],
) -> None:
    context = stage3_context
    payload = upsert_payload(
        event_id="evt-upsert-1",
        document_id="doc-101",
        revision=2,
        excerpt="Payment terms: net 45 days.",
    )

    response = post_event(context.client, feed_key(context), payload)

    assert response.status_code == 200
    assert response.json() == {
        "event_id": "evt-upsert-1",
        "document_id": "doc-101",
        "revision": 2,
        "status": "applied",
    }
    snapshot = document_snapshot(
        session_factory, context.company.company_id, "doc-101"
    )
    assert snapshot is not None
    assert snapshot.latest_revision == 2
    assert snapshot.latest_revision_id == snapshot.revisions[0].id
    assert len(snapshot.revisions) == 1
    revision = snapshot.revisions[0]
    assert (
        revision.revision,
        revision.operation,
        revision.supplier,
        revision.visibility,
        revision.excerpt,
    ) == (
        2,
        "upsert",
        "Kite Bearings",
        "finance",
        "Payment terms: net 45 days.",
    )

    events = event_snapshots(session_factory, context.company.company_id)
    assert len(events) == 1
    assert events[0].status == "applied"
    assert events[0].document_id == snapshot.document_id
    assert events[0].payload == {
        "event_id": "evt-upsert-1",
        "document_id": "doc-101",
        "revision": 2,
        "operation": "upsert",
        "supplier": "Kite Bearings",
        "visibility": "finance",
        "excerpt": "Payment terms: net 45 days.",
    }


def test_higher_revision_replaces_current_while_history_remains(
    stage3_context: Stage3Context,
    session_factory: sessionmaker[Session],
) -> None:
    context = stage3_context
    key = feed_key(context)
    first = upsert_payload(
        event_id="evt-1",
        document_id="doc-higher",
        revision=1,
        excerpt="Net 30.",
    )
    second = upsert_payload(
        event_id="evt-2",
        document_id="doc-higher",
        revision=2,
        excerpt="Net 45.",
    )

    assert post_event(context.client, key, first).status_code == 200
    response = post_event(context.client, key, second)

    assert response.status_code == 200
    assert response.json()["status"] == "applied"
    snapshot = document_snapshot(
        session_factory, context.company.company_id, "doc-higher"
    )
    assert snapshot is not None
    assert snapshot.latest_revision == 2
    assert [item.revision for item in snapshot.revisions] == [1, 2]
    assert snapshot.latest_revision_id == snapshot.revisions[1].id


def test_lower_revision_is_stale_and_stored_without_moving_pointer(
    stage3_context: Stage3Context,
    session_factory: sessionmaker[Session],
) -> None:
    context = stage3_context
    key = feed_key(context)
    assert (
        post_event(
            context.client,
            key,
            upsert_payload(
                event_id="evt-high",
                document_id="doc-stale",
                revision=2,
                excerpt="Net 45.",
            ),
        ).status_code
        == 200
    )

    response = post_event(
        context.client,
        key,
        upsert_payload(
            event_id="evt-low",
            document_id="doc-stale",
            revision=1,
            excerpt="Net 30.",
        ),
    )

    assert response.status_code == 200
    assert response.json()["status"] == "stale"
    snapshot = document_snapshot(
        session_factory, context.company.company_id, "doc-stale"
    )
    assert snapshot is not None
    assert snapshot.latest_revision == 2
    assert [item.revision for item in snapshot.revisions] == [1, 2]
    assert snapshot.latest_revision_id == snapshot.revisions[1].id
    assert event_snapshot(
        session_factory, context.company.company_id, "evt-low"
    ).status == "stale"


def test_first_revision_can_start_above_one_and_older_revision_is_stale(
    stage3_context: Stage3Context,
    session_factory: sessionmaker[Session],
) -> None:
    context = stage3_context
    key = feed_key(context)
    first = post_event(
        context.client,
        key,
        upsert_payload(
            event_id="evt-first",
            document_id="doc-start-high",
            revision=5,
            excerpt="Net 60.",
        ),
    )
    older = post_event(
        context.client,
        key,
        upsert_payload(
            event_id="evt-older",
            document_id="doc-start-high",
            revision=4,
            excerpt="Net 30.",
        ),
    )

    assert first.status_code == 200
    assert first.json()["status"] == "applied"
    assert older.status_code == 200
    assert older.json()["status"] == "stale"
    snapshot = document_snapshot(
        session_factory, context.company.company_id, "doc-start-high"
    )
    assert snapshot is not None
    assert snapshot.latest_revision == 5
    assert [item.revision for item in snapshot.revisions] == [4, 5]
    assert snapshot.latest_revision_id == snapshot.revisions[1].id


def test_withdrawal_creates_tombstone_and_higher_upsert_restores(
    stage3_context: Stage3Context,
    session_factory: sessionmaker[Session],
) -> None:
    context = stage3_context
    key = feed_key(context)
    document = "doc-withdraw"
    assert (
        post_event(
            context.client,
            key,
            upsert_payload(
                event_id="evt-1", document_id=document, revision=1
            ),
        ).status_code
        == 200
    )

    withdrawal = post_event(
        context.client,
        key,
        withdraw_payload(event_id="evt-2", document_id=document, revision=2),
    )
    assert withdrawal.status_code == 200
    assert withdrawal.json()["status"] == "applied"

    tombstone = document_snapshot(
        session_factory, context.company.company_id, document
    )
    assert tombstone is not None
    assert tombstone.latest_revision == 2
    assert len(tombstone.revisions) == 2
    current = tombstone.revisions[-1]
    assert (
        current.revision,
        current.operation,
        current.supplier,
        current.visibility,
        current.excerpt,
    ) == (2, "withdraw", None, None, None)
    assert tombstone.latest_revision_id == current.id

    restore = post_event(
        context.client,
        key,
        upsert_payload(
            event_id="evt-3",
            document_id=document,
            revision=3,
            excerpt="Restored net 45.",
        ),
    )
    assert restore.status_code == 200
    assert restore.json()["status"] == "applied"

    restored = document_snapshot(
        session_factory, context.company.company_id, document
    )
    assert restored is not None
    assert restored.document_id == tombstone.document_id
    assert restored.latest_revision == 3
    assert [item.revision for item in restored.revisions] == [1, 2, 3]
    assert restored.revisions[-1].operation == "upsert"
    assert restored.revisions[1].operation == "withdraw"
    assert restored.revisions[1].excerpt is None
    assert restored.latest_revision_id == restored.revisions[-1].id


def test_stale_upsert_after_withdrawal_does_not_restore(
    stage3_context: Stage3Context,
    session_factory: sessionmaker[Session],
) -> None:
    context = stage3_context
    key = feed_key(context)
    document = "doc-stale-withdraw"
    for payload in (
        upsert_payload(event_id="evt-1", document_id=document, revision=1),
        withdraw_payload(event_id="evt-5", document_id=document, revision=5),
    ):
        assert post_event(context.client, key, payload).status_code == 200

    response = post_event(
        context.client,
        key,
        upsert_payload(
            event_id="evt-4",
            document_id=document,
            revision=4,
            excerpt="Stale restore attempt.",
        ),
    )

    assert response.status_code == 200
    assert response.json()["status"] == "stale"
    snapshot = document_snapshot(
        session_factory, context.company.company_id, document
    )
    assert snapshot is not None
    assert snapshot.latest_revision == 5
    assert snapshot.revisions[-1].operation == "withdraw"
    assert snapshot.revisions[-1].supplier is None
    assert [item.revision for item in snapshot.revisions] == [1, 4, 5]
    assert snapshot.revisions[1].operation == "upsert"
    assert snapshot.latest_revision_id == snapshot.revisions[-1].id


def test_same_event_and_payload_returns_retry_without_new_revision(
    stage3_context: Stage3Context,
    session_factory: sessionmaker[Session],
) -> None:
    context = stage3_context
    key = feed_key(context)
    payload = upsert_payload(
        event_id="evt-retry",
        document_id="doc-retry",
        revision=2,
        excerpt="Payment terms: net 45 days.",
    )
    first = post_event(context.client, key, payload)
    assert first.status_code == 200
    assert first.json()["status"] == "applied"

    reordered = dict(reversed(list(payload.items())))
    retry = post_event(context.client, key, reordered)

    assert retry.status_code == 200
    assert retry.json() == {
        "event_id": "evt-retry",
        "document_id": "doc-retry",
        "revision": 2,
        "status": "retry",
    }
    assert count_documents(session_factory) == 1
    assert count_revisions(session_factory) == 1
    assert count_events(session_factory) == 1
    stored = event_snapshot(
        session_factory, context.company.company_id, "evt-retry"
    )
    assert stored is not None
    assert stored.status == "applied"
    assert stored.payload == payload


def test_retry_normalizes_omitted_and_explicit_null_withdrawal_fields(
    stage3_context: Stage3Context,
    session_factory: sessionmaker[Session],
) -> None:
    context = stage3_context
    key = feed_key(context)
    document = "doc-withdraw-retry"
    assert (
        post_event(
            context.client,
            key,
            upsert_payload(
                event_id="evt-1", document_id=document, revision=1
            ),
        ).status_code
        == 200
    )
    omitted = withdraw_payload(
        event_id="evt-withdraw", document_id=document, revision=2
    )
    applied = post_event(context.client, key, omitted)
    assert applied.status_code == 200
    assert applied.json()["status"] == "applied"

    explicit_null = {
        "excerpt": None,
        "visibility": None,
        "supplier": None,
        **omitted,
    }
    retry = post_event(context.client, key, explicit_null)
    assert retry.status_code == 200
    assert retry.json() == {
        "event_id": "evt-withdraw",
        "document_id": document,
        "revision": 2,
        "status": "retry",
    }
    stored = event_snapshot(
        session_factory, context.company.company_id, "evt-withdraw"
    )
    assert stored is not None
    assert stored.payload == {
        "event_id": "evt-withdraw",
        "document_id": document,
        "revision": 2,
        "operation": "withdraw",
        "supplier": None,
        "visibility": None,
        "excerpt": None,
    }
    snapshot = document_snapshot(
        session_factory, context.company.company_id, document
    )
    assert snapshot is not None
    assert snapshot.latest_revision == 2
    assert [item.revision for item in snapshot.revisions] == [1, 2]
    assert len(event_snapshots(session_factory, context.company.company_id)) == 2


def test_stale_withdrawal_is_stored_as_stale_without_moving_pointer(
    stage3_context: Stage3Context,
    session_factory: sessionmaker[Session],
) -> None:
    context = stage3_context
    key = feed_key(context)
    document = "doc-stale-withdraw"
    assert (
        post_event(
            context.client,
            key,
            upsert_payload(
                event_id="evt-5",
                document_id=document,
                revision=5,
                excerpt="Current terms.",
            ),
        ).status_code
        == 200
    )

    response = post_event(
        context.client,
        key,
        withdraw_payload(event_id="evt-3-withdraw", document_id=document, revision=3),
    )

    assert response.status_code == 200
    assert response.json()["status"] == "stale"
    snapshot = document_snapshot(
        session_factory, context.company.company_id, document
    )
    assert snapshot is not None
    assert snapshot.latest_revision == 5
    assert [item.revision for item in snapshot.revisions] == [3, 5]
    assert snapshot.revisions[0].operation == "withdraw"
    assert snapshot.revisions[0].supplier is None
    assert snapshot.latest_revision_id == snapshot.revisions[1].id
    assert event_snapshot(
        session_factory, context.company.company_id, "evt-3-withdraw"
    ).status == "stale"


def test_conflicting_revision_existing_row_reports_safe_409(
    stage3_context: Stage3Context,
    session_factory: sessionmaker[Session],
) -> None:
    context = stage3_context
    key = feed_key(context)
    document = "doc-revision-409"
    original = upsert_payload(
        event_id="evt-1", document_id=document, revision=1
    )
    assert post_event(context.client, key, original).status_code == 200

    response = post_event(
        context.client,
        key,
        {
            **original,
            "event_id": "evt-2",
            "excerpt": "Different secret payment terms.",
        },
    )

    assert response.status_code == 409
    assert response.json() == {
        "detail": "Revision 1 conflicts with an existing revision."
    }
    assert "Different secret payment terms." not in response.text
    assert "postgresql" not in response.text.lower()
    assert "SELECT" not in response.text


def test_retry_reports_original_stale_and_duplicate_revision_outcomes(
    stage3_context: Stage3Context,
    session_factory: sessionmaker[Session],
) -> None:
    context = stage3_context
    key = feed_key(context)
    document = "doc-retry-outcomes"
    for payload in (
        upsert_payload(
            event_id="evt-3", document_id=document, revision=3, excerpt="Net 30."
        ),
        upsert_payload(
            event_id="evt-5", document_id=document, revision=5, excerpt="Net 45."
        ),
    ):
        assert post_event(context.client, key, payload).status_code == 200

    stale_payload = upsert_payload(
        event_id="evt-stale",
        document_id=document,
        revision=4,
        excerpt="Net 10.",
    )
    stale_response = post_event(context.client, key, stale_payload)
    assert stale_response.status_code == 200
    assert stale_response.json()["status"] == "stale"
    stale_retry = post_event(context.client, key, stale_payload)
    assert stale_retry.status_code == 200
    assert stale_retry.json() == {
        "event_id": "evt-stale",
        "document_id": document,
        "revision": 4,
        "status": "retry",
    }
    assert event_snapshot(
        session_factory, context.company.company_id, "evt-stale"
    ).status == "stale"

    duplicate_payload = upsert_payload(
        event_id="evt-duplicate",
        document_id=document,
        revision=5,
        excerpt="Net 45.",
    )
    duplicate_response = post_event(context.client, key, duplicate_payload)
    assert duplicate_response.status_code == 200
    assert duplicate_response.json()["status"] == "duplicate_revision"
    duplicate_retry = post_event(context.client, key, duplicate_payload)
    assert duplicate_retry.status_code == 200
    assert duplicate_retry.json() == {
        "event_id": "evt-duplicate",
        "document_id": document,
        "revision": 5,
        "status": "retry",
    }
    assert event_snapshot(
        session_factory, context.company.company_id, "evt-duplicate"
    ).status == "duplicate_revision"

    assert [item.revision for item in (
        document_snapshot(
            session_factory, context.company.company_id, document
        ).revisions
    )] == [3, 4, 5]


def test_same_event_different_payload_returns_409_and_keeps_original(
    stage3_context: Stage3Context,
    session_factory: sessionmaker[Session],
) -> None:
    context = stage3_context
    key = feed_key(context)
    original = upsert_payload(
        event_id="evt-conflict",
        document_id="doc-event-conflict",
        revision=1,
        excerpt="Payment terms: net 30 days.",
    )
    assert post_event(context.client, key, original).status_code == 200

    changed = {**original, "excerpt": "Payment terms: net 60 days."}
    response = post_event(context.client, key, changed)

    assert response.status_code == 409
    assert "Payment terms: net 60 days." not in response.text
    stored_events = event_snapshots(session_factory, context.company.company_id)
    assert len(stored_events) == 1
    assert stored_events[0].payload["excerpt"] == "Payment terms: net 30 days."
    snapshot = document_snapshot(
        session_factory, context.company.company_id, "doc-event-conflict"
    )
    assert snapshot is not None
    assert len(snapshot.revisions) == 1
    assert snapshot.revisions[0].excerpt == "Payment terms: net 30 days."


def test_event_ids_are_scoped_by_company(
    stage3_context: Stage3Context,
    session_factory: sessionmaker[Session],
) -> None:
    context = stage3_context
    other = provision_test_company(
        session_factory,
        context.settings,
        name="Birch Holdings",
        slug="birch-holdings",
    )
    other_key = identity_credential_map(other)[("feed", None)][1].api_key

    alder_payload = upsert_payload(
        event_id="evt-shared",
        document_id="doc-shared",
        revision=1,
        supplier="Alder Supplier",
        excerpt="Alder terms.",
    )
    birch_payload = upsert_payload(
        event_id="evt-shared",
        document_id="doc-shared",
        revision=1,
        supplier="Birch Supplier",
        excerpt="Birch terms.",
    )

    alder_response = post_event(
        context.client, feed_key(context), alder_payload
    )
    birch_response = post_event(context.client, other_key, birch_payload)

    assert alder_response.status_code == 200
    assert birch_response.status_code == 200
    assert alder_response.json()["status"] == "applied"
    assert birch_response.json()["status"] == "applied"
    alder_snapshot = document_snapshot(
        session_factory, context.company.company_id, "doc-shared"
    )
    birch_snapshot = document_snapshot(
        session_factory, other.company_id, "doc-shared"
    )
    assert alder_snapshot is not None
    assert birch_snapshot is not None
    assert alder_snapshot.document_id != birch_snapshot.document_id
    assert alder_snapshot.revisions[0].supplier == "Alder Supplier"
    assert birch_snapshot.revisions[0].supplier == "Birch Supplier"
    assert count_documents(session_factory) == 2
    assert len(event_snapshots(session_factory, context.company.company_id)) == 1
    assert len(event_snapshots(session_factory, other.company_id)) == 1


def test_identical_existing_revision_returns_duplicate_revision(
    stage3_context: Stage3Context,
    session_factory: sessionmaker[Session],
) -> None:
    context = stage3_context
    key = feed_key(context)
    document = "doc-duplicate"
    payload = upsert_payload(
        event_id="evt-original",
        document_id=document,
        revision=3,
        excerpt="Payment terms: net 45 days.",
    )
    assert post_event(context.client, key, payload).status_code == 200

    duplicate = post_event(
        context.client,
        key,
        {**payload, "event_id": "evt-duplicate"},
    )

    assert duplicate.status_code == 200
    assert duplicate.json() == {
        "event_id": "evt-duplicate",
        "document_id": document,
        "revision": 3,
        "status": "duplicate_revision",
    }
    snapshot = document_snapshot(
        session_factory, context.company.company_id, document
    )
    assert snapshot is not None
    assert snapshot.latest_revision == 3
    assert len(snapshot.revisions) == 1
    events = event_snapshots(session_factory, context.company.company_id)
    assert sorted(item.status for item in events) == [
        "applied",
        "duplicate_revision",
    ]


def test_duplicate_existing_revision_does_not_move_pointer(
    stage3_context: Stage3Context,
    session_factory: sessionmaker[Session],
) -> None:
    context = stage3_context
    key = feed_key(context)
    document = "doc-duplicate-old"
    for payload in (
        upsert_payload(
            event_id="evt-1", document_id=document, revision=1, excerpt="Net 30."
        ),
        upsert_payload(
            event_id="evt-3", document_id=document, revision=3, excerpt="Net 45."
        ),
    ):
        assert post_event(context.client, key, payload).status_code == 200

    duplicate = post_event(
        context.client,
        key,
        upsert_payload(
            event_id="evt-1-again",
            document_id=document,
            revision=1,
            excerpt="Net 30.",
        ),
    )

    assert duplicate.status_code == 200
    assert duplicate.json()["status"] == "duplicate_revision"
    snapshot = document_snapshot(
        session_factory, context.company.company_id, document
    )
    assert snapshot is not None
    assert snapshot.latest_revision == 3
    assert [item.revision for item in snapshot.revisions] == [1, 3]
    assert snapshot.latest_revision_id == snapshot.revisions[1].id


def test_revision_conflict_is_checked_before_stale_classification(
    stage3_context: Stage3Context,
    session_factory: sessionmaker[Session],
) -> None:
    context = stage3_context
    key = feed_key(context)
    document = "doc-conflict-before-stale"
    for payload in (
        upsert_payload(
            event_id="evt-3",
            document_id=document,
            revision=3,
            excerpt="Payment terms: net 30 days.",
        ),
        upsert_payload(
            event_id="evt-5",
            document_id=document,
            revision=5,
            excerpt="Payment terms: net 45 days.",
        ),
    ):
        assert post_event(context.client, key, payload).status_code == 200

    conflicting = post_event(
        context.client,
        key,
        upsert_payload(
            event_id="evt-conflicting-stale",
            document_id=document,
            revision=3,
            excerpt="Payment terms: net 60 days.",
        ),
    )

    assert conflicting.status_code == 409
    snapshot = document_snapshot(
        session_factory, context.company.company_id, document
    )
    assert snapshot is not None
    assert snapshot.latest_revision == 5
    revision_three = next(
        item for item in snapshot.revisions if item.revision == 3
    )
    assert revision_three.excerpt == "Payment terms: net 30 days."
    assert [item.revision for item in snapshot.revisions] == [3, 5]
    assert event_snapshot(
        session_factory, context.company.company_id, "evt-conflicting-stale"
    ) is None


def test_conflicting_revision_rolls_back_event_and_does_not_overwrite(
    stage3_context: Stage3Context,
    session_factory: sessionmaker[Session],
) -> None:
    context = stage3_context
    key = feed_key(context)
    document = "doc-revision-conflict"
    original = upsert_payload(
        event_id="evt-original",
        document_id=document,
        revision=1,
        excerpt="Payment terms: net 30 days.",
    )
    assert post_event(context.client, key, original).status_code == 200

    response = post_event(
        context.client,
        key,
        {**original, "event_id": "evt-conflict", "excerpt": "Net 60 days."},
    )

    assert response.status_code == 409
    assert "Net 60 days." not in response.text
    snapshot = document_snapshot(
        session_factory, context.company.company_id, document
    )
    assert snapshot is not None
    assert snapshot.latest_revision == 1
    assert len(snapshot.revisions) == 1
    assert snapshot.revisions[0].excerpt == "Payment terms: net 30 days."
    assert count_events(session_factory) == 1
    assert event_snapshot(
        session_factory, context.company.company_id, "evt-conflict"
    ) is None


def test_conflicting_revision_cannot_overwrite_withdraw_or_upsert(
    stage3_context: Stage3Context,
    session_factory: sessionmaker[Session],
) -> None:
    context = stage3_context
    key = feed_key(context)
    document = "doc-operation-conflict"
    assert (
        post_event(
            context.client,
            key,
            withdraw_payload(event_id="evt-w", document_id=document, revision=1),
        ).status_code
        == 200
    )

    response = post_event(
        context.client,
        key,
        upsert_payload(event_id="evt-u", document_id=document, revision=1),
    )

    assert response.status_code == 409
    snapshot = document_snapshot(
        session_factory, context.company.company_id, document
    )
    assert snapshot is not None
    assert snapshot.revisions[0].operation == "withdraw"
    assert count_events(session_factory) == 1


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param(upsert_payload(revision=0), id="zero-revision"),
        pytest.param(upsert_payload(revision=-1), id="negative-revision"),
        pytest.param(upsert_payload(revision=True), id="bool-revision"),
        pytest.param(upsert_payload(revision="1"), id="string-revision"),
        pytest.param(upsert_payload(event_id=""), id="empty-event-id"),
        pytest.param(upsert_payload(document_id="   "), id="blank-document-id"),
        pytest.param(
            without(upsert_payload(), "excerpt"), id="upsert-missing-excerpt"
        ),
        pytest.param(
            {**upsert_payload(), "visibility": "public"}, id="bad-visibility"
        ),
        pytest.param(
            {**upsert_payload(), "company_id": str(uuid4())},
            id="company-id-in-body",
        ),
        pytest.param(
            {**upsert_payload(), "unexpected": "field"}, id="extra-field"
        ),
        pytest.param(
            withdraw_payload(supplier="Kite Bearings"),
            id="withdraw-with-supplier",
        ),
        pytest.param(
            withdraw_payload(excerpt="Payment terms."),
            id="withdraw-with-excerpt",
        ),
        pytest.param(
            {**withdraw_payload(), "operation": "delete"},
            id="unknown-operation",
        ),
    ],
)
def test_invalid_requests_return_422_and_write_nothing(
    stage3_context: Stage3Context,
    session_factory: sessionmaker[Session],
    payload: dict[str, Any],
) -> None:
    context = stage3_context
    response = post_event(context.client, feed_key(context), payload)

    assert response.status_code == 422
    detail = response.json()["detail"]
    assert isinstance(detail, list) and detail
    for error in detail:
        assert set(error) == {"type", "loc", "msg"}
    assert "errors.pydantic.dev" not in response.text
    assert "postgresql" not in response.text.lower()
    assert count_documents(session_factory) == 0
    assert count_revisions(session_factory) == 0
    assert count_events(session_factory) == 0


def test_reader_identities_are_forbidden_from_ingesting(
    stage3_context: Stage3Context,
    session_factory: sessionmaker[Session],
) -> None:
    context = stage3_context
    credentials = credential_map(context)
    for key in (
        credentials[("reader", "operations")][1].api_key,
        credentials[("reader", "finance")][1].api_key,
    ):
        response = post_event(
            context.client,
            key,
            upsert_payload(event_id=f"evt-{uuid4().hex}"),
        )
        assert response.status_code == 403
        assert response.json() == {"detail": "Insufficient permissions."}

    assert count_documents(session_factory) == 0
    assert count_revisions(session_factory) == 0
    assert count_events(session_factory) == 0


def test_missing_invalid_and_malformed_credentials_return_generic_401(
    stage3_context: Stage3Context,
    session_factory: sessionmaker[Session],
) -> None:
    context = stage3_context
    payload = upsert_payload(event_id="evt-auth-fail")
    feed = credential_map(context)[("feed", None)][1]
    wrong_secret = feed.api_key[:-1] + (
        "A" if feed.api_key[-1] != "A" else "B"
    )
    unknown = f"synq_{uuid4()}.{'A' * 43}"

    responses = [
        context.client.post("/events", json=payload),
        post_event(context.client, wrong_secret, payload),
        post_event(context.client, unknown, payload),
        post_event(context.client, "not-a-key", payload),
    ]

    for response in responses:
        assert response.status_code == 401
        assert response.json() == GENERIC_AUTH_FAILURE
        assert response.headers["www-authenticate"] == "Bearer"
        for secret in (feed.api_key, wrong_secret, unknown):
            assert secret not in response.text
    assert count_events(session_factory) == 0


def test_revoked_expired_and_inactive_feed_credentials_are_rejected(
    stage3_context: Stage3Context,
    session_factory: sessionmaker[Session],
) -> None:
    context = stage3_context
    credentials = credential_map(context)
    feed_id, feed = credentials[("feed", None)]
    payload = upsert_payload(event_id="evt-lifecycle")

    now = utc_now()
    scenarios = [
        (ApiCredential.id == feed.credential_id, {"revoked_at": now}),
        (
            ApiCredential.id == feed.credential_id,
            {"expires_at": now - timedelta(seconds=1)},
        ),
    ]
    for condition, values in scenarios:
        with session_factory() as session, session.begin():
            session.execute(
                update(ApiCredential).where(condition).values(**values)
            )
        response = post_event(context.client, feed.api_key, payload)
        assert response.status_code == 401
        assert response.json() == GENERIC_AUTH_FAILURE

    # Restore the credential, then deactivate the identity instead.
    with session_factory() as session, session.begin():
        session.execute(
            update(ApiCredential)
            .where(ApiCredential.id == feed.credential_id)
            .values(revoked_at=None, expires_at=None)
        )
        session.execute(
            update(Identity)
            .where(Identity.id == feed_id)
            .values(is_active=False)
        )
    response = post_event(context.client, feed.api_key, payload)
    assert response.status_code == 401
    assert response.json() == GENERIC_AUTH_FAILURE
    assert count_events(session_factory) == 0


def test_same_external_document_id_is_isolated_between_companies(
    stage3_context: Stage3Context,
    session_factory: sessionmaker[Session],
) -> None:
    context = stage3_context
    other = provision_test_company(
        session_factory,
        context.settings,
        name="Birch Holdings",
        slug="birch-holdings",
    )
    alder_key = feed_key(context)
    birch_key = identity_credential_map(other)[("feed", None)][1].api_key

    alder_first = post_event(
        context.client,
        alder_key,
        upsert_payload(
            event_id="evt-alder-1",
            document_id="doc-isolated",
            revision=1,
            supplier="Alder Supplier",
            excerpt="Alder terms.",
        ),
    )
    birch_first = post_event(
        context.client,
        birch_key,
        upsert_payload(
            event_id="evt-birch-1",
            document_id="doc-isolated",
            revision=1,
            supplier="Birch Supplier",
            excerpt="Birch terms.",
        ),
    )
    assert alder_first.status_code == 200
    assert birch_first.status_code == 200

    alder_second = post_event(
        context.client,
        alder_key,
        upsert_payload(
            event_id="evt-alder-2",
            document_id="doc-isolated",
            revision=2,
            supplier="Alder Supplier",
            excerpt="Alder terms v2.",
        ),
    )
    assert alder_second.status_code == 200
    assert alder_second.json()["status"] == "applied"

    alder_snapshot = document_snapshot(
        session_factory, context.company.company_id, "doc-isolated"
    )
    birch_snapshot = document_snapshot(
        session_factory, other.company_id, "doc-isolated"
    )
    assert alder_snapshot is not None
    assert birch_snapshot is not None
    assert alder_snapshot.document_id != birch_snapshot.document_id
    assert alder_snapshot.latest_revision == 2
    assert birch_snapshot.latest_revision == 1
    assert len(birch_snapshot.revisions) == 1
    assert birch_snapshot.revisions[0].supplier == "Birch Supplier"
    assert alder_snapshot.revisions[0].supplier == "Alder Supplier"
    assert count_documents(session_factory) == 2
    assert len(event_snapshots(session_factory, other.company_id)) == 1


def test_company_id_comes_only_from_authenticated_principal(
    stage3_context: Stage3Context,
    session_factory: sessionmaker[Session],
) -> None:
    context = stage3_context
    other = provision_test_company(
        session_factory,
        context.settings,
        name="Birch Holdings",
        slug="birch-holdings",
    )
    key = feed_key(context)

    body_attempt = post_event(
        context.client,
        key,
        {
            **upsert_payload(event_id="evt-body-company"),
            "company_id": str(other.company_id),
        },
    )
    assert body_attempt.status_code == 422
    assert count_documents(session_factory) == 0
    assert count_events(session_factory) == 0

    query_attempt = post_event(
        context.client,
        key,
        upsert_payload(
            event_id="evt-query-company",
            document_id="doc-principal",
        ),
        params={"company_id": str(other.company_id)},
    )
    assert query_attempt.status_code == 200
    assert query_attempt.json()["status"] == "applied"

    own_snapshot = document_snapshot(
        session_factory, context.company.company_id, "doc-principal"
    )
    other_snapshot = document_snapshot(
        session_factory, other.company_id, "doc-principal"
    )
    assert own_snapshot is not None
    assert other_snapshot is None
    assert count_documents(session_factory) == 1
    assert len(event_snapshots(session_factory, other.company_id)) == 0


def test_unique_constraint_rejects_duplicate_revision_insertion(
    stage3_context: Stage3Context,
    session_factory: sessionmaker[Session],
) -> None:
    context = stage3_context
    assert (
        post_event(
            context.client,
            feed_key(context),
            upsert_payload(
                event_id="evt-unique",
                document_id="doc-unique",
                revision=1,
            ),
        ).status_code
        == 200
    )
    snapshot = document_snapshot(
        session_factory, context.company.company_id, "doc-unique"
    )
    assert snapshot is not None

    with pytest.raises(IntegrityError) as exc_info:
        with session_factory() as session, session.begin():
            session.execute(
                insert(DocumentRevision).values(
                    document_id=snapshot.document_id,
                    revision=1,
                    operation="upsert",
                    supplier="Other Supplier",
                    visibility="finance",
                    excerpt="Other terms.",
                )
            )

    assert exc_info.value.orig.sqlstate == "23505"


def test_openapi_document_is_generated_with_events_endpoint(
    stage3_context: Stage3Context,
) -> None:
    response = stage3_context.client.get("/openapi.json")

    assert response.status_code == 200
    schema = response.json()
    assert schema["info"]["version"] == "0.3.0"
    assert "/events" in schema["paths"]
    assert "post" in schema["paths"]["/events"]
    assert "409" in schema["paths"]["/events"]["post"]["responses"]


def test_duplicate_and_stale_outcomes_keep_updated_pointer_consistent(
    stage3_context: Stage3Context,
    session_factory: sessionmaker[Session],
) -> None:
    context = stage3_context
    key = feed_key(context)
    document = "doc-pointer-consistency"
    payloads = [
        upsert_payload(
            event_id=f"evt-{revision}",
            document_id=document,
            revision=revision,
            excerpt=f"Terms v{revision}.",
        )
        for revision in (1, 3)
    ]
    for payload in payloads:
        assert post_event(context.client, key, payload).status_code == 200

    up_to_date_duplicate = post_event(
        context.client,
        key,
        {**payloads[-1], "event_id": "evt-dup-current"},
    )
    stale = post_event(
        context.client,
        key,
        upsert_payload(
            event_id="evt-stale-new",
            document_id=document,
            revision=2,
            excerpt="Changed stale terms.",
        ),
    )

    assert up_to_date_duplicate.status_code == 200
    assert up_to_date_duplicate.json()["status"] == "duplicate_revision"
    assert stale.status_code == 200
    assert stale.json()["status"] == "stale"
    snapshot = document_snapshot(
        session_factory, context.company.company_id, document
    )
    assert snapshot is not None
    assert snapshot.latest_revision == 3
    assert snapshot.latest_revision_id == snapshot.revisions[2].id
    assert [item.revision for item in snapshot.revisions] == [1, 2, 3]
    assert event_snapshot(
        session_factory, context.company.company_id, "evt-stale-new"
    ).status == "stale"
    assert event_snapshot(
        session_factory, context.company.company_id, "evt-dup-current"
    ).status == "duplicate_revision"

def test_failure_during_document_insert_rolls_back_event_reservation(
    stage3_context: Stage3Context,
    session_factory: sessionmaker[Session],
    inject_failure,
) -> None:
    context = stage3_context
    inject_failure("documents", "BEFORE INSERT")

    response = post_event(
        context.client,
        feed_key(context),
        upsert_payload(
            event_id="evt-doc-fail",
            document_id="doc-doc-fail",
            revision=1,
            excerpt="Never persisted terms.",
        ),
    )

    assert response.status_code == 500
    assert response.json() == {"detail": "Event processing failed."}
    assert "Never persisted terms." not in response.text
    assert "injected" not in response.text
    assert "BEFORE INSERT" not in response.text
    assert count_documents(session_factory) == 0
    assert count_revisions(session_factory) == 0
    assert count_events(session_factory) == 0


def test_failure_during_revision_insert_rolls_back_document_event_and_revision(
    stage3_context: Stage3Context,
    session_factory: sessionmaker[Session],
    inject_failure,
) -> None:
    context = stage3_context
    inject_failure("document_revisions", "BEFORE INSERT")

    response = post_event(
        context.client,
        feed_key(context),
        upsert_payload(
            event_id="evt-rev-fail",
            document_id="doc-rev-fail",
            revision=1,
            excerpt="Never persisted terms.",
        ),
    )

    assert response.status_code == 500
    assert response.json() == {"detail": "Event processing failed."}
    assert "Never persisted terms." not in response.text
    assert "injected" not in response.text
    assert "postgresql" not in response.text.lower()
    assert count_documents(session_factory) == 0
    assert count_revisions(session_factory) == 0
    assert count_events(session_factory) == 0


def test_failure_during_pointer_update_rolls_back_revision_and_event(
    stage3_context: Stage3Context,
    session_factory: sessionmaker[Session],
    inject_failure,
) -> None:
    context = stage3_context
    key = feed_key(context)
    document = "doc-pointer-fail"
    initial = upsert_payload(
        event_id="evt-1",
        document_id=document,
        revision=1,
        excerpt="Net 30.",
    )
    assert post_event(context.client, key, initial).status_code == 200

    inject_failure("documents", "BEFORE UPDATE")
    response = post_event(
        context.client,
        key,
        upsert_payload(
            event_id="evt-2",
            document_id=document,
            revision=2,
            excerpt="Never pointered terms.",
        ),
    )

    assert response.status_code == 500
    assert response.json() == {"detail": "Event processing failed."}
    assert "Never pointered terms." not in response.text
    snapshot = document_snapshot(
        session_factory, context.company.company_id, document
    )
    assert snapshot is not None
    assert snapshot.latest_revision == 1
    assert [item.revision for item in snapshot.revisions] == [1]
    assert snapshot.revisions[0].excerpt == "Net 30."
    events = event_snapshots(session_factory, context.company.company_id)
    assert [(item.event_id, item.status) for item in events] == [
        ("evt-1", "applied")
    ]
    assert count_events(session_factory) == 1


def test_failure_during_event_finalization_rolls_back_pointer_revision_and_reservation(
    stage3_context: Stage3Context,
    session_factory: sessionmaker[Session],
    inject_failure,
) -> None:
    context = stage3_context
    key = feed_key(context)
    document = "doc-finalize-fail"
    initial = upsert_payload(
        event_id="evt-1",
        document_id=document,
        revision=1,
        excerpt="Net 30.",
    )
    assert post_event(context.client, key, initial).status_code == 200

    inject_failure("ingestion_events", "BEFORE UPDATE")
    response = post_event(
        context.client,
        key,
        upsert_payload(
            event_id="evt-2",
            document_id=document,
            revision=2,
            excerpt="Never finalized terms.",
            visibility="operations",
        ),
    )

    assert response.status_code == 500
    assert response.json() == {"detail": "Event processing failed."}
    assert "Never finalized terms." not in response.text
    assert "operations" not in response.text
    snapshot = document_snapshot(
        session_factory, context.company.company_id, document
    )
    assert snapshot is not None
    assert snapshot.latest_revision == 1
    assert [item.revision for item in snapshot.revisions] == [1]
    assert snapshot.latest_revision_id == snapshot.revisions[0].id
    assert count_revisions(session_factory) == 1
    assert event_snapshot(
        session_factory, context.company.company_id, "evt-2"
    ) is None
    assert count_events(session_factory) == 1


def test_failure_during_event_finalization_rolls_back_new_document_and_reservation(
    stage3_context: Stage3Context,
    session_factory: sessionmaker[Session],
    inject_failure,
) -> None:
    context = stage3_context
    inject_failure("ingestion_events", "BEFORE UPDATE")

    response = post_event(
        context.client,
        feed_key(context),
        upsert_payload(
            event_id="evt-finalize-new",
            document_id="doc-finalize-new",
            revision=1,
        ),
    )

    assert response.status_code == 500
    assert response.json() == {"detail": "Event processing failed."}
    assert count_documents(session_factory) == 0
    assert count_revisions(session_factory) == 0
    assert count_events(session_factory) == 0


def test_no_stage3_flow_commits_a_processing_event_or_deletes_history(
    stage3_context: Stage3Context,
    session_factory: sessionmaker[Session],
) -> None:
    context = stage3_context
    key = feed_key(context)
    document = "doc-history-proof"
    requests = [
        upsert_payload(
            event_id="evt-1", document_id=document, revision=1, excerpt="v1"
        ),
        upsert_payload(
            event_id="evt-3", document_id=document, revision=3, excerpt="v3"
        ),
        upsert_payload(
            event_id="evt-2-stale",
            document_id=document,
            revision=2,
            excerpt="stale v2",
        ),
        upsert_payload(
            event_id="evt-3-dup", document_id=document, revision=3, excerpt="v3"
        ),
        withdraw_payload(
            event_id="evt-4", document_id=document, revision=4
        ),
    ]
    for payload in requests:
        assert post_event(context.client, key, payload).status_code == 200

    snapshot = document_snapshot(
        session_factory, context.company.company_id, document
    )
    assert snapshot is not None
    assert snapshot.latest_revision == 4
    assert [item.revision for item in snapshot.revisions] == [1, 2, 3, 4]
    assert [item.operation for item in snapshot.revisions] == [
        "upsert",
        "upsert",
        "upsert",
        "withdraw",
    ]
    assert snapshot.revisions[0].excerpt == "v1"
    assert snapshot.revisions[1].excerpt == "stale v2"
    assert snapshot.revisions[2].excerpt == "v3"
    assert snapshot.revisions[3].supplier is None
    assert snapshot.latest_revision_id == snapshot.revisions[3].id
    events = event_snapshots(session_factory, context.company.company_id)
    assert {item.event_id: item.status for item in events} == {
        "evt-1": "applied",
        "evt-3": "applied",
        "evt-2-stale": "stale",
        "evt-3-dup": "duplicate_revision",
        "evt-4": "applied",
    }
    assert all(item.status != "processing" for item in events)
    assert count_documents(session_factory) == 1
    assert count_revisions(session_factory) == 4
    assert count_events(session_factory) == 5
