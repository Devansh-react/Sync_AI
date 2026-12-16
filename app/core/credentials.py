"""Cryptographic primitives for API credentials.

Stage 1 only needs credential generation and HMAC derivation for
``scripts/bootstrap.py``. Authentication/verification (including constant-time
comparison with ``hmac.compare_digest``) belongs to Stage 2.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass, field
from uuid import UUID, uuid4

from app.core.config import MIN_HMAC_SECRET_LENGTH

API_KEY_PREFIX = "synq_"
API_KEY_SECRET_BYTES = 32


@dataclass(frozen=True, slots=True)
class GeneratedApiCredential:
    """A newly generated credential. The API key is shown once and never stored."""

    key_id: UUID
    api_key: str = field(repr=False)
    credential_hash: bytes = field(repr=False)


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
    """Generate a random API key and its key_id/HMAC hash.

    Key format: ``synq_<uuid key_id>_<url-safe random secret>``. The full key is
    returned to the caller once; only ``key_id`` and ``credential_hash`` should
    ever be persisted or logged.
    """

    if len(server_secret) < MIN_HMAC_SECRET_LENGTH:
        raise ValueError(
            f"HMAC secret must be at least {MIN_HMAC_SECRET_LENGTH} characters."
        )
    key_id = uuid4()
    secret_part = secrets.token_urlsafe(API_KEY_SECRET_BYTES)
    api_key = f"{API_KEY_PREFIX}{key_id}_{secret_part}"
    return GeneratedApiCredential(
        key_id=key_id,
        api_key=api_key,
        credential_hash=derive_credential_hash(api_key, server_secret),
    )
