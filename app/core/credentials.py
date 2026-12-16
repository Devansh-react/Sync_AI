"""Cryptographic primitives for API credentials.

Stage 2 format: ``synq_<key_id>.<secret>``. Only ``key_id`` and the HMAC-SHA256
hash of the complete API key are stored. Plaintext keys are returned once to the
caller and never persisted or logged.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass, field
from uuid import UUID, uuid4

from app.core.config import MIN_HMAC_SECRET_LENGTH

API_KEY_PREFIX = "synq_"
API_KEY_SEPARATOR = "."
API_KEY_SECRET_BYTES = 32
# secrets.token_urlsafe(32) always produces 43 URL-safe characters.
API_KEY_SECRET_LENGTH = 43

_UUID_PATTERN = (
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
)
_API_KEY_RE = re.compile(
    rf"^synq_({_UUID_PATTERN})\.([A-Za-z0-9_-]{{{API_KEY_SECRET_LENGTH}}})$"
)


@dataclass(frozen=True, slots=True)
class GeneratedApiCredential:
    """A newly generated credential. The API key is shown once and never stored."""

    key_id: UUID
    api_key: str = field(repr=False)
    credential_hash: bytes = field(repr=False)


@dataclass(frozen=True, slots=True)
class ParsedApiKey:
    """A syntactically valid API key split into its lookup and secret parts."""

    key_id: UUID
    secret: str = field(repr=False)


def derive_credential_hash(api_key: str, server_secret: str) -> bytes:
    """Return HMAC-SHA256(server_secret, api_key) as 32 raw bytes."""

    if not api_key:
        raise ValueError("API key must not be empty.")
    if len(server_secret) < MIN_HMAC_SECRET_LENGTH:
        raise ValueError(
            f"HMAC secret must be at least {MIN_HMAC_SECRET_LENGTH} characters."
        )
    return hmac.new(
        server_secret.encode("utf-8"),
        api_key.encode("utf-8"),
        hashlib.sha256,
    ).digest()


def generate_api_credential(server_secret: str) -> GeneratedApiCredential:
    """Generate ``synq_<key_id>.<secret>`` and its HMAC-SHA256 hash."""

    if len(server_secret) < MIN_HMAC_SECRET_LENGTH:
        raise ValueError(
            f"HMAC secret must be at least {MIN_HMAC_SECRET_LENGTH} characters."
        )
    key_id = uuid4()
    secret_part = secrets.token_urlsafe(API_KEY_SECRET_BYTES)
    api_key = f"{API_KEY_PREFIX}{key_id}{API_KEY_SEPARATOR}{secret_part}"
    return GeneratedApiCredential(
        key_id=key_id,
        api_key=api_key,
        credential_hash=derive_credential_hash(api_key, server_secret),
    )


def parse_api_key(api_key: str) -> ParsedApiKey | None:
    """Parse a token without touching the database.

    Returns ``None`` for any malformed token so callers can produce one generic
    authentication failure. No part of the token is logged here.
    """

    if not isinstance(api_key, str):
        return None
    match = _API_KEY_RE.fullmatch(api_key)
    if match is None:
        return None
    try:
        key_id = UUID(match.group(1))
    except ValueError:
        return None
    return ParsedApiKey(key_id=key_id, secret=match.group(2))


def verify_api_key(
    api_key: str,
    stored_hash: bytes,
    server_secret: str,
) -> bool:
    """Verify a token against a stored HMAC hash in constant time."""

    computed = derive_credential_hash(api_key, server_secret)
    return hmac.compare_digest(computed, bytes(stored_hash))
