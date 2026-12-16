"""Stage 2 seed-data safety and two-company isolation tests."""

from __future__ import annotations

import re
from datetime import timedelta
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.credentials import derive_credential_hash, parse_api_key
from app.core.security import utc_now
from app.db.models import ApiCredential, Company, Identity
from app.services import company_provisioning
from app.services.authentication_service import (
    AuthenticationError,
    authenticate_api_key,
)
from app.services.company_provisioning import (
    CompanySlugAlreadyExistsError,
    inspect_company,
)
from app.services.credential_service import list_credentials
from scripts import seed_data
from scripts.seed_data import (
    SEED_COMPANY_NAME,
    SEED_COMPANY_SLUG,
    SeedDataError,
    SeedEnvironmentError,
    ensure_seed_environment,
    format_seed_output,
    seed_demo_data,
)
from tests.fixtures.stage2 import (
    HMAC_SECRET,
    bearer_headers,
    build_admin_test_app,
    build_protected_test_app,
    make_stage2_settings,
    provision_test_company,
)

API_KEY_RE = re.compile(r"synq_[0-9a-f-]{36}\.[A-Za-z0-9_-]{43}")
EXPECTED_SEED_IDENTITIES = {
    "Synq Demo Feed": ("feed", None),
    "Synq Demo Operations": ("reader", "operations"),
    "Synq Demo Finance": ("reader", "finance"),
}


def _counts(session_factory: sessionmaker[Session]) -> tuple[int, int, int]:
    with session_factory() as session:
        return (
            session.execute(select(func.count()).select_from(Company)).scalar_one(),
            session.execute(select(func.count()).select_from(Identity)).scalar_one(),
            session.execute(
                select(func.count()).select_from(ApiCredential)
            ).scalar_one(),
        )


def _snapshot(session_factory: sessionmaker[Session]) -> tuple[list, list, list]:
    with session_factory() as session:
        companies = [
            (row.id, row.name, row.slug, row.created_at)
            for row in session.execute(
                select(Company).order_by(Company.id)
            ).scalars().all()
        ]
        identities = [
            (
                row.id,
                row.company_id,
                row.identity_name,
                row.identity_type,
                row.role,
                row.is_active,
                row.created_at,
            )
            for row in session.execute(
                select(Identity).order_by(Identity.id)
            ).scalars().all()
        ]
        credentials = [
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
            for row in session.execute(
                select(ApiCredential).order_by(ApiCredential.id)
            ).scalars().all()
        ]
    return companies, identities, credentials


def _map(result):
    return {
        (item.identity_type, item.role): (item.identity_id, item.credential)
        for item in result.identities
    }


def _auth_ok(
    session_factory: sessionmaker[Session],
    api_key: str,
    settings,
    now,
):
    with session_factory() as session:
        principal = authenticate_api_key(
            session, api_key, HMAC_SECRET, settings, now=now
        )
        session.commit()
        return principal


def _auth_fails(
    session_factory: sessionmaker[Session],
    api_key: str,
    settings,
    now,
) -> None:
    with session_factory() as session:
        with pytest.raises(AuthenticationError):
            authenticate_api_key(session, api_key, HMAC_SECRET, settings, now=now)


@pytest.mark.parametrize("environment", ["production", "prod", "staging", ""])
def test_seed_environment_is_restricted_before_any_database_work(
    committed_engine: Engine,
    session_factory: sessionmaker[Session],
    environment: str,
) -> None:
    del committed_engine
    settings = make_stage2_settings(app_env=environment)
    with pytest.raises(SeedEnvironmentError, match="Seed data is disabled"):
        ensure_seed_environment(settings)
    with pytest.raises(SeedEnvironmentError, match="Seed data is disabled"):
        seed_demo_data(
            session_factory,
            settings,
            hmac_secret=HMAC_SECRET,
        )
    assert _counts(session_factory) == (0, 0, 0)


@pytest.mark.parametrize(
    "environment", ["development", "local", "test", "testing", " Development "]
)
def test_seed_environment_allowlist_accepts_only_explicit_non_production_values(
    environment: str,
) -> None:
    ensure_seed_environment(make_stage2_settings(app_env=environment))


def test_seed_main_refuses_production_without_touching_database(
    committed_engine: Engine,
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    del committed_engine
    production_settings = make_stage2_settings(app_env="production")
    monkeypatch.setattr(seed_data, "get_settings", lambda: production_settings)
    capsys.readouterr()

    exit_code = seed_data.main()
    captured = capsys.readouterr()
    assert exit_code == 1
    assert captured.out == ""
    assert "Seed data is disabled" in captured.err
    assert "production" in captured.err
    assert _counts(session_factory) == (0, 0, 0)


def test_seed_data_creates_verifiable_records_and_prints_new_keys_once(
    committed_engine: Engine,
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    del committed_engine
    settings = make_stage2_settings(
        app_env="test",
        credential_default_ttl_days=30,
        credential_last_used_update_interval_seconds=0,
    )
    base = utc_now().replace(microsecond=0)
    calls: list[str] = []
    original_provision = company_provisioning.provision_company

    def spy(session_factory_arg, request, hmac_secret, settings_arg, **kwargs):
        calls.append(request.slug)
        return original_provision(
            session_factory_arg, request, hmac_secret, settings_arg, **kwargs
        )

    monkeypatch.setattr(company_provisioning, "provision_company", spy)

    result = seed_demo_data(
        session_factory,
        settings,
        hmac_secret=HMAC_SECRET,
        now=base,
    )

    assert calls == [SEED_COMPANY_SLUG]
    assert result.created is True
    assert len(result.new_credentials) == 3
    assert result.inspection.company_name == SEED_COMPANY_NAME
    assert result.inspection.company_slug == SEED_COMPANY_SLUG
    assert {item.identity_name for item in result.inspection.identities} == set(
        EXPECTED_SEED_IDENTITIES
    )

    new_by_name = {
        item.identity_name: item for item in result.new_credentials
    }
    assert set(new_by_name) == set(EXPECTED_SEED_IDENTITIES)
    for identity_name, (identity_type, role) in EXPECTED_SEED_IDENTITIES.items():
        item = new_by_name[identity_name]
        assert item.identity_type == identity_type
        assert item.role == role
        parsed = parse_api_key(item.credential.api_key)
        assert parsed is not None
        assert parsed.key_id == item.credential.key_id
        assert item.credential.expires_at == base + timedelta(days=30)

    # Direct database verification of the seed invariants.
    with session_factory() as session:
        companies = session.execute(select(Company)).scalars().all()
        assert len(companies) == 1
        company = companies[0]
        assert str(company.id) == str(result.inspection.company_id)
        assert company.name == SEED_COMPANY_NAME
        assert company.slug == SEED_COMPANY_SLUG

        identities = session.execute(
            select(Identity).where(Identity.company_id == company.id)
        ).scalars().all()
        assert len(identities) == 3
        identity_by_name = {row.identity_name: row for row in identities}
        assert set(identity_by_name) == set(EXPECTED_SEED_IDENTITIES)
        for identity_name, (identity_type, role) in EXPECTED_SEED_IDENTITIES.items():
            row = identity_by_name[identity_name]
            assert row.identity_type == identity_type
            assert row.role == role
            assert row.is_active is True

        credentials = session.execute(select(ApiCredential)).scalars().all()
        assert len(credentials) == 3
        credential_by_key_id = {row.key_id: row for row in credentials}
        assert len(credential_by_key_id) == 3
        assert len({row.identity_id for row in credentials}) == 3
        inspection_ids = {
            item.identity_name: item.identity_id
            for item in result.inspection.identities
        }
        for item in result.new_credentials:
            row = credential_by_key_id[item.credential.key_id]
            assert row.identity_id == inspection_ids[item.identity_name]
            assert len(row.credential_hash) == 32
            assert row.credential_hash == derive_credential_hash(
                item.credential.api_key, HMAC_SECRET
            )
            assert row.credential_hash != item.credential.api_key.encode("utf-8")
            assert row.expires_at == base + timedelta(days=30)
            assert row.revoked_at is None
            assert row.created_at.tzinfo is not None

        raw_rows = session.execute(
            text("SELECT row_to_json(c)::text FROM api_credentials c")
        ).scalars().all()
        joined_rows = "".join(raw_rows)
        for item in result.new_credentials:
            assert item.credential.api_key not in joined_rows
            assert item.credential.api_key.split(".", 1)[1] not in joined_rows

    output = format_seed_output(result)
    assert "Seed data created." in output
    assert "SENSITIVE" in output
    assert "shown ONCE" in output
    assert "cannot be recovered" in output
    assert output.count("api_key=") == 3
    for item in result.new_credentials:
        assert output.count(item.credential.api_key) == 1
        assert str(item.credential.credential_id) in output
        assert str(item.credential.key_id) in output
    with session_factory() as session:
        for row in session.execute(select(ApiCredential)).scalars().all():
            assert row.credential_hash.hex() not in output
    assert "credential_hash" not in output
    for item in result.new_credentials:
        assert item.credential.api_key not in repr(result)
        assert item.credential.api_key not in repr(result.inspection)

    inspection_ids = {
        item.identity_name: item.identity_id
        for item in result.inspection.identities
    }
    for item in result.new_credentials:
        principal = _auth_ok(
            session_factory,
            item.credential.api_key,
            settings,
            base + timedelta(minutes=1),
        )
        assert principal.identity_id == inspection_ids[item.identity_name]


def test_seed_repeat_is_idempotent_preserves_rows_and_never_redisplays_keys(
    committed_engine: Engine,
    session_factory: sessionmaker[Session],
) -> None:
    del committed_engine
    settings = make_stage2_settings(
        app_env="test",
        credential_default_ttl_days=30,
        credential_last_used_update_interval_seconds=0,
    )
    base = utc_now().replace(microsecond=0)
    first = seed_demo_data(
        session_factory,
        settings,
        hmac_secret=HMAC_SECRET,
        now=base,
    )
    first_keys = [item.credential.api_key for item in first.new_credentials]
    snapshot_before = _snapshot(session_factory)
    counts_before = _counts(session_factory)
    assert counts_before == (1, 3, 3)

    later = base + timedelta(minutes=5)
    second = seed_demo_data(
        session_factory,
        settings,
        hmac_secret=HMAC_SECRET,
        now=later,
    )

    assert second.created is False
    assert second.new_credentials == ()
    assert second.inspection.company_id == first.inspection.company_id
    assert second.inspection.company_slug == first.inspection.company_slug
    assert {item.identity_id for item in second.inspection.identities} == {
        item.identity_id for item in first.inspection.identities
    }
    assert _snapshot(session_factory) == snapshot_before
    assert _counts(session_factory) == counts_before

    output = format_seed_output(second)
    assert "already present" in output
    assert "existing credentials preserved" in output
    assert "No new API keys" in output
    assert "SENSITIVE" not in output
    assert "api_key=" not in output
    for key in first_keys:
        assert key not in output

    inspection_ids = {
        item.identity_name: item.identity_id
        for item in first.inspection.identities
    }
    for item in first.new_credentials:
        principal = _auth_ok(
            session_factory,
            item.credential.api_key,
            settings,
            later,
        )
        assert principal.identity_id == inspection_ids[item.identity_name]


def test_seed_rerun_fails_verification_without_rotating_revoked_credential(
    committed_engine: Engine,
    session_factory: sessionmaker[Session],
) -> None:
    del committed_engine
    settings = make_stage2_settings(
        app_env="test",
        credential_default_ttl_days=30,
        credential_last_used_update_interval_seconds=0,
    )
    base = utc_now().replace(microsecond=0)
    first = seed_demo_data(
        session_factory,
        settings,
        hmac_secret=HMAC_SECRET,
        now=base,
    )
    feed_item = next(
        item for item in first.new_credentials if item.identity_type == "feed"
    )
    from app.services.credential_service import revoke_credential

    revoke_credential(
        session_factory,
        credential_id=feed_item.credential.credential_id,
        now=base + timedelta(minutes=1),
    )
    snapshot = _snapshot(session_factory)
    assert _counts(session_factory) == (1, 3, 3)

    with pytest.raises(SeedDataError, match="no active credential"):
        seed_demo_data(
            session_factory,
            settings,
            hmac_secret=HMAC_SECRET,
            now=base + timedelta(minutes=2),
        )

    assert _snapshot(session_factory) == snapshot
    assert _counts(session_factory) == (1, 3, 3)
    _auth_fails(
        session_factory,
        feed_item.credential.api_key,
        settings,
        base + timedelta(minutes=3),
    )


def test_seed_verification_rejects_missing_identity_without_creating_rows(
    committed_engine: Engine,
    session_factory: sessionmaker[Session],
) -> None:
    del committed_engine
    settings = make_stage2_settings(
        app_env="test",
        credential_default_ttl_days=30,
        credential_last_used_update_interval_seconds=0,
    )
    base = utc_now().replace(microsecond=0)
    first = seed_demo_data(
        session_factory,
        settings,
        hmac_secret=HMAC_SECRET,
        now=base,
    )
    finance_item = next(
        item
        for item in first.new_credentials
        if item.identity_name == "Synq Demo Finance"
    )
    finance_identity_id = next(
        item.identity_id
        for item in first.inspection.identities
        if item.identity_name == "Synq Demo Finance"
    )
    with session_factory() as session, session.begin():
        session.execute(
            delete(ApiCredential).where(
                ApiCredential.id == finance_item.credential.credential_id
            )
        )
        session.execute(
            delete(Identity).where(Identity.id == finance_identity_id)
        )

    snapshot = _snapshot(session_factory)
    assert _counts(session_factory) == (1, 2, 2)

    with pytest.raises(SeedDataError, match="missing expected identities"):
        seed_demo_data(
            session_factory,
            settings,
            hmac_secret=HMAC_SECRET,
            now=base + timedelta(minutes=1),
        )

    assert _snapshot(session_factory) == snapshot
    assert _counts(session_factory) == (1, 2, 2)


def test_seed_main_entrypoint_outputs_new_keys_once_and_is_idempotent(
    committed_engine: Engine,
    db_engine: Engine,
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    del committed_engine
    settings = make_stage2_settings(
        app_env="test",
        credential_default_ttl_days=30,
        credential_last_used_update_interval_seconds=0,
    )
    monkeypatch.setattr(seed_data, "get_settings", lambda: settings)
    monkeypatch.setattr(seed_data, "get_session_factory", lambda: session_factory)
    monkeypatch.setattr(seed_data, "get_engine", lambda: db_engine)
    monkeypatch.setattr(seed_data, "dispose_engine", lambda: None)

    capsys.readouterr()
    first_exit = seed_data.main()
    first_captured = capsys.readouterr()
    assert first_exit == 0
    assert first_captured.err == ""
    assert "Seed data created." in first_captured.out
    assert "SENSITIVE" in first_captured.out
    keys = API_KEY_RE.findall(first_captured.out)
    assert len(keys) == 3
    assert len(set(keys)) == 3
    assert _counts(session_factory) == (1, 3, 3)

    with session_factory() as session:
        stored = {
            row.key_id: bytes(row.credential_hash)
            for row in session.execute(select(ApiCredential)).scalars().all()
        }
    for key in keys:
        parsed = parse_api_key(key)
        assert parsed is not None
        assert stored[parsed.key_id] == derive_credential_hash(key, HMAC_SECRET)

    snapshot = _snapshot(session_factory)
    second_exit = seed_data.main()
    second_captured = capsys.readouterr()
    assert second_exit == 0
    assert second_captured.err == ""
    assert "already present" in second_captured.out
    assert "SENSITIVE" not in second_captured.out
    assert "api_key=" not in second_captured.out
    for key in keys:
        assert key not in second_captured.out
    assert _snapshot(session_factory) == snapshot
    assert _counts(session_factory) == (1, 3, 3)


def test_two_companies_have_isolated_identities_credentials_and_auth(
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
    assert acme.company_id != birch.company_id

    acme_identity_ids = {item.identity_id for item in acme.identities}
    birch_identity_ids = {item.identity_id for item in birch.identities}
    assert acme_identity_ids.isdisjoint(birch_identity_ids)
    acme_credential_ids = {
        item.credential.credential_id for item in acme.identities
    }
    birch_credential_ids = {
        item.credential.credential_id for item in birch.identities
    }
    assert acme_credential_ids.isdisjoint(birch_credential_ids)
    acme_key_ids = {item.credential.key_id for item in acme.identities}
    birch_key_ids = {item.credential.key_id for item in birch.identities}
    assert acme_key_ids.isdisjoint(birch_key_ids)
    acme_keys = {item.credential.api_key for item in acme.identities}
    birch_keys = {item.credential.api_key for item in birch.identities}
    assert acme_keys.isdisjoint(birch_keys)

    with session_factory() as session:
        identity_counts = session.execute(
            select(Company.slug, func.count(Identity.id))
            .join(Identity, Identity.company_id == Company.id)
            .group_by(Company.slug)
            .order_by(Company.slug)
        ).all()
        assert identity_counts == [
            ("acme-manufacturing", 3),
            ("birch-holdings", 3),
        ]
        credential_counts = session.execute(
            select(Company.slug, func.count(ApiCredential.id))
            .select_from(ApiCredential)
            .join(Identity, Identity.id == ApiCredential.identity_id)
            .join(Company, Company.id == Identity.company_id)
            .group_by(Company.slug)
            .order_by(Company.slug)
        ).all()
        assert credential_counts == [
            ("acme-manufacturing", 3),
            ("birch-holdings", 3),
        ]
        acme_hashes = {
            bytes(row.credential_hash)
            for row in session.execute(
                select(ApiCredential)
                .join(Identity, Identity.id == ApiCredential.identity_id)
                .join(Company, Company.id == Identity.company_id)
                .where(Company.slug == "acme-manufacturing")
            ).scalars().all()
        }
        birch_hashes = {
            bytes(row.credential_hash)
            for row in session.execute(
                select(ApiCredential)
                .join(Identity, Identity.id == ApiCredential.identity_id)
                .join(Company, Company.id == Identity.company_id)
                .where(Company.slug == "birch-holdings")
            ).scalars().all()
        }
        assert len(acme_hashes) == 3
        assert len(birch_hashes) == 3
        assert acme_hashes.isdisjoint(birch_hashes)

    acme_inspection = inspect_company(
        session_factory, company_slug="acme-manufacturing"
    )
    birch_inspection = inspect_company(
        session_factory, company_slug="birch-holdings"
    )
    assert {item.identity_id for item in acme_inspection.identities} == (
        acme_identity_ids
    )
    assert {item.identity_id for item in birch_inspection.identities} == (
        birch_identity_ids
    )
    for inspection, expected_identity_ids, other_credential_ids in (
        (acme_inspection, acme_identity_ids, birch_credential_ids),
        (birch_inspection, birch_identity_ids, acme_credential_ids),
    ):
        assert {item.identity_id for item in inspection.identities} == (
            expected_identity_ids
        )
        for identity in inspection.identities:
            assert {
                cred.credential_id for cred in identity.credentials
            }.isdisjoint(other_credential_ids)

    acme_feed_id, acme_feed_credential = _map(acme)[("feed", None)]
    with session_factory() as session:
        acme_feed_credentials = list_credentials(session, acme_feed_id)
    assert [item.credential_id for item in acme_feed_credentials] == [
        acme_feed_credential.credential_id
    ]
    assert {
        item.credential_id for item in acme_feed_credentials
    }.isdisjoint(birch_credential_ids)

    protected_app = build_protected_test_app(session_factory, settings)
    with TestClient(protected_app) as client:
        for company, result in ((acme, acme), (birch, birch)):
            for item in result.identities:
                response = client.post(
                    "/whoami",
                    json={"company_id": str(company.company_id)},
                    headers=bearer_headers(item.credential.api_key),
                )
                assert response.status_code == 200
                assert response.json() == {
                    "identity_id": str(item.identity_id),
                    "company_id": str(company.company_id),
                    "identity_type": item.identity_type,
                    "role": item.role,
                    "credential_id": str(item.credential.credential_id),
                }

        acme_finance_id, acme_finance_credential = _map(acme)[
            ("reader", "finance")
        ]
        birch_feed_id, _ = _map(birch)[("feed", None)]
        forged = client.post(
            "/answers",
            params={"company_id": str(birch.company_id)},
            json={
                "company_id": str(birch.company_id),
                "identity_id": str(birch_feed_id),
            },
            headers=bearer_headers(acme_finance_credential.api_key),
        )
        assert forged.status_code == 200
        assert forged.json() == {
            "identity_id": str(acme_finance_id),
            "company_id": str(acme.company_id),
            "identity_type": "reader",
            "role": "finance",
            "credential_id": str(acme_finance_credential.credential_id),
        }

    admin_app = build_admin_test_app(session_factory, settings)
    with TestClient(admin_app) as client:
        for item in [*acme.identities, *birch.identities]:
            denied = client.post(
                "/admin/companies",
                headers=bearer_headers(item.credential.api_key),
                json={"name": "Denied", "slug": "denied"},
            )
            assert denied.status_code == 401
    assert _counts(session_factory) == (2, 6, 6)

    with pytest.raises(CompanySlugAlreadyExistsError):
        provision_test_company(
            session_factory,
            settings,
            name="Acme Impostor",
            slug="acme-manufacturing",
        )
    assert _counts(session_factory) == (2, 6, 6)
    for item in [*acme.identities, *birch.identities]:
        principal = _auth_ok(
            session_factory,
            item.credential.api_key,
            settings,
            utc_now(),
        )
        expected_company = (
            acme.company_id
            if item.identity_id in acme_identity_ids
            else birch.company_id
        )
        assert principal.company_id == expected_company
