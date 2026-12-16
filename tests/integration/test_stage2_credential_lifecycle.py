"""Stage 2 credential expiration, rotation, grace, and revocation tests."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.credentials import derive_credential_hash, parse_api_key
from app.core.security import utc_now
from app.db.models import ApiCredential, Company, Identity
from app.services import credential_service
from app.services.authentication_service import (
    AuthenticationError,
    authenticate_api_key,
)
from app.services.company_provisioning import CompanyProvisioningInput, provision_company
from app.services.credential_service import (
    CredentialError,
    CredentialExpirationError,
    CredentialNotFoundError,
    IdentityNotFoundError,
    NoActiveCredentialError,
    NonExpiringCredentialsNotAllowedError,
    RotationMode,
    list_credentials,
    revoke_credential,
    rotate_credential,
)
from tests.fixtures.stage2 import (
    HMAC_SECRET,
    make_stage2_settings,
    provision_test_company,
)


def _map(result):
    return {
        (item.identity_type, item.role): (item.identity_id, item.credential)
        for item in result.identities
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


def _identity_credentials(
    session_factory: sessionmaker[Session],
    identity_id,
) -> list[ApiCredential]:
    with session_factory() as session:
        return list(
            session.execute(
                select(ApiCredential)
                .where(ApiCredential.identity_id == identity_id)
                .order_by(ApiCredential.created_at, ApiCredential.id)
            ).scalars().all()
        )


def _auth_ok(
    session_factory: sessionmaker[Session],
    api_key: str,
    settings,
    now: datetime,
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
    now: datetime,
) -> None:
    with session_factory() as session:
        with pytest.raises(AuthenticationError):
            authenticate_api_key(session, api_key, HMAC_SECRET, settings, now=now)


def test_credential_creation_expiration_and_non_expiring_policy(
    committed_engine: Engine,
    session_factory: sessionmaker[Session],
) -> None:
    del committed_engine
    settings = make_stage2_settings(
        credential_default_ttl_days=7,
        credential_allow_non_expiring=False,
        credential_last_used_update_interval_seconds=0,
    )
    base = utc_now().replace(microsecond=0)

    acme = provision_test_company(session_factory, settings, now=base)
    expected_default = base + timedelta(days=7)
    for item in acme.identities:
        assert item.credential.expires_at == expected_default
    with session_factory() as session:
        stored_acme = session.execute(select(ApiCredential)).scalars().all()
        assert len(stored_acme) == 3
        assert {row.expires_at for row in stored_acme} == {expected_default}

    explicit_utc = base + timedelta(days=2)
    explicit_offset = explicit_utc.astimezone(timezone(timedelta(hours=5, minutes=30)))
    birch = provision_test_company(
        session_factory,
        settings,
        name="Birch",
        slug="birch",
        credential_expires_at=explicit_offset,
        now=base,
    )
    for item in birch.identities:
        assert item.credential.expires_at == explicit_utc
        assert item.credential.expires_at is not None
        assert item.credential.expires_at.utcoffset() == timedelta(0)
    birch_feed_id, birch_feed_credential = _map(birch)[("feed", None)]
    rows = _identity_credentials(session_factory, birch_feed_id)
    assert len(rows) == 1
    assert rows[0].expires_at == explicit_utc
    assert rows[0].credential_hash == derive_credential_hash(
        birch_feed_credential.api_key, HMAC_SECRET
    )
    assert rows[0].credential_hash != birch_feed_credential.api_key.encode()
    _auth_ok(
        session_factory,
        birch_feed_credential.api_key,
        settings,
        explicit_utc - timedelta(seconds=1),
    )
    _auth_fails(session_factory, birch_feed_credential.api_key, settings, explicit_utc)
    _auth_fails(
        session_factory,
        birch_feed_credential.api_key,
        settings,
        explicit_utc + timedelta(seconds=1),
    )

    counts_before_invalid = _counts(session_factory)
    with pytest.raises(CredentialExpirationError):
        provision_test_company(
            session_factory,
            settings,
            name="Bad",
            slug="bad-naive",
            credential_expires_at=datetime(2030, 1, 1, 0, 0),
            now=base,
        )
    with pytest.raises(CredentialExpirationError):
        provision_test_company(
            session_factory,
            settings,
            name="Bad",
            slug="bad-past",
            credential_expires_at=base,
            now=base,
        )
    with pytest.raises(NonExpiringCredentialsNotAllowedError):
        provision_test_company(
            session_factory,
            settings,
            name="Bad",
            slug="bad-nonexpiring",
            non_expiring=True,
            now=base,
        )
    with pytest.raises(CredentialExpirationError):
        provision_test_company(
            session_factory,
            settings,
            name="Bad",
            slug="bad-combined",
            non_expiring=True,
            credential_expires_at=base + timedelta(days=1),
            now=base,
        )
    with pytest.raises(ValueError, match="at least 32"):
        provision_company(
            session_factory,
            CompanyProvisioningInput(name="Bad", slug="bad-secret"),
            "short",
            settings,
            now=base,
        )
    assert _counts(session_factory) == counts_before_invalid

    enabled_settings = make_stage2_settings(
        credential_default_ttl_days=7,
        credential_allow_non_expiring=True,
        credential_last_used_update_interval_seconds=0,
    )
    never = provision_test_company(
        session_factory,
        enabled_settings,
        name="Never Expires",
        slug="never-expires",
        non_expiring=True,
        now=base,
    )
    for item in never.identities:
        assert item.credential.expires_at is None
    with session_factory() as session:
        never_ids = {item.credential.credential_id for item in never.identities}
        rows = session.execute(
            select(ApiCredential).where(ApiCredential.id.in_(never_ids))
        ).scalars().all()
        assert len(rows) == 3
        assert all(row.expires_at is None and row.revoked_at is None for row in rows)
    never_feed = _map(never)[("feed", None)][1]
    _auth_ok(
        session_factory,
        never_feed.api_key,
        enabled_settings,
        base + timedelta(days=365 * 50),
    )


def test_grace_rotation_caps_old_expiration_and_never_extends(
    committed_engine: Engine,
    session_factory: sessionmaker[Session],
) -> None:
    del committed_engine
    settings = make_stage2_settings(
        credential_default_ttl_days=30,
        credential_allow_non_expiring=True,
        credential_last_used_update_interval_seconds=0,
        credential_rotation_grace_minutes=15,
    )
    base = utc_now().replace(microsecond=0)

    acme = provision_test_company(
        session_factory,
        settings,
        credential_expires_at=base + timedelta(days=30),
        now=base,
    )
    feed_id, old = _map(acme)[("feed", None)]
    old_hash = _identity_credentials(session_factory, feed_id)[0].credential_hash
    rotate_now = base + timedelta(hours=1)
    deadline = rotate_now + timedelta(minutes=15)

    result = rotate_credential(
        session_factory,
        identity_id=feed_id,
        hmac_secret=HMAC_SECRET,
        settings=settings,
        mode="grace",
        now=rotate_now,
    )
    new = result.new_credential
    assert result.mode is RotationMode.GRACE
    assert result.previous.credential_id == old.credential_id
    assert result.previous.key_id == old.key_id
    assert result.previous.expires_at == deadline
    assert result.previous.revoked_at is None
    assert new.credential_id != old.credential_id
    assert new.key_id != old.key_id
    assert new.api_key != old.api_key
    assert parse_api_key(new.api_key) is not None
    assert new.expires_at == rotate_now + timedelta(days=30)
    assert old.api_key not in repr(result)
    assert new.api_key not in repr(result)

    rows = _identity_credentials(session_factory, feed_id)
    assert len(rows) == 2
    by_id = {row.id: row for row in rows}
    old_row = by_id[old.credential_id]
    new_row = by_id[new.credential_id]
    assert old_row.expires_at == deadline
    assert old_row.revoked_at is None
    assert old_row.credential_hash == old_hash
    assert new_row.expires_at == rotate_now + timedelta(days=30)
    assert new_row.revoked_at is None
    assert new_row.credential_hash == derive_credential_hash(
        new.api_key, HMAC_SECRET
    )

    _auth_ok(
        session_factory,
        old.api_key,
        settings,
        deadline - timedelta(seconds=1),
    )
    _auth_fails(session_factory, old.api_key, settings, deadline)
    _auth_fails(
        session_factory,
        old.api_key,
        settings,
        deadline + timedelta(seconds=1),
    )
    _auth_ok(
        session_factory,
        new.api_key,
        settings,
        deadline + timedelta(days=1),
    )

    # An earlier existing expiration is never extended by grace mode.
    birch = provision_test_company(
        session_factory,
        settings,
        name="Birch",
        slug="birch",
        credential_expires_at=base + timedelta(minutes=3),
        now=base,
    )
    birch_id, birch_old = _map(birch)[("feed", None)]
    birch_result = rotate_credential(
        session_factory,
        identity_id=birch_id,
        hmac_secret=HMAC_SECRET,
        settings=settings,
        mode="grace",
        now=base,
    )
    assert birch_result.previous.expires_at == base + timedelta(minutes=3)
    assert birch_result.new_credential.expires_at == base + timedelta(days=30)
    _auth_ok(
        session_factory,
        birch_old.api_key,
        settings,
        base + timedelta(minutes=3) - timedelta(seconds=1),
    )
    _auth_fails(
        session_factory,
        birch_old.api_key,
        settings,
        base + timedelta(minutes=3),
    )

    # A non-expiring old credential receives exactly the grace deadline.
    cedar = provision_test_company(
        session_factory,
        settings,
        name="Cedar",
        slug="cedar",
        non_expiring=True,
        now=base,
    )
    cedar_id, cedar_old = _map(cedar)[("feed", None)]
    assert cedar_old.expires_at is None
    cedar_rotate_now = base + timedelta(minutes=10)
    cedar_result = rotate_credential(
        session_factory,
        identity_id=cedar_id,
        hmac_secret=HMAC_SECRET,
        settings=settings,
        mode="grace",
        now=cedar_rotate_now,
    )
    cedar_deadline = cedar_rotate_now + timedelta(minutes=15)
    assert cedar_result.previous.expires_at == cedar_deadline
    assert cedar_result.new_credential.expires_at == (
        cedar_rotate_now + timedelta(days=30)
    )
    _auth_ok(
        session_factory,
        cedar_old.api_key,
        settings,
        cedar_deadline - timedelta(seconds=1),
    )
    _auth_fails(session_factory, cedar_old.api_key, settings, cedar_deadline)

    # Explicit expiration for the new credential is honored on rotation.
    dune = provision_test_company(
        session_factory,
        settings,
        name="Dune",
        slug="dune",
        now=base,
    )
    dune_id, dune_old = _map(dune)[("feed", None)]
    explicit_new = base + timedelta(days=5)
    dune_result = rotate_credential(
        session_factory,
        identity_id=dune_id,
        hmac_secret=HMAC_SECRET,
        settings=settings,
        mode="grace",
        expires_at=explicit_new,
        now=base,
    )
    assert dune_result.new_credential.expires_at == explicit_new
    assert dune_result.previous.expires_at == base + timedelta(minutes=15)
    assert dune_result.previous.key_id == dune_old.key_id


def test_rotation_rolls_back_atomically_on_failure(
    committed_engine: Engine,
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    del committed_engine
    settings = make_stage2_settings(
        credential_default_ttl_days=30,
        credential_last_used_update_interval_seconds=0,
    )
    base = utc_now().replace(microsecond=0)
    acme = provision_test_company(session_factory, settings, now=base)
    feed_id, old = _map(acme)[("feed", None)]

    def snapshot():
        rows = _identity_credentials(session_factory, feed_id)
        return [
            (
                row.id,
                row.key_id,
                bytes(row.credential_hash),
                row.created_at,
                row.expires_at,
                row.revoked_at,
            )
            for row in rows
        ]

    baseline = snapshot()
    assert len(baseline) == 1

    def failing_issue(*args, **kwargs):
        raise RuntimeError("issuance failed")

    with monkeypatch.context() as context:
        context.setattr(credential_service, "issue_credential", failing_issue)
        with pytest.raises(RuntimeError, match="issuance failed"):
            rotate_credential(
                session_factory,
                identity_id=feed_id,
                hmac_secret=HMAC_SECRET,
                settings=settings,
                mode="grace",
                now=base + timedelta(hours=1),
            )
    assert snapshot() == baseline
    _auth_ok(session_factory, old.api_key, settings, base + timedelta(minutes=1))

    def failing_metadata(*args, **kwargs):
        raise RuntimeError("post-flush failure")

    with monkeypatch.context() as context:
        context.setattr(
            credential_service, "credential_metadata", failing_metadata
        )
        with pytest.raises(RuntimeError, match="post-flush failure"):
            rotate_credential(
                session_factory,
                identity_id=feed_id,
                hmac_secret=HMAC_SECRET,
                settings=settings,
                mode="grace",
                now=base + timedelta(hours=1),
            )

    # The new credential flush and old expiration change both rolled back.
    assert snapshot() == baseline
    _auth_ok(session_factory, old.api_key, settings, base + timedelta(minutes=2))


def test_manual_rotation_keeps_both_keys_until_explicit_revocation(
    committed_engine: Engine,
    session_factory: sessionmaker[Session],
) -> None:
    del committed_engine
    settings = make_stage2_settings(
        credential_default_ttl_days=30,
        credential_last_used_update_interval_seconds=0,
    )
    base = utc_now().replace(microsecond=0)
    acme = provision_test_company(session_factory, settings, now=base)
    feed_id, old = _map(acme)[("feed", None)]
    old_row_before = _identity_credentials(session_factory, feed_id)[0]
    old_expires = old_row_before.expires_at
    old_hash = bytes(old_row_before.credential_hash)

    manual_now = base + timedelta(hours=1)
    result = rotate_credential(
        session_factory,
        identity_id=feed_id,
        hmac_secret=HMAC_SECRET,
        settings=settings,
        mode="manual",
        now=manual_now,
    )
    new = result.new_credential
    assert result.mode is RotationMode.MANUAL
    assert result.previous.credential_id == old.credential_id
    assert result.previous.key_id == old.key_id
    assert result.previous.expires_at == old_expires
    assert result.previous.revoked_at is None
    assert new.expires_at == manual_now + timedelta(days=30)
    assert new.api_key != old.api_key
    assert old.api_key not in repr(result)
    assert new.api_key not in repr(result)

    rows = {row.id: row for row in _identity_credentials(session_factory, feed_id)}
    assert set(rows) == {old.credential_id, new.credential_id}
    assert rows[old.credential_id].expires_at == old_expires
    assert rows[old.credential_id].revoked_at is None
    assert rows[old.credential_id].credential_hash == old_hash
    assert rows[new.credential_id].revoked_at is None
    assert rows[new.credential_id].credential_hash == derive_credential_hash(
        new.api_key, HMAC_SECRET
    )

    both_now = manual_now + timedelta(seconds=10)
    _auth_ok(session_factory, old.api_key, settings, both_now)
    _auth_ok(session_factory, new.api_key, settings, both_now)

    with session_factory() as session:
        metadata = list_credentials(session, feed_id)
    assert {item.credential_id for item in metadata} == {
        old.credential_id,
        new.credential_id,
    }
    for item in metadata:
        assert not hasattr(item, "credential_hash")
        assert not hasattr(item, "api_key")
        assert old.api_key not in repr(item)
        assert new.api_key not in repr(item)
    with pytest.raises(IdentityNotFoundError):
        with session_factory() as session:
            list_credentials(session, uuid4())

    revoke_now = manual_now + timedelta(seconds=20)
    revoked = revoke_credential(
        session_factory,
        credential_id=old.credential_id,
        now=revoke_now,
    )
    assert revoked.revoked_at == revoke_now
    _auth_fails(session_factory, old.api_key, settings, revoke_now)
    _auth_ok(session_factory, new.api_key, settings, revoke_now)

    repeated = revoke_credential(
        session_factory,
        credential_id=old.credential_id,
        now=revoke_now + timedelta(minutes=5),
    )
    assert repeated.revoked_at == revoke_now
    with pytest.raises(CredentialNotFoundError):
        revoke_credential(session_factory, credential_id=uuid4())

    # Only the still-active credential is rotated next; revocation is preserved.
    later = manual_now + timedelta(hours=2)
    next_result = rotate_credential(
        session_factory,
        identity_id=feed_id,
        hmac_secret=HMAC_SECRET,
        settings=settings,
        mode="grace",
        now=later,
    )
    assert next_result.previous.key_id == new.key_id
    assert next_result.previous.expires_at == later + timedelta(minutes=15)
    assert next_result.previous.revoked_at is None
    assert next_result.new_credential.expires_at == later + timedelta(days=30)
    all_rows = {
        row.id: row for row in _identity_credentials(session_factory, feed_id)
    }
    assert len(all_rows) == 3
    assert all_rows[old.credential_id].revoked_at == revoke_now
    assert all_rows[new.credential_id].expires_at == later + timedelta(minutes=15)
    assert all_rows[new.credential_id].revoked_at is None
    assert (
        all_rows[next_result.new_credential.credential_id].revoked_at is None
    )
    _auth_fails(session_factory, old.api_key, settings, later + timedelta(minutes=1))
    _auth_ok(session_factory, new.api_key, settings, later + timedelta(minutes=1))
    _auth_ok(
        session_factory,
        next_result.new_credential.api_key,
        settings,
        later + timedelta(minutes=1),
    )


def test_rotation_errors_preserve_existing_credentials(
    committed_engine: Engine,
    session_factory: sessionmaker[Session],
) -> None:
    del committed_engine
    settings = make_stage2_settings(
        credential_allow_non_expiring=False,
        credential_last_used_update_interval_seconds=0,
    )
    base = utc_now().replace(microsecond=0)
    erin = provision_test_company(
        session_factory,
        settings,
        name="Erin",
        slug="erin",
        now=base,
    )
    identity_id, old = _map(erin)[("feed", None)]

    def snapshot():
        rows = _identity_credentials(session_factory, identity_id)
        return [
            (
                row.id,
                row.key_id,
                bytes(row.credential_hash),
                row.expires_at,
                row.revoked_at,
            )
            for row in rows
        ]

    baseline = snapshot()
    invalid_calls = [
        (
            {"mode": "forever"},
            CredentialError,
        ),
        (
            {"mode": "grace", "grace_period": timedelta(0)},
            CredentialError,
        ),
        (
            {"expires_at": base - timedelta(seconds=1)},
            CredentialExpirationError,
        ),
        (
            {"expires_at": datetime(2030, 1, 1)},
            CredentialExpirationError,
        ),
        (
            {"non_expiring": True},
            NonExpiringCredentialsNotAllowedError,
        ),
        (
            {"non_expiring": True, "expires_at": base + timedelta(days=1)},
            CredentialExpirationError,
        ),
    ]
    for kwargs, error_type in invalid_calls:
        with pytest.raises(error_type):
            rotate_credential(
                session_factory,
                identity_id=identity_id,
                hmac_secret=HMAC_SECRET,
                settings=settings,
                now=base,
                **kwargs,
            )
        assert snapshot() == baseline

    with pytest.raises(IdentityNotFoundError):
        rotate_credential(
            session_factory,
            identity_id=uuid4(),
            hmac_secret=HMAC_SECRET,
            settings=settings,
            now=base,
        )
    assert snapshot() == baseline

    revoke_credential(session_factory, credential_id=old.credential_id, now=base)
    _auth_fails(session_factory, old.api_key, settings, base)
    with pytest.raises(NoActiveCredentialError):
        rotate_credential(
            session_factory,
            identity_id=identity_id,
            hmac_secret=HMAC_SECRET,
            settings=settings,
            now=base,
        )
    rows = _identity_credentials(session_factory, identity_id)
    assert len(rows) == 1
    assert rows[0].revoked_at == base
