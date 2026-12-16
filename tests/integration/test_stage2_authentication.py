"""Stage 2 authentication, authorization, and principal trust tests."""

from __future__ import annotations

from datetime import timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.credentials import parse_api_key
from app.core.security import utc_now
from app.db.models import ApiCredential, Identity
from app.services.authentication_service import (
    AuthenticationError,
    authenticate_api_key,
)
from tests.fixtures.stage2 import (
    HMAC_SECRET,
    bearer_headers,
    build_protected_test_app,
    make_stage2_settings,
    provision_test_company,
)

GENERIC_AUTH_FAILURE = {"detail": "Authentication failed."}


def _map(result):
    return {
        (item.identity_type, item.role): (item.identity_id, item.credential)
        for item in result.identities
    }


def _last_used_at(
    session_factory: sessionmaker[Session],
    credential_id,
):
    with session_factory() as session:
        credential = session.get(ApiCredential, credential_id)
        assert credential is not None
        return credential.last_used_at


def _assert_generic_401(response, *secrets: str) -> None:
    assert response.status_code == 401
    assert response.json() == GENERIC_AUTH_FAILURE
    assert response.headers["www-authenticate"] == "Bearer"
    for secret in secrets:
        assert secret not in response.text


def test_each_identity_authenticates_and_resolves_db_principal(
    committed_engine: Engine,
    session_factory: sessionmaker[Session],
) -> None:
    del committed_engine
    settings = make_stage2_settings(
        credential_last_used_update_interval_seconds=0
    )
    result = provision_test_company(session_factory, settings)
    test_app = build_protected_test_app(session_factory, settings)

    with TestClient(test_app) as client:
        for item in result.identities:
            response = client.post(
                "/whoami",
                headers=bearer_headers(item.credential.api_key),
            )
            assert response.status_code == 200
            assert response.json() == {
                "identity_id": str(item.identity_id),
                "company_id": str(result.company_id),
                "identity_type": item.identity_type,
                "role": item.role,
                "credential_id": str(item.credential.credential_id),
            }
            last_used = _last_used_at(session_factory, item.credential.credential_id)
            assert last_used is not None
            assert last_used.tzinfo is not None


def test_last_used_at_tracking_is_throttled_without_affecting_auth(
    committed_engine: Engine,
    session_factory: sessionmaker[Session],
) -> None:
    del committed_engine
    settings = make_stage2_settings(
        credential_last_used_update_interval_seconds=300
    )
    base = utc_now()
    result = provision_test_company(session_factory, settings, now=base)
    feed_id, feed_credential = _map(result)[("feed", None)]

    first_now = base + timedelta(seconds=10)
    with session_factory() as session:
        principal = authenticate_api_key(
            session,
            feed_credential.api_key,
            HMAC_SECRET,
            settings,
            now=first_now,
        )
        session.commit()
    assert principal.credential_id == feed_credential.credential_id
    assert _last_used_at(session_factory, feed_credential.credential_id) == first_now

    with session_factory() as session:
        authenticate_api_key(
            session,
            feed_credential.api_key,
            HMAC_SECRET,
            settings,
            now=first_now + timedelta(seconds=100),
        )
        session.commit()
    assert _last_used_at(session_factory, feed_credential.credential_id) == first_now

    # Failed authentication never advances last_used_at.
    with session_factory() as session:
        wrong_secret = (
            feed_credential.api_key[:-1]
            + ("A" if feed_credential.api_key[-1] != "A" else "B")
        )
        with pytest.raises(AuthenticationError):
            authenticate_api_key(
                session,
                wrong_secret,
                HMAC_SECRET,
                settings,
                now=first_now + timedelta(seconds=200),
            )
    assert _last_used_at(session_factory, feed_credential.credential_id) == first_now

    later_now = first_now + timedelta(seconds=300)
    with session_factory() as session:
        authenticate_api_key(
            session,
            feed_credential.api_key,
            HMAC_SECRET,
            settings,
            now=later_now,
        )
        session.commit()
    assert _last_used_at(session_factory, feed_credential.credential_id) == later_now


def test_missing_and_malformed_authorization_headers_return_generic_401(
    committed_engine: Engine,
    session_factory: sessionmaker[Session],
) -> None:
    del committed_engine
    settings = make_stage2_settings(
        credential_last_used_update_interval_seconds=0
    )
    result = provision_test_company(session_factory, settings)
    test_app = build_protected_test_app(session_factory, settings)
    key = result.identities[0].credential.api_key

    with TestClient(test_app) as client:
        missing = client.post("/whoami")
        _assert_generic_401(missing)

        malformed_headers = [
            {"Authorization": ""},
            {"Authorization": "Basic dXNlcjpwYXNz"},
            {"Authorization": "Bearer"},
            {"Authorization": "Bearer "},
            {"Authorization": "Bearer one two"},
            {"Authorization": "Token abc.def"},
            {"Authorization": f"Bearer {key} extra"},
            {"Authorization": "Bearer synq_not-a-valid-key"},
            {"Authorization": f"Bearer {key.replace('.', '_')}"},
        ]
        for headers in malformed_headers:
            response = client.post("/whoami", headers=headers)
            _assert_generic_401(response, key, key.split(".", 1)[1])

        # A missing credential secret is still a generic failure.
        response = client.post(
            "/whoami",
            headers={"Authorization": "Bearer synq_" + str(uuid4()) + "." + "!" * 43},
        )
        _assert_generic_401(response)


def test_unknown_wrong_secret_expired_revoked_and_inactive_all_return_same_401(
    committed_engine: Engine,
    session_factory: sessionmaker[Session],
) -> None:
    del committed_engine
    settings = make_stage2_settings(
        credential_last_used_update_interval_seconds=0
    )
    result = provision_test_company(session_factory, settings)
    identities = _map(result)
    feed_id, feed_credential = identities[("feed", None)]
    ops_id, ops_credential = identities[("reader", "operations")]
    finance_id, finance_credential = identities[("reader", "finance")]
    test_app = build_protected_test_app(session_factory, settings)

    unknown_key = f"synq_{uuid4()}.{'A' * 43}"
    wrong_secret_key = (
        finance_credential.api_key[:-1]
        + ("A" if finance_credential.api_key[-1] != "A" else "B")
    )

    with TestClient(test_app) as client:
        failures = [
            client.post("/whoami", headers=bearer_headers(unknown_key)),
            client.post("/whoami", headers=bearer_headers(wrong_secret_key)),
        ]
        # Ensure at least one active credential was available for the
        # wrong-secret check before deliberately breaking all three identities.
        assert all(response.status_code == 401 for response in failures)

        now = utc_now()
        with session_factory() as session, session.begin():
            session.execute(
                update(ApiCredential)
                .where(ApiCredential.id == feed_credential.credential_id)
                .values(expires_at=now - timedelta(seconds=1))
            )
            session.execute(
                update(ApiCredential)
                .where(ApiCredential.id == ops_credential.credential_id)
                .values(revoked_at=now)
            )
            session.execute(
                update(Identity)
                .where(Identity.id == finance_id)
                .values(is_active=False)
            )

        failures.extend(
            [
                client.post("/whoami", headers=bearer_headers(feed_credential.api_key)),
                client.post("/whoami", headers=bearer_headers(ops_credential.api_key)),
                client.post(
                    "/whoami", headers=bearer_headers(finance_credential.api_key)
                ),
            ]
        )

        responses = [
            (response.status_code, response.json(), response.headers["www-authenticate"])
            for response in failures
        ]
        assert responses == [(401, GENERIC_AUTH_FAILURE, "Bearer")] * 5
        for response in failures:
            combined = response.text.lower()
            assert "expired" not in combined
            assert "revoked" not in combined
            assert "inactive" not in combined
            assert "unknown" not in combined
            for secret in (
                unknown_key,
                wrong_secret_key,
                feed_credential.api_key,
                ops_credential.api_key,
                finance_credential.api_key,
                str(feed_credential.key_id),
                str(ops_credential.key_id),
                str(finance_credential.key_id),
            ):
                assert secret not in response.text

    assert feed_id != ops_id != finance_id
    assert parse_api_key(unknown_key) is not None


def test_permission_matrix_and_request_input_cannot_override_principal(
    committed_engine: Engine,
    session_factory: sessionmaker[Session],
) -> None:
    del committed_engine
    settings = make_stage2_settings(
        credential_last_used_update_interval_seconds=0
    )
    acme = provision_test_company(
        session_factory,
        settings,
        name="Acme Manufacturing",
        slug="acme-manufacturing",
    )
    birch = provision_test_company(
        session_factory,
        settings,
        name="Birch Holdings",
        slug="birch-holdings",
    )
    acme_ids = _map(acme)
    birch_ids = _map(birch)
    feed_id, feed_credential = acme_ids[("feed", None)]
    ops_id, ops_credential = acme_ids[("reader", "operations")]
    finance_id, finance_credential = acme_ids[("reader", "finance")]
    birch_feed_id, birch_feed_credential = birch_ids[("feed", None)]
    test_app = build_protected_test_app(session_factory, settings)

    with TestClient(test_app) as client:
        events_feed = client.post(
            "/events", headers=bearer_headers(feed_credential.api_key)
        )
        answers_ops = client.post(
            "/answers", headers=bearer_headers(ops_credential.api_key)
        )
        answers_finance = client.post(
            "/answers", headers=bearer_headers(finance_credential.api_key)
        )
        assert events_feed.status_code == 200
        assert events_feed.json()["identity_id"] == str(feed_id)
        assert events_feed.json()["identity_type"] == "feed"
        assert events_feed.json()["role"] is None
        assert answers_ops.status_code == 200
        assert answers_ops.json()["identity_id"] == str(ops_id)
        assert answers_ops.json()["role"] == "operations"
        assert answers_finance.status_code == 200
        assert answers_finance.json()["identity_id"] == str(finance_id)
        assert answers_finance.json()["role"] == "finance"

        forbidden = [
            client.post("/answers", headers=bearer_headers(feed_credential.api_key)),
            client.post("/events", headers=bearer_headers(ops_credential.api_key)),
            client.post("/events", headers=bearer_headers(finance_credential.api_key)),
        ]
        for response in forbidden:
            assert response.status_code == 403
            assert response.json() == {"detail": "Insufficient permissions."}

        # Wrong HTTP method remains disallowed; dependencies are only on POST.
        assert (
            client.get("/events", headers=bearer_headers(feed_credential.api_key)).status_code
            == 405
        )
        assert (
            client.get(
                "/answers", headers=bearer_headers(finance_credential.api_key)
            ).status_code
            == 405
        )

        # No credentials means 401, never 403 permission leakage.
        for path in ("/events", "/answers", "/whoami"):
            response = client.post(path)
            _assert_generic_401(response)

        # Forged company/role inputs are ignored; only DB rows define principal.
        forged_feed = client.post(
            "/events",
            params={
                "company_id": str(birch.company_id),
                "identity_type": "reader",
                "role": "finance",
            },
            json={
                "company_id": str(birch.company_id),
                "identity_id": str(birch_feed_id),
                "identity_type": "reader",
                "role": "finance",
                "is_platform_admin": True,
            },
            headers={
                **bearer_headers(feed_credential.api_key),
                "X-Company-Id": str(birch.company_id),
                "X-Identity-Type": "reader",
                "X-Role": "finance",
            },
        )
        assert forged_feed.status_code == 200
        assert forged_feed.json() == {
            "identity_id": str(feed_id),
            "company_id": str(acme.company_id),
            "identity_type": "feed",
            "role": None,
            "credential_id": str(feed_credential.credential_id),
        }

        forged_finance = client.post(
            "/answers",
            params={"company_id": str(birch.company_id), "role": "operations"},
            json={
                "company_id": str(birch.company_id),
                "identity_id": str(birch_feed_id),
                "role": "operations",
            },
            headers=bearer_headers(finance_credential.api_key),
        )
        assert forged_finance.status_code == 200
        assert forged_finance.json() == {
            "identity_id": str(finance_id),
            "company_id": str(acme.company_id),
            "identity_type": "reader",
            "role": "finance",
            "credential_id": str(finance_credential.credential_id),
        }

        # Cross-company input cannot turn one company's key into another's.
        cross_company = client.post(
            "/whoami",
            json={"company_id": str(birch.company_id)},
            headers=bearer_headers(feed_credential.api_key),
        )
        assert cross_company.status_code == 200
        assert cross_company.json()["company_id"] == str(acme.company_id)
        assert cross_company.json()["identity_id"] == str(feed_id)
        assert birch_feed_credential.api_key != feed_credential.api_key
        assert str(birch.company_id) != str(acme.company_id)


@pytest.mark.parametrize("bad_hmac_secret", [None, "short"])
def test_unconfigured_or_weak_hmac_secret_fails_closed_with_generic_401(
    committed_engine: Engine,
    session_factory: sessionmaker[Session],
    bad_hmac_secret: str | None,
) -> None:
    del committed_engine
    good_settings = make_stage2_settings(
        credential_last_used_update_interval_seconds=0
    )
    result = provision_test_company(session_factory, good_settings)
    feed_key = result.identities[0].credential.api_key
    broken_settings = make_stage2_settings(
        credential_hmac_secret=bad_hmac_secret,
        credential_last_used_update_interval_seconds=0,
    )
    test_app = build_protected_test_app(session_factory, broken_settings)
    with TestClient(test_app) as client:
        response = client.post("/whoami", headers=bearer_headers(feed_key))
        _assert_generic_401(response, feed_key)
