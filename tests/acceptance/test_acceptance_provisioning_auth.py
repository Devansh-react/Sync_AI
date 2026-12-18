"""Real-HTTP acceptance tests for provisioning, authentication, and roles."""

from __future__ import annotations

from sqlalchemy import text

from tests.fixtures.stage5 import (
    ACCEPTANCE_ADMIN_KEY,
    ACCEPTANCE_HMAC_SECRET,
    FORBIDDEN,
    GENERIC_AUTH_FAILURE,
    SUPPORTED_QUESTION,
    LiveServer,
    admin_headers,
    admin_provision,
    answer_payload,
    ask_answer,
    assert_database_integrity,
    deactivate_identity,
    drop_trigger,
    fetch_credential,
    get_openapi,
    http_request,
    install_fail_trigger,
    post_event,
    provision_company,
    revoke_credential_row,
    set_credential_expired,
    table_counts,
    upsert_payload,
)


def test_openapi_and_anonymous_authentication_contract(
    acceptance_live_server: LiveServer,
) -> None:
    server = acceptance_live_server
    openapi = get_openapi(server)
    assert openapi.status == 200
    schema = openapi.json()
    assert schema["info"]["version"] == "0.4.0"
    assert {"/admin/companies", "/events", "/answers"}.issubset(
        set(schema["paths"])
    )
    assert ACCEPTANCE_HMAC_SECRET not in openapi.text
    assert ACCEPTANCE_ADMIN_KEY not in openapi.text

    valid_event = upsert_payload(
        event_id="evt-anon",
        document_id="DOC-ANON",
        excerpt="Payment terms: net 30 days.",
    )
    for path, payload in (
        ("/events", valid_event),
        ("/answers", answer_payload()),
    ):
        response = http_request(server.base_url, "POST", path, json_body=payload)
        assert response.status == 401
        assert response.json() == GENERIC_AUTH_FAILURE
        assert response.headers.get("www-authenticate") == "Bearer"
        assert "Authorization" not in response.text

    invalid_token = "synq_00000000-0000-4000-8000-000000000000." + "a" * 43
    response = http_request(
        server.base_url,
        "POST",
        "/answers",
        headers={"Authorization": f"Bearer {invalid_token}"},
        json_body=answer_payload(),
    )
    assert response.status == 401
    assert response.json() == GENERIC_AUTH_FAILURE
    assert invalid_token not in response.text

    missing_admin = http_request(
        server.base_url,
        "POST",
        "/admin/companies",
        json_body={"name": "No Admin", "slug": "no-admin"},
    )
    assert missing_admin.status == 401
    assert missing_admin.json() == {
        "detail": "Platform administrator authentication failed."
    }

    wrong_admin = admin_provision(
        server,
        name="Wrong Admin",
        slug="wrong-admin",
        admin_key="not-the-platform-admin-key",
    )
    assert wrong_admin.status == 401
    assert wrong_admin.json() == {
        "detail": "Platform administrator authentication failed."
    }


def test_provisioning_creates_company_bound_identities_and_is_atomic(
    acceptance_live_server: LiveServer,
) -> None:
    server = acceptance_live_server
    company_a = provision_company(
        server, "Acceptance Company A", "acceptance-company-a"
    )
    company_b = provision_company(
        server, "Acceptance Company B", "acceptance-company-b"
    )
    assert company_a.company_id != company_b.company_id
    assert company_a.all_api_keys() != company_b.all_api_keys()
    assert len(set(company_a.all_api_keys() + company_b.all_api_keys())) == 6

    with server.engine.connect() as connection:
        companies = connection.execute(
            text(
                "SELECT id, name, slug FROM companies ORDER BY slug"
            )
        ).mappings().all()
        assert [
            (row["name"], row["slug"]) for row in companies
        ] == [
            ("Acceptance Company A", "acceptance-company-a"),
            ("Acceptance Company B", "acceptance-company-b"),
        ]
        raw_credentials = "".join(
            connection.execute(
                text("SELECT row_to_json(c)::text FROM api_credentials c")
            ).scalars().all()
        )

    for company in (company_a, company_b):
        for identity_type, role in (
            ("feed", None),
            ("reader", "operations"),
            ("reader", "finance"),
        ):
            item = company.identity(identity_type, role)
            assert set(item) == {
                "identity_id",
                "identity_name",
                "identity_type",
                "role",
                "credential_id",
                "key_id",
                "expires_at",
                "api_key",
            }
            assert "credential_hash" not in item
            credential = fetch_credential(server.engine, item["credential_id"])
            assert credential is not None
            assert str(credential["identity_id"]) == item["identity_id"]
            assert str(credential["key_id"]) == item["key_id"]
            assert len(bytes(credential["credential_hash"])) == 32
            assert credential["revoked_at"] is None
            assert credential["expires_at"] is not None
            assert bytes(credential["credential_hash"]) != item["api_key"].encode()
            with server.engine.connect() as connection:
                owner = connection.execute(
                    text(
                        "SELECT i.company_id, i.identity_type, i.role, "
                        "i.is_active FROM identities i WHERE i.id = :id"
                    ),
                    {"id": item["identity_id"]},
                ).mappings().one()
            assert str(owner["company_id"]) == company.company_id
            assert owner["identity_type"] == identity_type
            assert owner["role"] == role
            assert owner["is_active"] is True
            assert item["api_key"] not in raw_credentials
            assert item["api_key"].split(".", 1)[1] not in raw_credentials

    counts_before_duplicate = table_counts(server.engine)
    duplicate = admin_provision(
        server,
        name="Acceptance Company A Duplicate",
        slug="acceptance-company-a",
    )
    assert duplicate.status == 409
    assert duplicate.json() == {
        "detail": "A company with this slug already exists."
    }
    assert table_counts(server.engine) == counts_before_duplicate

    feed_a = company_a.api_key("feed")
    admin_with_company_key = http_request(
        server.base_url,
        "POST",
        "/admin/companies",
        headers={"Authorization": f"Bearer {feed_a}"},
        json_body={"name": "Blocked", "slug": "blocked-company"},
    )
    assert admin_with_company_key.status == 401
    assert admin_with_company_key.json() == {
        "detail": "Platform administrator authentication failed."
    }
    feed_with_admin_key = post_event(
        server,
        ACCEPTANCE_ADMIN_KEY,
        upsert_payload(
            event_id="evt-admin-key",
            document_id="DOC-ADMIN-KEY",
        ),
    )
    assert feed_with_admin_key.status == 401
    assert feed_with_admin_key.json() == GENERIC_AUTH_FAILURE

    trigger, function = install_fail_trigger(
        server.engine, table="api_credentials"
    )
    try:
        failed = admin_provision(
            server,
            name="Acceptance Atomic Failure",
            slug="acceptance-atomic-failure",
        )
        assert failed.status == 500
        assert "injected acceptance failure" not in failed.text
        assert "api_credentials" not in failed.text
        assert table_counts(server.engine) == counts_before_duplicate
        with server.engine.connect() as connection:
            assert connection.execute(
                text(
                    "SELECT count(*) FROM companies WHERE slug = :slug"
                ),
                {"slug": "acceptance-atomic-failure"},
            ).scalar_one() == 0
    finally:
        drop_trigger(
            server.engine, "api_credentials", trigger, function
        )

    assert_database_integrity(server.engine)


def test_identity_permissions_and_credential_lifecycle(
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
    operations_a = company_a.api_key("reader", "operations")
    finance_a = company_a.api_key("reader", "finance")
    operations_b = company_b.api_key("reader", "operations")
    finance_b = company_b.api_key("reader", "finance")

    first = post_event(
        server,
        feed_a,
        upsert_payload(
            event_id="evt-permission-1",
            document_id="DOC-PERMISSION-1",
            supplier="Permission Supplier",
            excerpt="Payment terms: net 30 days.",
        ),
    )
    assert first.status == 200
    assert first.json() == {
        "event_id": "evt-permission-1",
        "document_id": "DOC-PERMISSION-1",
        "revision": 1,
        "status": "applied",
    }

    feed_answers = ask_answer(
        server, feed_a, supplier="Permission Supplier"
    )
    assert feed_answers.status == 403
    assert feed_answers.json() == FORBIDDEN

    for reader_key, event_id in (
        (operations_a, "evt-reader-ops"),
        (finance_a, "evt-reader-fin"),
    ):
        forbidden_event = post_event(
            server,
            reader_key,
            upsert_payload(
                event_id=event_id,
                document_id="DOC-READER-FORBIDDEN",
                supplier="Permission Supplier",
            ),
        )
        assert forbidden_event.status == 403
        assert forbidden_event.json() == FORBIDDEN

    for reader_key in (operations_a, finance_a):
        answer = ask_answer(
            server, reader_key, supplier="Permission Supplier"
        )
        assert answer.status == 200
        assert answer.json()["status"] == "answered"
        assert answer.json()["net_days"] == 30

    for reader_key in (operations_b, finance_b):
        cross_company = ask_answer(
            server, reader_key, supplier="Permission Supplier"
        )
        assert cross_company.status == 200
        assert cross_company.json() == {
            "status": "insufficient_evidence",
            "net_days": None,
            "citations": [],
        }

    wrong_secret_key = feed_a[:-1] + ("A" if feed_a[-1] != "A" else "B")
    auth_failures = [
        http_request(
            server.base_url,
            "POST",
            "/answers",
            json_body=answer_payload(),
        ),
        http_request(
            server.base_url,
            "POST",
            "/answers",
            headers={"Authorization": "Basic abc"},
            json_body=answer_payload(),
        ),
        ask_answer(server, "not-a-synq-key"),
        ask_answer(server, wrong_secret_key),
        ask_answer(server, "synq_00000000-0000-4000-8000-000000000000." + "a" * 43),
    ]
    for response in auth_failures:
        assert response.status == 401
        assert response.json() == GENERIC_AUTH_FAILURE
        assert response.headers.get("www-authenticate") == "Bearer"
        assert wrong_secret_key not in response.text

    operations_b_item = company_b.identity("reader", "operations")
    finance_b_item = company_b.identity("reader", "finance")
    feed_b_item = company_b.identity("feed", None)

    set_credential_expired(server.engine, operations_b_item["credential_id"])
    expired = ask_answer(
        server, operations_b, supplier="Permission Supplier"
    )
    assert expired.status == 401
    assert expired.json() == GENERIC_AUTH_FAILURE

    revoke_credential_row(server.engine, finance_b_item["credential_id"])
    revoked = ask_answer(
        server, finance_b, supplier="Permission Supplier"
    )
    assert revoked.status == 401
    assert revoked.json() == GENERIC_AUTH_FAILURE

    deactivate_identity(server.engine, feed_b_item["identity_id"])
    inactive = post_event(
        server,
        company_b.api_key("feed"),
        upsert_payload(
            event_id="evt-inactive-feed",
            document_id="DOC-INACTIVE",
            supplier="Inactive Supplier",
        ),
    )
    assert inactive.status == 401
    assert inactive.json() == GENERIC_AUTH_FAILURE

    assert_database_integrity(server.engine)
