"""Stage 2 admin API, provisioning, and platform-admin security tests."""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.cli.credentials import main as cli_main
from app.core.credentials import (
    derive_credential_hash,
    generate_api_credential,
    parse_api_key,
)
from app.core.security import utc_now
from app.db.models import ApiCredential, Company, Identity
from app.services import company_provisioning
from app.services.company_provisioning import CompanySlugAlreadyExistsError
from tests.fixtures.stage2 import (
    HMAC_SECRET,
    PLATFORM_ADMIN_KEY,
    admin_headers,
    bearer_headers,
    build_admin_test_app,
    build_protected_test_app,
    make_stage2_settings,
    provision_test_company,
)

API_KEY_RE = re.compile(r"synq_[0-9a-f-]{36}\.[A-Za-z0-9_-]{43}")
EXPECTED_IDENTITIES = (
    ("feed", None),
    ("reader", "operations"),
    ("reader", "finance"),
)


def _parse_dt(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _table_counts(session_factory: sessionmaker[Session]) -> tuple[int, int, int]:
    with session_factory() as session:
        return (
            session.execute(select(func.count()).select_from(Company)).scalar_one(),
            session.execute(select(func.count()).select_from(Identity)).scalar_one(),
            session.execute(
                select(func.count()).select_from(ApiCredential)
            ).scalar_one(),
        )


def _credential_snapshot(
    session_factory: sessionmaker[Session],
) -> list[tuple[object, ...]]:
    with session_factory() as session:
        rows = session.execute(select(ApiCredential)).scalars().all()
        return sorted(
            (
                row.id,
                row.identity_id,
                row.key_id,
                bytes(row.credential_hash),
                row.created_at,
                row.expires_at,
                row.revoked_at,
                row.last_used_at,
            )
            for row in rows
        )


def test_admin_api_provisions_company_identities_and_one_time_keys(
    committed_engine: Engine,
    session_factory: sessionmaker[Session],
) -> None:
    del committed_engine
    settings = make_stage2_settings(
        credential_default_ttl_days=30,
        credential_last_used_update_interval_seconds=0,
    )
    test_app = build_admin_test_app(session_factory, settings)
    before = utc_now()

    with TestClient(test_app) as client:
        response = client.post(
            "/admin/companies",
            headers=admin_headers(),
            json={"name": "Acme Manufacturing", "slug": "acme-manufacturing"},
        )
    after = utc_now()

    assert response.status_code == 201
    body = response.json()
    assert set(body) == {
        "company_id",
        "company_name",
        "company_slug",
        "identities",
    }
    assert body["company_name"] == "Acme Manufacturing"
    assert body["company_slug"] == "acme-manufacturing"
    assert UUID(body["company_id"])
    assert "credential_hash" not in response.text
    assert len(body["identities"]) == 3
    assert [(item["identity_type"], item["role"]) for item in body["identities"]] == list(
        EXPECTED_IDENTITIES
    )
    assert [item["identity_name"] for item in body["identities"]] == [
        "Acme Manufacturing Feed",
        "Acme Manufacturing Operations",
        "Acme Manufacturing Finance",
    ]

    api_keys: list[str] = []
    for item in body["identities"]:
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
        assert UUID(item["identity_id"])
        assert UUID(item["credential_id"])
        assert UUID(item["key_id"])
        parsed = parse_api_key(item["api_key"])
        assert parsed is not None
        assert str(parsed.key_id) == item["key_id"]
        expires_at = _parse_dt(item["expires_at"])
        assert expires_at.tzinfo is not None
        assert expires_at.utcoffset() == timedelta(0)
        assert before + timedelta(days=30) - timedelta(seconds=5) <= expires_at
        assert expires_at <= after + timedelta(days=30) + timedelta(seconds=5)
        api_keys.append(item["api_key"])
    assert len(set(api_keys)) == 3

    with session_factory() as session:
        companies = session.execute(select(Company)).scalars().all()
        assert len(companies) == 1
        company = companies[0]
        assert str(company.id) == body["company_id"]
        assert company.name == "Acme Manufacturing"
        assert company.slug == "acme-manufacturing"
        assert company.created_at.tzinfo is not None

        identities = session.execute(
            select(Identity).where(Identity.company_id == company.id)
        ).scalars().all()
        assert len(identities) == 3
        by_name = {identity.identity_name: identity for identity in identities}
        assert set(by_name) == {
            "Acme Manufacturing Feed",
            "Acme Manufacturing Operations",
            "Acme Manufacturing Finance",
        }
        for item in body["identities"]:
            row = by_name[item["identity_name"]]
            assert str(row.id) == item["identity_id"]
            assert row.identity_type == item["identity_type"]
            assert row.role == item["role"]
            assert row.is_active is True

        credentials = session.execute(select(ApiCredential)).scalars().all()
        assert len(credentials) == 3
        by_id = {str(row.id): row for row in credentials}
        for item in body["identities"]:
            row = by_id[item["credential_id"]]
            assert str(row.identity_id) == item["identity_id"]
            assert str(row.key_id) == item["key_id"]
            assert len(row.credential_hash) == 32
            assert row.credential_hash == derive_credential_hash(
                item["api_key"], HMAC_SECRET
            )
            assert row.credential_hash != item["api_key"].encode("utf-8")
            assert row.expires_at == _parse_dt(item["expires_at"])
            assert row.revoked_at is None
            assert row.created_at.tzinfo is not None

        raw_credential_rows = session.execute(
            text("SELECT row_to_json(c)::text FROM api_credentials c")
        ).scalars().all()
        joined = "".join(raw_credential_rows)
        for item in body["identities"]:
            assert item["api_key"] not in joined
            assert item["api_key"].split(".", 1)[1] not in joined

    protected_app = build_protected_test_app(session_factory, settings)
    with TestClient(protected_app) as client:
        for item in body["identities"]:
            whoami = client.post(
                "/whoami", headers=bearer_headers(item["api_key"])
            )
            assert whoami.status_code == 200
            assert whoami.json()["identity_id"] == item["identity_id"]
            assert whoami.json()["company_id"] == body["company_id"]
            assert whoami.json()["credential_id"] == item["credential_id"]


def test_admin_api_custom_identity_names_and_privilege_fields_rejected(
    committed_engine: Engine,
    session_factory: sessionmaker[Session],
) -> None:
    del committed_engine
    settings = make_stage2_settings()
    test_app = build_admin_test_app(session_factory, settings)

    with TestClient(test_app) as client:
        for extra in (
            {"identity_type": "reader"},
            {"role": "finance"},
            {"identities": []},
            {"is_platform_admin": True},
        ):
            response = client.post(
                "/admin/companies",
                headers=admin_headers(),
                json={"name": "Bad", "slug": "bad", **extra},
            )
            assert response.status_code == 422
        invalid_slugs = [
            {"name": "Bad", "slug": "Bad Slug"},
            {"name": "Bad", "slug": "bad_slug"},
            {"name": "Bad", "slug": "-bad"},
            {"name": "Bad", "slug": "bad-"},
        ]
        for payload in invalid_slugs:
            response = client.post(
                "/admin/companies", headers=admin_headers(), json=payload
            )
            assert response.status_code == 422
        assert _table_counts(session_factory) == (0, 0, 0)

        response = client.post(
            "/admin/companies",
            headers=admin_headers(),
            json={
                "name": "Acme",
                "slug": "acme",
                "feed_identity_name": "Ingest Gateway",
                "operations_identity_name": "Operations Team",
                "finance_identity_name": "Finance Team",
            },
        )
        assert response.status_code == 201
        identities = response.json()["identities"]
        assert [
            (item["identity_name"], item["identity_type"], item["role"])
            for item in identities
        ] == [
            ("Ingest Gateway", "feed", None),
            ("Operations Team", "reader", "operations"),
            ("Finance Team", "reader", "finance"),
        ]

    with session_factory() as session:
        rows = session.execute(
            select(Identity.identity_name, Identity.identity_type, Identity.role)
            .order_by(Identity.identity_name)
        ).all()
        assert {(row.identity_name, row.identity_type, row.role) for row in rows} == {
            ("Ingest Gateway", "feed", None),
            ("Operations Team", "reader", "operations"),
            ("Finance Team", "reader", "finance"),
        }


def test_admin_api_rejects_missing_wrong_and_company_credentials(
    committed_engine: Engine,
    session_factory: sessionmaker[Session],
) -> None:
    del committed_engine
    settings = make_stage2_settings()
    acme = provision_test_company(session_factory, settings)
    company_keys = [item.credential.api_key for item in acme.identities]
    test_app = build_admin_test_app(session_factory, settings)
    baseline_counts = _table_counts(session_factory)

    with TestClient(test_app) as client:
        failures = [
            client.post(
                "/admin/companies",
                json={"name": "Intruder", "slug": "intruder"},
            ),
            client.post(
                "/admin/companies",
                headers=admin_headers("wrong-admin-key-0123456789abcdef"),
                json={"name": "Intruder", "slug": "intruder"},
            ),
            client.post(
                "/admin/companies",
                headers=admin_headers(PLATFORM_ADMIN_KEY + "x"),
                json={"name": "Intruder", "slug": "intruder"},
            ),
            client.post(
                "/admin/companies",
                headers=bearer_headers("wrong-admin-key-0123456789abcdef"),
                json={"name": "Intruder", "slug": "intruder"},
            ),
            client.post(
                "/admin/companies",
                headers=bearer_headers(company_keys[0]),
                json={"name": "Intruder", "slug": "intruder"},
            ),
            client.post(
                "/admin/companies",
                headers=bearer_headers(company_keys[2]),
                json={"name": "Intruder", "slug": "intruder"},
            ),
        ]
        for response in failures:
            assert response.status_code == 401
            assert response.json() == {
                "detail": "Platform administrator authentication failed."
            }
            for secret in (
                PLATFORM_ADMIN_KEY,
                "wrong-admin-key-0123456789abcdef",
                *company_keys,
            ):
                assert secret not in response.text

        assert _table_counts(session_factory) == baseline_counts
        assert client.post(
            "/admin/companies",
            headers=admin_headers(),
            json={"name": "Brand New", "slug": "brand-new"},
        ).status_code == 201
        assert client.post(
            "/admin/companies",
            headers={"Authorization": f"Bearer {PLATFORM_ADMIN_KEY}"},
            json={"name": "Bearer Admin", "slug": "bearer-admin"},
        ).status_code == 201
        assert _table_counts(session_factory) == (
            baseline_counts[0] + 2,
            baseline_counts[1] + 6,
            baseline_counts[2] + 6,
        )

    with session_factory() as session:
        stored_hashes = {
            bytes(row.credential_hash)
            for row in session.execute(select(ApiCredential)).scalars().all()
        }
    assert derive_credential_hash(PLATFORM_ADMIN_KEY, HMAC_SECRET) not in stored_hashes


def test_platform_admin_key_is_never_a_company_identity_even_when_key_shaped(
    committed_engine: Engine,
    session_factory: sessionmaker[Session],
) -> None:
    del committed_engine
    fake_admin_key = generate_api_credential(HMAC_SECRET).api_key
    settings = make_stage2_settings(platform_admin_api_key=fake_admin_key)
    admin_app = build_admin_test_app(session_factory, settings)
    with TestClient(admin_app) as client:
        created = client.post(
            "/admin/companies",
            headers=admin_headers(fake_admin_key),
            json={"name": "Acme", "slug": "acme"},
        )
        assert created.status_code == 201
        assert _table_counts(session_factory) == (1, 3, 3)

    protected_app = build_protected_test_app(session_factory, settings)
    with TestClient(protected_app) as client:
        response = client.post(
            "/whoami", headers=bearer_headers(fake_admin_key)
        )
        assert response.status_code == 401
        assert response.json() == {"detail": "Authentication failed."}
        assert fake_admin_key not in response.text

    with session_factory() as session:
        stored_hashes = {
            bytes(row.credential_hash)
            for row in session.execute(select(ApiCredential)).scalars().all()
        }
    assert derive_credential_hash(fake_admin_key, HMAC_SECRET) not in stored_hashes


@pytest.mark.parametrize("admin_key", [None, "short-admin-key"])
def test_unconfigured_or_weak_platform_admin_key_fails_closed(
    committed_engine: Engine,
    session_factory: sessionmaker[Session],
    admin_key: str | None,
) -> None:
    del committed_engine
    settings = make_stage2_settings(platform_admin_api_key=admin_key)
    test_app = build_admin_test_app(session_factory, settings)
    with TestClient(test_app) as client:
        for headers in (
            {},
            admin_headers(),
            admin_headers("short-admin-key"),
        ):
            response = client.post(
                "/admin/companies",
                headers=headers,
                json={"name": "Acme", "slug": "acme"},
            )
            assert response.status_code == 503
            assert response.json() == {
                "detail": "Platform administration is not configured."
            }
    assert _table_counts(session_factory) == (0, 0, 0)


def test_duplicate_slug_returns_409_without_rotating_or_adding_credentials(
    committed_engine: Engine,
    session_factory: sessionmaker[Session],
) -> None:
    del committed_engine
    settings = make_stage2_settings(
        credential_last_used_update_interval_seconds=0
    )
    test_app = build_admin_test_app(session_factory, settings)

    with TestClient(test_app) as client:
        created = client.post(
            "/admin/companies",
            headers=admin_headers(),
            json={"name": "Acme Manufacturing", "slug": "acme-manufacturing"},
        )
        assert created.status_code == 201
        original_keys = [
            item["api_key"] for item in created.json()["identities"]
        ]

    snapshot = _credential_snapshot(session_factory)
    with TestClient(test_app) as client:
        duplicate = client.post(
            "/admin/companies",
            headers=admin_headers(),
            json={
                "name": "Different Legal Name",
                "slug": "acme-manufacturing",
                "feed_identity_name": "Other Feed",
            },
        )
        assert duplicate.status_code == 409
        assert duplicate.json() == {
            "detail": "A company with this slug already exists."
        }
        for key in original_keys:
            assert key not in duplicate.text
    assert _table_counts(session_factory) == (1, 3, 3)
    assert _credential_snapshot(session_factory) == snapshot

    with pytest.raises(CompanySlugAlreadyExistsError):
        provision_test_company(
            session_factory,
            settings,
            name="Another Name",
            slug="acme-manufacturing",
        )
    assert _table_counts(session_factory) == (1, 3, 3)
    assert _credential_snapshot(session_factory) == snapshot

    with session_factory() as session:
        company = session.execute(select(Company)).scalar_one()
        assert company.name == "Acme Manufacturing"
        assert company.slug == "acme-manufacturing"

    protected_app = build_protected_test_app(session_factory, settings)
    with TestClient(protected_app) as client:
        for key in original_keys:
            whoami = client.post("/whoami", headers=bearer_headers(key))
            assert whoami.status_code == 200
            assert whoami.json()["company_id"] == created.json()["company_id"]


def test_provisioning_rolls_back_all_rows_on_mid_transaction_failure(
    committed_engine: Engine,
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    del committed_engine
    settings = make_stage2_settings()
    baseline = provision_test_company(session_factory, settings)
    baseline_snapshot = _credential_snapshot(session_factory)
    assert _table_counts(session_factory) == (1, 3, 3)

    original = company_provisioning.issue_credential
    calls = 0

    def failing_issue(session, identity_id, hmac_secret, *, expires_at):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("simulated credential issuance failure")
        return original(session, identity_id, hmac_secret, expires_at=expires_at)

    monkeypatch.setattr(company_provisioning, "issue_credential", failing_issue)

    with pytest.raises(RuntimeError, match="simulated credential"):
        provision_test_company(
            session_factory,
            settings,
            name="Birch Holdings",
            slug="birch-holdings",
        )

    assert calls == 2
    assert _table_counts(session_factory) == (1, 3, 3)
    assert _credential_snapshot(session_factory) == baseline_snapshot
    with session_factory() as session:
        slugs = session.execute(select(Company.slug)).scalars().all()
        assert slugs == ["acme-manufacturing"]

    protected_app = build_protected_test_app(session_factory, settings)
    with TestClient(protected_app) as client:
        still_valid = client.post(
            "/whoami",
            headers=bearer_headers(baseline.identities[0].credential.api_key),
        )
        assert still_valid.status_code == 200


def test_admin_api_and_cli_share_the_same_provisioning_service(
    committed_engine: Engine,
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    del committed_engine
    settings = make_stage2_settings()
    calls: list[str] = []
    original = company_provisioning.provision_company

    def spy(session_factory_arg, request, hmac_secret, settings_arg, **kwargs):
        calls.append(request.slug)
        return original(
            session_factory_arg, request, hmac_secret, settings_arg, **kwargs
        )

    monkeypatch.setattr(company_provisioning, "provision_company", spy)

    admin_app = build_admin_test_app(session_factory, settings)
    with TestClient(admin_app) as client:
        api_response = client.post(
            "/admin/companies",
            headers=admin_headers(),
            json={"name": "Acme Manufacturing", "slug": "acme-manufacturing"},
        )
        assert api_response.status_code == 201
    api_keys = [item["api_key"] for item in api_response.json()["identities"]]

    capsys.readouterr()
    exit_code = cli_main(
        ["provision", "--name", "Birch Holdings", "--slug", "birch-holdings"],
        session_factory=session_factory,
        settings=settings,
    )
    captured = capsys.readouterr()
    assert exit_code == 0
    assert captured.err == ""
    assert "SENSITIVE" in captured.out
    assert "shown ONCE" in captured.out
    cli_keys = API_KEY_RE.findall(captured.out)
    assert len(cli_keys) == 3
    assert len(set(cli_keys)) == 3
    assert "credential_hash" not in captured.out
    assert calls == ["acme-manufacturing", "birch-holdings"]
    assert _table_counts(session_factory) == (2, 6, 6)

    with session_factory() as session:
        stored = {
            row.key_id: bytes(row.credential_hash)
            for row in session.execute(select(ApiCredential)).scalars().all()
        }
    for key in api_keys + cli_keys:
        parsed = parse_api_key(key)
        assert parsed is not None
        assert stored[parsed.key_id] == derive_credential_hash(key, HMAC_SECRET)

    capsys.readouterr()
    duplicate_exit = cli_main(
        ["provision", "--name", "Birch Again", "--slug", "birch-holdings"],
        session_factory=session_factory,
        settings=settings,
    )
    duplicate_captured = capsys.readouterr()
    assert duplicate_exit == 1
    assert "already exists" in duplicate_captured.err
    assert "SENSITIVE" not in duplicate_captured.out
    assert calls == ["acme-manufacturing", "birch-holdings", "birch-holdings"]
    assert _table_counts(session_factory) == (2, 6, 6)


def test_admin_api_non_expiring_policy_and_explicit_expiration(
    committed_engine: Engine,
    session_factory: sessionmaker[Session],
) -> None:
    del committed_engine
    disabled_settings = make_stage2_settings(credential_allow_non_expiring=False)
    disabled_app = build_admin_test_app(session_factory, disabled_settings)
    with TestClient(disabled_app) as client:
        rejected = client.post(
            "/admin/companies",
            headers=admin_headers(),
            json={
                "name": "Acme",
                "slug": "acme",
                "non_expiring": True,
            },
        )
        assert rejected.status_code == 400
        assert "Non-expiring credentials are disabled" in rejected.json()["detail"]
        assert _table_counts(session_factory) == (0, 0, 0)

        invalid_expirations = [
            {"credential_expires_at": "2030-01-01T00:00:00"},
            {
                "credential_expires_at": (
                    utc_now() - timedelta(seconds=1)
                ).isoformat()
            },
            {
                "non_expiring": True,
                "credential_expires_at": (
                    utc_now() + timedelta(days=1)
                ).isoformat(),
            },
        ]
        for extra in invalid_expirations:
            response = client.post(
                "/admin/companies",
                headers=admin_headers(),
                json={"name": "Acme", "slug": "acme", **extra},
            )
            assert response.status_code == 422
        assert _table_counts(session_factory) == (0, 0, 0)

    enabled_settings = make_stage2_settings(credential_allow_non_expiring=True)
    enabled_app = build_admin_test_app(session_factory, enabled_settings)
    with TestClient(enabled_app) as client:
        non_expiring = client.post(
            "/admin/companies",
            headers=admin_headers(),
            json={"name": "Never Expires", "slug": "never-expires", "non_expiring": True},
        )
        assert non_expiring.status_code == 201
        assert all(
            item["expires_at"] is None for item in non_expiring.json()["identities"]
        )

        explicit = (utc_now() + timedelta(days=3)).astimezone(
            timezone(timedelta(hours=2))
        )
        expiring = client.post(
            "/admin/companies",
            headers=admin_headers(),
            json={
                "name": "Short Lived",
                "slug": "short-lived",
                "credential_expires_at": explicit.isoformat(),
            },
        )
        assert expiring.status_code == 201
        expected = explicit.astimezone(timezone.utc)
        for item in expiring.json()["identities"]:
            assert _parse_dt(item["expires_at"]) == expected

    with session_factory() as session:
        credentials = session.execute(select(ApiCredential)).scalars().all()
        assert len(credentials) == 6
        non_expiring_ids = {
            UUID(item["credential_id"])
            for item in non_expiring.json()["identities"]
        }
        for row in credentials:
            if row.id in non_expiring_ids:
                assert row.expires_at is None
            else:
                assert row.expires_at == expected
