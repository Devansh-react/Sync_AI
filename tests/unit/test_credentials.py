"""Credential-generation and HMAC unit tests."""

from __future__ import annotations

import hashlib
import hmac
import re
from uuid import UUID

import pytest

from app.core.credentials import (
    derive_credential_hash,
    generate_api_credential,
)

SERVER_SECRET = "unit-test-hmac-secret-0123456789abcdef"
API_KEY_RE = re.compile(
    r"^synq_([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})_([A-Za-z0-9_-]{43})$"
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
