"""Stage 2 CLI lifecycle and one-time secret-output tests."""

from __future__ import annotations

import re
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from app.cli.credentials import main as cli_main
from app.core.credentials import derive_credential_hash, parse_api_key
from app.core.security import utc_now
from app.db.models import ApiCredential
from app.services.authentication_service import (
    AuthenticationError,
    authenticate_api_key,
)
from tests.fixtures.stage2 import (
    HMAC_SECRET,
    make_stage2_settings,
    provision_test_company,
)

API_KEY_RE = re.compile(r"synq_[0-9a-f-]{36}\.[A-Za-z0-9_-]{43}")


def _map(result):
    return {
        (item.identity_type, item.role): (item.identity_id, item.credential)
        for item in result.identities
    }


def _run_cli(
    args: list[str],
    capsys: pytest.CaptureFixture[str],
    session_factory: sessionmaker[Session],
    settings,
) -> tuple[int, str, str]:
    capsys.readouterr()
    exit_code = cli_main(args, session_factory=session_factory, settings=settings)
    captured = capsys.readouterr()
    return exit_code, captured.out, captured.err


def _auth_ok(
    session_factory: sessionmaker[Session],
    api_key: str,
    settings,
    now=None,
):
    with session_factory() as session:
        principal = authenticate_api_key(
            session,
            api_key,
            HMAC_SECRET,
            settings,
            now=now or utc_now(),
        )
        session.commit()
        return principal


def _auth_fails(
    session_factory: sessionmaker[Session],
    api_key: str,
    settings,
) -> None:
    with session_factory() as session:
        with pytest.raises(AuthenticationError):
            authenticate_api_key(
                session, api_key, HMAC_SECRET, settings, now=utc_now()
            )


def _stored_hashes(session_factory: sessionmaker[Session]) -> list[bytes]:
    with session_factory() as session:
        return [
            bytes(row.credential_hash)
            for row in session.execute(select(ApiCredential)).scalars().all()
        ]


def test_cli_inspect_and_list_never_display_keys_or_hashes(
    committed_engine: Engine,
    session_factory: sessionmaker[Session],
    capsys: pytest.CaptureFixture[str],
) -> None:
    del committed_engine
    settings = make_stage2_settings(
        credential_default_ttl_days=30,
        credential_last_used_update_interval_seconds=0,
    )
    result = provision_test_company(session_factory, settings)
    identities = _map(result)
    feed_id, feed_credential = identities[("feed", None)]
    ops_id, ops_credential = identities[("reader", "operations")]
    finance_id, finance_credential = identities[("reader", "finance")]
    all_keys = [item.credential.api_key for item in result.identities]
    all_hashes = _stored_hashes(session_factory)
    assert len(all_hashes) == 3

    exit_code, out, err = _run_cli(
        ["inspect", "--company-slug", "acme-manufacturing"],
        capsys,
        session_factory,
        settings,
    )
    assert exit_code == 0
    assert err == ""
    assert f"company_id={result.company_id}" in out
    assert "company_name=Acme Manufacturing" in out
    assert "company_slug=acme-manufacturing" in out
    for item in result.identities:
        assert str(item.identity_id) in out
        assert f"identity_name={item.identity_name}" in out
        assert f"identity_type={item.identity_type}" in out
        assert f"role={item.role if item.role else 'none'}" in out
        assert str(item.credential.credential_id) in out
        assert str(item.credential.key_id) in out
    for key in all_keys:
        assert key not in out
    for credential_hash in all_hashes:
        assert credential_hash.hex() not in out
    assert "credential_hash" not in out
    assert "api_key" not in out

    exit_code, out, err = _run_cli(
        ["list-credentials", "--identity-id", str(feed_id)],
        capsys,
        session_factory,
        settings,
    )
    assert exit_code == 0
    assert err == ""
    assert str(feed_credential.credential_id) in out
    assert str(feed_credential.key_id) in out
    assert str(ops_credential.credential_id) not in out
    assert str(finance_credential.credential_id) not in out
    assert str(ops_id) not in out
    assert str(finance_id) not in out
    for key in all_keys:
        assert key not in out
    for credential_hash in all_hashes:
        assert credential_hash.hex() not in out
    assert "credential_hash" not in out
    assert "api_key" not in out

    for command in (
        ["inspect", "--company-slug", "missing-company"],
        ["list-credentials", "--identity-id", str(uuid4())],
    ):
        exit_code, out, err = _run_cli(command, capsys, session_factory, settings)
        assert exit_code == 1
        assert out == ""
        assert "not found" in err
        for key in all_keys:
            assert key not in err
        for credential_hash in all_hashes:
            assert credential_hash.hex() not in err


def test_cli_rotate_grace_manual_revoke_and_output_security(
    committed_engine: Engine,
    session_factory: sessionmaker[Session],
    capsys: pytest.CaptureFixture[str],
) -> None:
    del committed_engine
    settings = make_stage2_settings(
        credential_default_ttl_days=30,
        credential_rotation_grace_minutes=15,
        credential_last_used_update_interval_seconds=0,
    )
    result = provision_test_company(session_factory, settings)
    identities = _map(result)
    feed_id, feed_old = identities[("feed", None)]
    ops_id, ops_old = identities[("reader", "operations")]
    initial_keys = [item.credential.api_key for item in result.identities]

    with session_factory() as session:
        ops_old_row_before = session.get(ApiCredential, ops_old.credential_id)
        assert ops_old_row_before is not None
        ops_old_hash = bytes(ops_old_row_before.credential_hash)
        ops_old_expires = ops_old_row_before.expires_at

    # Grace-mode CLI rotation: new key printed once, old key never printed.
    before_call = utc_now()
    exit_code, out, err = _run_cli(
        [
            "rotate",
            "--identity-id",
            str(feed_id),
            "--mode",
            "grace",
            "--grace-minutes",
            "10",
        ],
        capsys,
        session_factory,
        settings,
    )
    after_call = utc_now()
    assert exit_code == 0
    assert err == ""
    assert "SENSITIVE" in out
    assert "shown ONCE" in out
    assert str(feed_old.credential_id) in out
    assert str(feed_old.key_id) in out
    assert feed_old.api_key not in out
    new_feed_keys = API_KEY_RE.findall(out)
    assert len(new_feed_keys) == 1
    new_feed_key = new_feed_keys[0]
    assert new_feed_key != feed_old.api_key
    parsed_feed = parse_api_key(new_feed_key)
    assert parsed_feed is not None
    assert "credential_hash" not in out
    for credential_hash in _stored_hashes(session_factory):
        assert credential_hash.hex() not in out

    with session_factory() as session:
        old_feed_row = session.get(ApiCredential, feed_old.credential_id)
        new_feed_rows = session.execute(
            select(ApiCredential).where(ApiCredential.key_id == parsed_feed.key_id)
        ).scalars().all()
        assert old_feed_row is not None
        assert len(new_feed_rows) == 1
        new_feed_row = new_feed_rows[0]
        assert old_feed_row.revoked_at is None
        assert old_feed_row.expires_at is not None
        assert (
            before_call + timedelta(minutes=10) - timedelta(seconds=2)
            <= old_feed_row.expires_at
            <= after_call + timedelta(minutes=10) + timedelta(seconds=2)
        )
        assert new_feed_row.identity_id == feed_id
        assert new_feed_row.revoked_at is None
        assert new_feed_row.expires_at is not None
        assert (
            before_call + timedelta(days=30) - timedelta(seconds=2)
            <= new_feed_row.expires_at
            <= after_call + timedelta(days=30) + timedelta(seconds=2)
        )
        assert new_feed_row.credential_hash == derive_credential_hash(
            new_feed_key, HMAC_SECRET
        )

    _auth_ok(session_factory, feed_old.api_key, settings)
    _auth_ok(session_factory, new_feed_key, settings)

    # Manual-mode CLI rotation: old key stays valid until explicit revoke.
    exit_code, out, err = _run_cli(
        [
            "rotate",
            "--identity-id",
            str(ops_id),
            "--mode",
            "manual",
        ],
        capsys,
        session_factory,
        settings,
    )
    assert exit_code == 0
    assert err == ""
    assert "SENSITIVE" in out
    assert "Manual mode left the previous credential active" in out
    assert ops_old.api_key not in out
    new_ops_keys = API_KEY_RE.findall(out)
    assert len(new_ops_keys) == 1
    new_ops_key = new_ops_keys[0]
    assert new_ops_key != ops_old.api_key
    parsed_ops = parse_api_key(new_ops_key)
    assert parsed_ops is not None
    assert "credential_hash" not in out
    for credential_hash in _stored_hashes(session_factory):
        assert credential_hash.hex() not in out

    with session_factory() as session:
        old_ops_row = session.get(ApiCredential, ops_old.credential_id)
        new_ops_rows = session.execute(
            select(ApiCredential).where(ApiCredential.key_id == parsed_ops.key_id)
        ).scalars().all()
        assert old_ops_row is not None
        assert len(new_ops_rows) == 1
        new_ops_row = new_ops_rows[0]
        assert old_ops_row.revoked_at is None
        assert old_ops_row.expires_at == ops_old_expires
        assert bytes(old_ops_row.credential_hash) == ops_old_hash
        assert new_ops_row.identity_id == ops_id
        assert new_ops_row.revoked_at is None
        assert new_ops_row.credential_hash == derive_credential_hash(
            new_ops_key, HMAC_SECRET
        )

    _auth_ok(session_factory, ops_old.api_key, settings)
    _auth_ok(session_factory, new_ops_key, settings)

    # Explicit revocation makes the old key fail immediately and is safe to print.
    exit_code, out, err = _run_cli(
        ["revoke", "--credential-id", str(ops_old.credential_id)],
        capsys,
        session_factory,
        settings,
    )
    assert exit_code == 0
    assert err == ""
    assert str(ops_old.credential_id) in out
    assert str(ops_old.key_id) in out
    assert ops_old.api_key not in out
    assert new_ops_key not in out
    assert "credential_hash" not in out
    for credential_hash in _stored_hashes(session_factory):
        assert credential_hash.hex() not in out

    with session_factory() as session:
        revoked_row = session.get(ApiCredential, ops_old.credential_id)
        assert revoked_row is not None
        assert revoked_row.revoked_at is not None
        assert revoked_row.revoked_at.tzinfo is not None
    _auth_fails(session_factory, ops_old.api_key, settings)
    _auth_ok(session_factory, new_ops_key, settings)

    # Later inspection still never reveals any plaintext key or stored hash.
    exit_code, out, err = _run_cli(
        ["inspect", "--company-slug", "acme-manufacturing"],
        capsys,
        session_factory,
        settings,
    )
    assert exit_code == 0
    assert err == ""
    for key in [*initial_keys, new_feed_key, new_ops_key]:
        assert key not in out
    for credential_hash in _stored_hashes(session_factory):
        assert credential_hash.hex() not in out
    assert "credential_hash" not in out
    assert "api_key" not in out

    # Invalid lifecycle targets fail cleanly without secret output.
    for command, message in (
        (["rotate", "--identity-id", str(uuid4())], "Identity was not found."),
        (["revoke", "--credential-id", str(uuid4())], "Credential was not found."),
    ):
        exit_code, out, err = _run_cli(command, capsys, session_factory, settings)
        assert exit_code == 1
        assert out == ""
        assert message in err
        for key in [*initial_keys, new_feed_key, new_ops_key]:
            assert key not in err
        for credential_hash in _stored_hashes(session_factory):
            assert credential_hash.hex() not in err


def test_cli_database_error_is_generic_and_never_prints_sensitive_details(
    monkeypatch: pytest.MonkeyPatch,
    session_factory: sessionmaker[Session],
    capsys: pytest.CaptureFixture[str],
) -> None:
    settings = make_stage2_settings()
    api_key_sentinel = "synq_00000000-0000-0000-0000-000000000000.secret-sentinel"
    hash_sentinel = "credential-hash-sentinel"

    def fail_revoke(*args, **kwargs):
        raise OperationalError(
            f"INSERT INTO api_credentials (credential_hash) VALUES ('{hash_sentinel}')",
            {"api_key": api_key_sentinel, "credential_hash": hash_sentinel},
            RuntimeError(f"sensitive database detail {api_key_sentinel}"),
        )

    monkeypatch.setattr("app.cli.credentials.revoke_credential", fail_revoke)
    exit_code, out, err = _run_cli(
        ["revoke", "--credential-id", str(uuid4())],
        capsys,
        session_factory,
        settings,
    )
    assert exit_code == 1
    assert out == ""
    assert "ERROR: Database operation failed (OperationalError)." in err
    assert "Traceback" not in err
    for sensitive in (
        api_key_sentinel,
        hash_sentinel,
        "sensitive database detail",
        "credential_hash",
        "parameters",
    ):
        assert sensitive not in err
