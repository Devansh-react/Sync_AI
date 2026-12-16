"""Credential-generation, parsing, and HMAC unit tests."""

from __future__ import annotations

import hashlib
import hmac
import re
from uuid import UUID

import pytest

from app.core.credentials import (
    derive_credential_hash,
    generate_api_credential,
    parse_api_key,
    verify_api_key,
)

SERVER_SECRET = "unit-test-hmac-secret-0123456789abcdef"
API_KEY_RE = re.compile(
    r"^synq_([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"
    r"\.([A-Za-z0-9_-]{43})$"
)


def test_generated_key_embeds_uuid_key_id_and_256_bit_random_part() -> None:
    credential = generate_api_credential(SERVER_SECRET)
    match = API_KEY_RE.fullmatch(credential.api_key)
    assert match is not None
    assert UUID(match.group(1)) == credential.key_id


def test_credential_hash_is_hmac_sha256_of_full_api_key() -> None:
    credential = generate_api_credential(SERVER_SECRET)
    expected = hmac.new(
        SERVER_SECRET.encode("utf-8"),
        credential.api_key.encode("utf-8"),
        hashlib.sha256,
    ).digest()
    assert credential.credential_hash == expected
    assert len(credential.credential_hash) == 32
    assert credential.credential_hash == derive_credential_hash(
        credential.api_key, SERVER_SECRET
    )


def test_hash_depends_on_server_secret_and_api_key() -> None:
    credential = generate_api_credential(SERVER_SECRET)
    other_secret = "different-hmac-secret-0123456789abcdef"
    assert derive_credential_hash(credential.api_key, SERVER_SECRET) != (
        derive_credential_hash(credential.api_key, other_secret)
    )
    assert derive_credential_hash(credential.api_key, SERVER_SECRET) != (
        derive_credential_hash(credential.api_key + "x", SERVER_SECRET)
    )


def test_generated_credentials_are_unique() -> None:
    first = generate_api_credential(SERVER_SECRET)
    second = generate_api_credential(SERVER_SECRET)
    assert first.key_id != second.key_id
    assert first.api_key != second.api_key
    assert first.credential_hash != second.credential_hash


def test_credential_repr_hides_api_key_and_hash() -> None:
    credential = generate_api_credential(SERVER_SECRET)
    rendered = repr(credential)
    assert credential.api_key not in rendered
    assert credential.credential_hash.hex() not in rendered
    assert str(credential.key_id) in rendered


@pytest.mark.parametrize("bad_secret", ["", "short", "x" * 31])
def test_weak_or_empty_hmac_secret_is_rejected(bad_secret: str) -> None:
    with pytest.raises(ValueError, match="at least 32"):
        generate_api_credential(bad_secret)
    with pytest.raises(ValueError, match="at least 32"):
        derive_credential_hash("synq_any_key", bad_secret)


def test_empty_api_key_is_rejected() -> None:
    with pytest.raises(ValueError, match="must not be empty"):
        derive_credential_hash("", SERVER_SECRET)


def test_parse_api_key_round_trips_and_hides_secret_in_repr() -> None:
    credential = generate_api_credential(SERVER_SECRET)
    parsed = parse_api_key(credential.api_key)
    assert parsed is not None
    assert parsed.key_id == credential.key_id
    assert parsed.secret == credential.api_key.split(".", maxsplit=1)[1]
    assert parsed.secret not in repr(parsed)
    assert str(parsed.key_id) in repr(parsed)


def test_parse_api_key_rejects_malformed_tokens() -> None:
    credential = generate_api_credential(SERVER_SECRET)
    key_id = credential.api_key.split(".", maxsplit=1)[0].removeprefix("synq_")
    secret = credential.api_key.split(".", maxsplit=1)[1]
    malformed = [
        "",
        "not-a-key",
        credential.api_key.replace(".", "_", 1),  # Stage 1 underscore form
        credential.api_key.upper(),
        f"synq_{key_id}_not-a-uuid.{secret}",
        f"{key_id}.{secret}",
        f"synq_{key_id}.{secret[:-1]}",
        f"synq_{key_id}.{secret}A",
        f"synq_{key_id}.{secret}.",
        f"synq_{key_id}.!{secret[1:]}",
        f"synq_{key_id}.{secret[:-1]}!",
        f" synq_{key_id}.{secret}",
        f"synq_{key_id}.{secret}\n",
        f"synq_{key_id}..{secret}",
    ]
    for token in malformed:
        assert parse_api_key(token) is None, token
    assert parse_api_key(None) is None  # type: ignore[arg-type]


def test_verify_api_key_accepts_correct_key_and_rejects_tampering() -> None:
    credential = generate_api_credential(SERVER_SECRET)
    assert verify_api_key(
        credential.api_key, credential.credential_hash, SERVER_SECRET
    )
    wrong_last_char = (
        credential.api_key[:-1]
        + ("A" if credential.api_key[-1] != "A" else "B")
    )
    assert not verify_api_key(
        wrong_last_char, credential.credential_hash, SERVER_SECRET
    )
    assert not verify_api_key(
        credential.api_key, b"\x00" * 32, SERVER_SECRET
    )
    assert not verify_api_key(
        credential.api_key,
        credential.credential_hash,
        "different-hmac-secret-0123456789abcdef",
    )
