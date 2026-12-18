"""Real-HTTP concurrency acceptance tests with PostgreSQL lock barriers."""

from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor
from threading import Barrier
from typing import Any

from sqlalchemy import text

from tests.fixtures.stage5 import (
    LiveServer,
    admin_provision,
    ask_answer,
    assert_answer_shape,
    assert_database_integrity,
    citation,
    drop_trigger,
    fetch_document,
    fetch_event,
    held_advisory_lock,
    install_pause_trigger,
    post_event,
    provision_company,
    upsert_payload,
    wait_for_wait_event,
    withdraw_payload,
)

_RACE_EXCERPT_30 = "Payment terms: net 30 days."
_RACE_EXCERPT_45 = "Payment terms: net 45 days."
_RACE_EXCERPT_60 = "Payment terms: net 60 days."
_RACE_EXCERPT_90 = "Payment terms: net 90 days."


def _seed_upsert(
    server: LiveServer,
    feed_key: str,
    *,
    event_id: str,
    document_id: str,
    supplier: str,
    excerpt: str,
    revision: int = 1,
) -> None:
    response = post_event(
        server,
        feed_key,
        upsert_payload(
            event_id=event_id,
            document_id=document_id,
            revision=revision,
            supplier=supplier,
            excerpt=excerpt,
        ),
    )
    assert response.status == 200
    assert response.json()["status"] == "applied"


def _submit_event(
    pool: ThreadPoolExecutor,
    server: LiveServer,
    feed_key: str,
    payload: dict[str, Any],
    barrier: Barrier | None = None,
) -> Future[Any]:
    def run() -> Any:
        if barrier is not None:
            barrier.wait(timeout=10)
        return post_event(server, feed_key, payload)

    return pool.submit(run)


def test_acceptance_concurrent_provisioning_same_slug_is_atomic(
    acceptance_live_server: LiveServer,
) -> None:
    server = acceptance_live_server
    barrier = Barrier(2)

    def provision(name: str) -> Any:
        barrier.wait(timeout=10)
        return admin_provision(
            server,
            name=name,
            slug="acceptance-race-company",
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(provision, "Race Company One"),
            pool.submit(provision, "Race Company Two"),
        ]
        responses = [future.result(timeout=30) for future in futures]

    statuses = sorted(response.status for response in responses)
    assert statuses == [201, 409]
    winner = next(response for response in responses if response.status == 201)
    loser = next(response for response in responses if response.status == 409)
    assert loser.json() == {
        "detail": "A company with this slug already exists."
    }
    winner_body = winner.json()
    assert winner_body["company_slug"] == "acceptance-race-company"
    assert winner_body["company_name"] in {
        "Race Company One",
        "Race Company Two",
    }
    assert len(winner_body["identities"]) == 3

    with server.engine.connect() as connection:
        counts = connection.execute(
            text(
                "SELECT "
                "(SELECT count(*) FROM companies) AS companies, "
                "(SELECT count(*) FROM identities) AS identities, "
                "(SELECT count(*) FROM api_credentials) AS credentials"
            )
        ).mappings().one()
    assert dict(counts) == {
        "companies": 1,
        "identities": 3,
        "credentials": 3,
    }
    assert_database_integrity(server.engine)


def test_acceptance_concurrent_event_and_revision_races_converge(
    acceptance_live_server: LiveServer,
) -> None:
    server = acceptance_live_server
    company = provision_company(
        server, "Acceptance Company A", "acceptance-company-a"
    )
    feed = company.api_key("feed")
    operations = company.api_key("reader", "operations")

    # Identical event+payload: one applies, the other observes retry.
    same_payload = upsert_payload(
        event_id="evt-race-same",
        document_id="DOC-RACE-SAME",
        revision=1,
        supplier="Race Supplier",
        excerpt=_RACE_EXCERPT_30,
    )
    barrier = Barrier(2)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            _submit_event(pool, server, feed, same_payload, barrier),
            _submit_event(pool, server, feed, same_payload, barrier),
        ]
        same_responses = [future.result(timeout=30) for future in futures]
    assert all(response.status == 200 for response in same_responses)
    assert sorted(response.json()["status"] for response in same_responses) == [
        "applied",
        "retry",
    ]
    same_doc = fetch_document(
        server.engine, company.company_id, "DOC-RACE-SAME"
    )
    assert same_doc is not None
    assert len(same_doc["revisions"]) == 1
    assert fetch_event(
        server.engine, company.company_id, "evt-race-same"
    )["status"] == "applied"
    same_answer = ask_answer(server, operations, supplier="Race Supplier")
    assert same_answer.status == 200
    assert same_answer.json() == {
        "status": "answered",
        "net_days": 30,
        "citations": [
            citation("DOC-RACE-SAME", 1, _RACE_EXCERPT_30, "Race Supplier")
        ],
    }

    # Same event_id with different payload: one applies, the other is 409.
    conflict_a = upsert_payload(
        event_id="evt-race-event-conflict",
        document_id="DOC-RACE-EVENT-CONFLICT",
        revision=1,
        supplier="Event Conflict Supplier",
        excerpt=_RACE_EXCERPT_30,
    )
    conflict_b = {
        **conflict_a,
        "excerpt": _RACE_EXCERPT_45,
    }
    barrier = Barrier(2)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            _submit_event(pool, server, feed, conflict_a, barrier),
            _submit_event(pool, server, feed, conflict_b, barrier),
        ]
        conflict_responses = [future.result(timeout=30) for future in futures]
    assert sorted(response.status for response in conflict_responses) == [
        200,
        409,
    ]
    event_conflict_winner = next(
        response for response in conflict_responses if response.status == 200
    )
    event_conflict_loser = next(
        response for response in conflict_responses if response.status == 409
    )
    assert event_conflict_winner.json()["status"] == "applied"
    assert event_conflict_loser.json() == {
        "detail": "Event ID conflicts with a previously accepted event."
    }
    conflict_doc = fetch_document(
        server.engine, company.company_id, "DOC-RACE-EVENT-CONFLICT"
    )
    assert conflict_doc is not None
    assert len(conflict_doc["revisions"]) == 1
    stored = fetch_event(
        server.engine, company.company_id, "evt-race-event-conflict"
    )
    assert stored is not None and stored["status"] == "applied"
    with server.engine.connect() as connection:
        stored_payload = connection.execute(
            text(
                "SELECT payload->>'excerpt' FROM ingestion_events "
                "WHERE company_id = :company_id "
                "AND event_id = 'evt-race-event-conflict'"
            ),
            {"company_id": company.company_id},
        ).scalar_one()
    assert stored_payload == conflict_doc["revisions"][0]["excerpt"]

    # Same revision and identical content under different event IDs.
    dup_a = upsert_payload(
        event_id="evt-race-dup-a",
        document_id="DOC-RACE-DUP-REV",
        revision=1,
        supplier="Duplicate Revision Supplier",
        excerpt="Payment terms: net 40 days.",
    )
    dup_b = {**dup_a, "event_id": "evt-race-dup-b"}
    barrier = Barrier(2)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            _submit_event(pool, server, feed, dup_a, barrier),
            _submit_event(pool, server, feed, dup_b, barrier),
        ]
        dup_responses = [future.result(timeout=30) for future in futures]
    assert all(response.status == 200 for response in dup_responses)
    assert sorted(response.json()["status"] for response in dup_responses) == [
        "applied",
        "duplicate_revision",
    ]
    dup_doc = fetch_document(
        server.engine, company.company_id, "DOC-RACE-DUP-REV"
    )
    assert dup_doc is not None
    assert len(dup_doc["revisions"]) == 1
    assert sorted(
        fetch_event(server.engine, company.company_id, event_id)["status"]
        for event_id in ("evt-race-dup-a", "evt-race-dup-b")
    ) == ["applied", "duplicate_revision"]

    # Same revision with different content under different event IDs.
    rev_a = upsert_payload(
        event_id="evt-race-rev-a",
        document_id="DOC-RACE-REV-CONFLICT",
        revision=1,
        supplier="Revision Conflict Supplier",
        excerpt=_RACE_EXCERPT_30,
    )
    rev_b = upsert_payload(
        event_id="evt-race-rev-b",
        document_id="DOC-RACE-REV-CONFLICT",
        revision=1,
        supplier="Revision Conflict Supplier",
        excerpt="Payment terms: net 50 days.",
    )
    barrier = Barrier(2)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            _submit_event(pool, server, feed, rev_a, barrier),
            _submit_event(pool, server, feed, rev_b, barrier),
        ]
        rev_responses = [future.result(timeout=30) for future in futures]
    assert sorted(response.status for response in rev_responses) == [200, 409]
    rev_winner = next(
        response for response in rev_responses if response.status == 200
    )
    rev_loser = next(
        response for response in rev_responses if response.status == 409
    )
    assert rev_winner.json()["status"] == "applied"
    assert rev_loser.json() == {
        "detail": "Revision 1 conflicts with an existing revision."
    }
    rev_doc = fetch_document(
        server.engine, company.company_id, "DOC-RACE-REV-CONFLICT"
    )
    assert rev_doc is not None
    assert len(rev_doc["revisions"]) == 1
    winning_event_id = rev_winner.json()["event_id"]
    losing_event_id = (
        "evt-race-rev-b"
        if winning_event_id == "evt-race-rev-a"
        else "evt-race-rev-a"
    )
    winning_payload = rev_a if winning_event_id == "evt-race-rev-a" else rev_b
    assert rev_doc["revisions"][0]["excerpt"] == winning_payload["excerpt"]
    assert fetch_event(
        server.engine, company.company_id, winning_event_id
    )["status"] == "applied"
    assert fetch_event(
        server.engine, company.company_id, losing_event_id
    ) is None

    assert_database_integrity(server.engine)


def test_acceptance_controlled_lock_serializes_same_document_and_not_other(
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
        event_id="evt-lock-seed",
        document_id="DOC-LOCK",
        supplier="Lock Supplier",
        excerpt=_RACE_EXCERPT_30,
    )
    document = fetch_document(server.engine, company.company_id, "DOC-LOCK")
    assert document is not None
    internal_document_id = str(document["id"])

    pool = ThreadPoolExecutor(max_workers=3)
    trigger, function, lock_key = install_pause_trigger(
        server.engine,
        table="document_revisions",
        document_id=internal_document_id,
    )
    try:
        with held_advisory_lock(server.engine, lock_key):
            second = _submit_event(
                pool,
                server,
                feed,
                upsert_payload(
                    event_id="evt-lock-r2",
                    document_id="DOC-LOCK",
                    revision=2,
                    supplier="Lock Supplier",
                    excerpt=_RACE_EXCERPT_60,
                ),
            )
            wait_for_wait_event(server.engine, "advisory", 1)
            third = _submit_event(
                pool,
                server,
                feed,
                upsert_payload(
                    event_id="evt-lock-r3",
                    document_id="DOC-LOCK",
                    revision=3,
                    supplier="Lock Supplier",
                    excerpt=_RACE_EXCERPT_90,
                ),
            )
            wait_for_wait_event(server.engine, "transactionid", 1)
            other = _submit_event(
                pool,
                server,
                feed,
                upsert_payload(
                    event_id="evt-lock-other",
                    document_id="DOC-LOCK-OTHER",
                    revision=1,
                    supplier="Other Lock Supplier",
                    excerpt="Payment terms: net 15 days.",
                ),
            )
            other_response = other.result(timeout=20)
            assert other_response.status == 200
            assert other_response.json()["status"] == "applied"

            during = ask_answer(
                server, operations, supplier="Lock Supplier"
            )
            assert during.status == 200
            assert during.json() == {
                "status": "answered",
                "net_days": 30,
                "citations": [
                    citation("DOC-LOCK", 1, _RACE_EXCERPT_30, "Lock Supplier")
                ],
            }
            other_answer = ask_answer(
                server, operations, supplier="Other Lock Supplier"
            )
            assert other_answer.status == 200
            assert other_answer.json() == {
                "status": "answered",
                "net_days": 15,
                "citations": [
                    citation(
                        "DOC-LOCK-OTHER",
                        1,
                        "Payment terms: net 15 days.",
                        "Other Lock Supplier",
                    )
                ],
            }
        second_response = second.result(timeout=20)
        third_response = third.result(timeout=20)
        assert second_response.status == 200
        assert second_response.json()["status"] == "applied"
        assert third_response.status == 200
        assert third_response.json()["status"] == "applied"
    finally:
        pool.shutdown(wait=True, cancel_futures=False)
        drop_trigger(
            server.engine, "document_revisions", trigger, function
        )

    locked_doc = fetch_document(server.engine, company.company_id, "DOC-LOCK")
    assert locked_doc is not None
    assert [row["revision"] for row in locked_doc["revisions"]] == [1, 2, 3]
    assert locked_doc["latest_revision_id"] == locked_doc["revisions"][-1]["id"]
    final_answer = ask_answer(server, operations, supplier="Lock Supplier")
    assert final_answer.status == 200
    assert_answer_shape(final_answer.json())
    assert final_answer.json() == {
        "status": "answered",
        "net_days": 90,
        "citations": [
            citation("DOC-LOCK", 3, _RACE_EXCERPT_90, "Lock Supplier")
        ],
    }
    assert_database_integrity(server.engine)


def test_acceptance_controlled_out_of_order_revisions_keep_latest_pointer(
    acceptance_live_server: LiveServer,
) -> None:
    server = acceptance_live_server
    company = provision_company(
        server, "Acceptance Company A", "acceptance-company-a"
    )
    feed = company.api_key("feed")
    finance = company.api_key("reader", "finance")
    _seed_upsert(
        server,
        feed,
        event_id="evt-ooo-seed",
        document_id="DOC-OOO",
        supplier="Out Of Order Supplier",
        excerpt=_RACE_EXCERPT_30,
    )
    document = fetch_document(server.engine, company.company_id, "DOC-OOO")
    assert document is not None
    internal_document_id = str(document["id"])

    pool = ThreadPoolExecutor(max_workers=2)
    trigger, function, lock_key = install_pause_trigger(
        server.engine,
        table="document_revisions",
        document_id=internal_document_id,
    )
    try:
        with held_advisory_lock(server.engine, lock_key):
            higher = _submit_event(
                pool,
                server,
                feed,
                upsert_payload(
                    event_id="evt-ooo-r3",
                    document_id="DOC-OOO",
                    revision=3,
                    supplier="Out Of Order Supplier",
                    excerpt=_RACE_EXCERPT_90,
                ),
            )
            wait_for_wait_event(server.engine, "advisory", 1)
            lower = _submit_event(
                pool,
                server,
                feed,
                upsert_payload(
                    event_id="evt-ooo-r2",
                    document_id="DOC-OOO",
                    revision=2,
                    supplier="Out Of Order Supplier",
                    excerpt=_RACE_EXCERPT_60,
                ),
            )
            wait_for_wait_event(server.engine, "transactionid", 1)
        higher_response = higher.result(timeout=20)
        lower_response = lower.result(timeout=20)
        assert higher_response.status == 200
        assert higher_response.json()["status"] == "applied"
        assert lower_response.status == 200
        assert lower_response.json()["status"] == "stale"
    finally:
        pool.shutdown(wait=True, cancel_futures=False)
        drop_trigger(
            server.engine, "document_revisions", trigger, function
        )

    final_doc = fetch_document(server.engine, company.company_id, "DOC-OOO")
    assert final_doc is not None
    assert [row["revision"] for row in final_doc["revisions"]] == [1, 2, 3]
    latest = final_doc["revisions"][-1]
    assert latest["revision"] == 3
    assert final_doc["latest_revision_id"] == latest["id"]
    assert fetch_event(
        server.engine, company.company_id, "evt-ooo-r3"
    )["status"] == "applied"
    assert fetch_event(
        server.engine, company.company_id, "evt-ooo-r2"
    )["status"] == "stale"
    answer = ask_answer(
        server, finance, supplier="Out Of Order Supplier"
    )
    assert answer.status == 200
    assert answer.json() == {
        "status": "answered",
        "net_days": 90,
        "citations": [
            citation(
                "DOC-OOO",
                3,
                _RACE_EXCERPT_90,
                "Out Of Order Supplier",
            )
        ],
    }
    assert_database_integrity(server.engine)


def test_acceptance_controlled_withdrawal_and_restoration_race(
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
        event_id="evt-withdraw-race-seed",
        document_id="DOC-WITHDRAW-RACE",
        supplier="Withdraw Race Supplier",
        excerpt=_RACE_EXCERPT_30,
    )
    document = fetch_document(
        server.engine, company.company_id, "DOC-WITHDRAW-RACE"
    )
    assert document is not None
    internal_document_id = str(document["id"])

    pool = ThreadPoolExecutor(max_workers=2)
    trigger, function, lock_key = install_pause_trigger(
        server.engine,
        table="document_revisions",
        document_id=internal_document_id,
    )
    try:
        with held_advisory_lock(server.engine, lock_key):
            withdraw = pool.submit(
                post_event,
                server,
                feed,
                withdraw_payload(
                    event_id="evt-withdraw-race-r2",
                    document_id="DOC-WITHDRAW-RACE",
                    revision=2,
                ),
            )
            wait_for_wait_event(server.engine, "advisory", 1)
            restore = _submit_event(
                pool,
                server,
                feed,
                upsert_payload(
                    event_id="evt-withdraw-race-r3",
                    document_id="DOC-WITHDRAW-RACE",
                    revision=3,
                    supplier="Withdraw Race Supplier",
                    excerpt=_RACE_EXCERPT_60,
                ),
            )
            wait_for_wait_event(server.engine, "transactionid", 1)
            during = ask_answer(
                server, operations, supplier="Withdraw Race Supplier"
            )
            assert during.status == 200
            assert during.json()["status"] == "answered"
            assert during.json()["net_days"] == 30
        withdraw_response = withdraw.result(timeout=20)
        restore_response = restore.result(timeout=20)
        assert withdraw_response.status == 200
        assert withdraw_response.json()["status"] == "applied"
        assert restore_response.status == 200
        assert restore_response.json()["status"] == "applied"
    finally:
        pool.shutdown(wait=True, cancel_futures=False)
        drop_trigger(
            server.engine, "document_revisions", trigger, function
        )

    final_doc = fetch_document(
        server.engine, company.company_id, "DOC-WITHDRAW-RACE"
    )
    assert final_doc is not None
    assert [
        (row["revision"], row["operation"], row["excerpt"])
        for row in final_doc["revisions"]
    ] == [
        (1, "upsert", _RACE_EXCERPT_30),
        (2, "withdraw", None),
        (3, "upsert", _RACE_EXCERPT_60),
    ]
    assert final_doc["latest_revision_id"] == final_doc["revisions"][-1]["id"]
    final_answer = ask_answer(
        server, operations, supplier="Withdraw Race Supplier"
    )
    assert final_answer.status == 200
    assert final_answer.json() == {
        "status": "answered",
        "net_days": 60,
        "citations": [
            citation(
                "DOC-WITHDRAW-RACE",
                3,
                _RACE_EXCERPT_60,
                "Withdraw Race Supplier",
            )
        ],
    }
    assert_database_integrity(server.engine)
