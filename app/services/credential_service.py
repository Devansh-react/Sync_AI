"""Credential issuance, expiration, rotation, revocation, and metadata."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.core.credentials import generate_api_credential
from app.core.security import ensure_utc, utc_now
from app.db.models import ApiCredential, Identity


class CredentialError(Exception):
    """Base class for expected credential lifecycle errors."""


class CredentialExpirationError(CredentialError):
    """The requested expiration is invalid."""


class NonExpiringCredentialsNotAllowedError(CredentialError):
    """Non-expiring credentials require explicit server configuration."""


class CredentialNotFoundError(CredentialError):
    """No credential exists for the supplied identifier."""


class IdentityNotFoundError(CredentialError):
    """No identity exists for the supplied identifier."""


class NoActiveCredentialError(CredentialError):
    """The identity has no currently active credential to rotate."""


class RotationMode(StrEnum):
    GRACE = "grace"
    MANUAL = "manual"


@dataclass(frozen=True, slots=True)
class IssuedCredential:
    """A newly persisted credential. Plaintext is present only in this object."""

    credential_id: UUID
    identity_id: UUID
    key_id: UUID
    api_key: str = field(repr=False)
    expires_at: datetime | None


@dataclass(frozen=True, slots=True)
class CredentialMetadata:
    """Safe credential metadata; intentionally contains no hash or plaintext."""

    credential_id: UUID
    identity_id: UUID
    key_id: UUID
    created_at: datetime
    expires_at: datetime | None
    revoked_at: datetime | None
    last_used_at: datetime | None


@dataclass(frozen=True, slots=True)
class CredentialRotationResult:
    mode: RotationMode
    previous: CredentialMetadata
    new_credential: IssuedCredential


def credential_metadata(credential: ApiCredential) -> CredentialMetadata:
    return CredentialMetadata(
        credential_id=credential.id,
        identity_id=credential.identity_id,
        key_id=credential.key_id,
        created_at=credential.created_at,
        expires_at=credential.expires_at,
        revoked_at=credential.revoked_at,
        last_used_at=credential.last_used_at,
    )


def resolve_credential_expiration(
    settings: Settings,
    *,
    expires_at: datetime | None,
    non_expiring: bool,
    now: datetime,
) -> datetime | None:
    """Resolve a new credential's expiration from request + server policy.

    Default: ``now + CREDENTIAL_DEFAULT_TTL_DAYS``. ``non_expiring=True`` is
    allowed only when ``CREDENTIAL_ALLOW_NON_EXPIRING=true`` was configured and
    must not be combined with an explicit expiration.
    """

    if non_expiring:
        if expires_at is not None:
            raise CredentialExpirationError(
                "expires_at cannot be combined with non_expiring credentials."
            )
        if not settings.credential_allow_non_expiring:
            raise NonExpiringCredentialsNotAllowedError(
                "Non-expiring credentials are disabled by server configuration."
            )
        return None

    if expires_at is None:
        return now + timedelta(days=settings.credential_default_ttl_days)

    if not isinstance(expires_at, datetime):
        raise CredentialExpirationError("expires_at must be a datetime.")
    try:
        normalized = ensure_utc(expires_at, field_name="expires_at")
    except ValueError as exc:
        raise CredentialExpirationError(str(exc)) from exc
    if normalized <= now:
        raise CredentialExpirationError("expires_at must be in the future.")
    return normalized


def issue_credential(
    session: Session,
    identity_id: UUID,
    hmac_secret: str,
    *,
    expires_at: datetime | None,
) -> IssuedCredential:
    """Add a new credential to the caller's transaction and flush it."""

    generated = generate_api_credential(hmac_secret)
    credential = ApiCredential(
        identity_id=identity_id,
        key_id=generated.key_id,
        credential_hash=generated.credential_hash,
        expires_at=expires_at,
    )
    session.add(credential)
    session.flush()
    return IssuedCredential(
        credential_id=credential.id,
        identity_id=identity_id,
        key_id=generated.key_id,
        api_key=generated.api_key,
        expires_at=credential.expires_at,
    )


def rotate_credential(
    session_factory: sessionmaker[Session],
    *,
    identity_id: UUID,
    hmac_secret: str,
    settings: Settings,
    mode: RotationMode | str = RotationMode.GRACE,
    grace_period: timedelta | None = None,
    expires_at: datetime | None = None,
    non_expiring: bool = False,
    now: datetime | None = None,
) -> CredentialRotationResult:
    """Rotate the identity's most recent active credential in one transaction.

    ``grace`` mode caps the old credential's expiration at the grace deadline
    without ever extending an earlier existing expiration. ``manual`` mode
    leaves the old credential untouched. The new credential is flushed before
    the old credential is modified; any failure rolls both changes back.
    """

    now_utc = ensure_utc(now, field_name="now") if now is not None else utc_now()
    try:
        rotation_mode = RotationMode(mode)
    except ValueError as exc:
        raise CredentialError("mode must be 'grace' or 'manual'.") from exc

    if grace_period is None:
        grace_period = timedelta(minutes=settings.credential_rotation_grace_minutes)
    if rotation_mode is RotationMode.GRACE and grace_period <= timedelta(0):
        raise CredentialError("grace_period must be positive.")

    new_expires_at = resolve_credential_expiration(
        settings,
        expires_at=expires_at,
        non_expiring=non_expiring,
        now=now_utc,
    )

    with session_factory() as session:
        with session.begin():
            identity = session.execute(
                select(Identity)
                .where(Identity.id == identity_id)
                .with_for_update()
            ).scalar_one_or_none()
            if identity is None:
                raise IdentityNotFoundError("Identity was not found.")

            active = session.execute(
                select(ApiCredential)
                .where(
                    ApiCredential.identity_id == identity_id,
                    ApiCredential.revoked_at.is_(None),
                    or_(
                        ApiCredential.expires_at.is_(None),
                        ApiCredential.expires_at > now_utc,
                    ),
                )
                .order_by(
                    ApiCredential.created_at.desc(),
                    ApiCredential.id.desc(),
                )
                .limit(1)
            ).scalar_one_or_none()
            if active is None:
                raise NoActiveCredentialError(
                    "Identity has no active credential to rotate."
                )

            # Store the replacement first; the old credential remains intact if
            # issuance fails. Both changes still commit atomically.
            new_credential = issue_credential(
                session,
                identity.id,
                hmac_secret,
                expires_at=new_expires_at,
            )

            if rotation_mode is RotationMode.GRACE:
                grace_deadline = now_utc + grace_period
                if active.expires_at is None:
                    active.expires_at = grace_deadline
                else:
                    active.expires_at = min(
                        ensure_utc(active.expires_at, field_name="expires_at"),
                        grace_deadline,
                    )
                session.flush()

            previous = credential_metadata(active)

    return CredentialRotationResult(
        mode=rotation_mode,
        previous=previous,
        new_credential=new_credential,
    )


def revoke_credential(
    session_factory: sessionmaker[Session],
    *,
    credential_id: UUID,
    now: datetime | None = None,
) -> CredentialMetadata:
    """Set ``revoked_at`` on a credential. Repeating revocation is idempotent."""

    now_utc = ensure_utc(now, field_name="now") if now is not None else utc_now()
    with session_factory() as session:
        with session.begin():
            credential = session.execute(
                select(ApiCredential)
                .where(ApiCredential.id == credential_id)
                .with_for_update()
            ).scalar_one_or_none()
            if credential is None:
                raise CredentialNotFoundError("Credential was not found.")
            if credential.revoked_at is None:
                credential.revoked_at = now_utc
                session.flush()
            return credential_metadata(credential)


def list_credentials(
    session: Session,
    identity_id: UUID,
) -> list[CredentialMetadata]:
    """Return credential metadata for an identity without any secret material."""

    identity_exists = session.execute(
        select(Identity.id).where(Identity.id == identity_id)
    ).scalar_one_or_none()
    if identity_exists is None:
        raise IdentityNotFoundError("Identity was not found.")
    rows = session.execute(
        select(ApiCredential)
        .where(ApiCredential.identity_id == identity_id)
        .order_by(ApiCredential.created_at.desc(), ApiCredential.id.desc())
    ).scalars().all()
    return [credential_metadata(row) for row in rows]


def is_credential_active(
    credential: CredentialMetadata,
    *,
    now: datetime,
) -> bool:
    now_utc = ensure_utc(now, field_name="now")
    if credential.revoked_at is not None:
        return False
    if credential.expires_at is None:
        return True
    return ensure_utc(credential.expires_at, field_name="expires_at") > now_utc
