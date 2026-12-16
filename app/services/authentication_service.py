"""API-key authentication against PostgreSQL."""

from __future__ import annotations

import hmac
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.principal import AuthenticatedPrincipal
from app.core.config import Settings
from app.core.credentials import derive_credential_hash, parse_api_key
from app.core.security import ensure_utc, utc_now
from app.db.models import ApiCredential, Identity

# Fixed value used to equalize work when a syntactically valid key_id is unknown.
_DUMMY_CREDENTIAL_HASH = b"\x00" * 32


class AuthenticationError(Exception):
    """Generic authentication failure; callers must not expose the reason."""


def _fail() -> AuthenticationError:
    return AuthenticationError("Authentication failed.")


def authenticate_api_key(
    session: Session,
    raw_api_key: str | None,
    hmac_secret: str,
    settings: Settings,
    *,
    now: datetime | None = None,
) -> AuthenticatedPrincipal:
    """Resolve an API key to a principal using trusted credential rows.

    The caller owns the transaction. When ``last_used_at`` is updated, the
    caller commits (the FastAPI dependency does this before the endpoint runs).
    """

    if not isinstance(raw_api_key, str) or not raw_api_key:
        raise _fail()

    parsed = parse_api_key(raw_api_key)
    if parsed is None:
        raise _fail()

    now_utc = ensure_utc(now, field_name="now") if now is not None else utc_now()

    row = session.execute(
        select(ApiCredential, Identity)
        .join(Identity, Identity.id == ApiCredential.identity_id)
        .where(ApiCredential.key_id == parsed.key_id)
    ).one_or_none()

    # Compute the HMAC even for an unknown key_id so key enumeration does not
    # produce a trivially faster response.
    computed_hash = derive_credential_hash(raw_api_key, hmac_secret)
    if row is None:
        hmac.compare_digest(computed_hash, _DUMMY_CREDENTIAL_HASH)
        raise _fail()

    credential, identity = row

    if not hmac.compare_digest(computed_hash, bytes(credential.credential_hash)):
        raise _fail()

    if credential.revoked_at is not None:
        raise _fail()

    if credential.expires_at is not None:
        expires_at = ensure_utc(credential.expires_at, field_name="expires_at")
        if expires_at <= now_utc:
            raise _fail()

    if not identity.is_active:
        raise _fail()

    # Throttle best-effort tracking writes; never let this alter authorization.
    interval = timedelta(
        seconds=settings.credential_last_used_update_interval_seconds
    )
    last_used_at = credential.last_used_at
    if last_used_at is None or interval == timedelta(0) or (
        now_utc - ensure_utc(last_used_at, field_name="last_used_at") >= interval
    ):
        credential.last_used_at = now_utc
        session.flush()

    return AuthenticatedPrincipal(
        identity_id=identity.id,
        company_id=identity.company_id,
        identity_type=identity.identity_type,
        role=identity.role,
        credential_id=credential.id,
    )
