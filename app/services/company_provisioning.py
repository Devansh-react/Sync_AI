"""Transactional company provisioning shared by the admin API and CLI."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import MIN_HMAC_SECRET_LENGTH, Settings
from app.core.security import ensure_utc, utc_now
from app.db.constants import IdentityType, ReaderRole
from app.db.models import ApiCredential, Company, Identity
from app.services.credential_service import (
    CredentialMetadata,
    IssuedCredential,
    credential_metadata,
    issue_credential,
    resolve_credential_expiration,
)

SLUG_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
COMPANY_NAME_MAX_LENGTH = 120
COMPANY_SLUG_MAX_LENGTH = 80
IDENTITY_NAME_MAX_LENGTH = 100

FEED_SUFFIX = " Feed"
OPERATIONS_SUFFIX = " Operations"
FINANCE_SUFFIX = " Finance"


class ProvisioningError(Exception):
    """Base class for expected provisioning failures."""


class InvalidProvisioningInputError(ProvisioningError):
    """The company or identity input violates provisioning rules."""


class CompanySlugAlreadyExistsError(ProvisioningError):
    """The company slug is already in use; nothing was created."""


class CompanyNotFoundError(ProvisioningError):
    """No company matches the requested slug or identifier."""


@dataclass(frozen=True, slots=True)
class CompanyProvisioningInput:
    """Caller-supplied company details; types and roles are never caller-defined."""

    name: str
    slug: str
    feed_identity_name: str | None = None
    operations_identity_name: str | None = None
    finance_identity_name: str | None = None
    credential_expires_at: datetime | None = None
    non_expiring: bool = False


@dataclass(frozen=True, slots=True)
class ProvisionedIdentity:
    """One newly created identity and its initial credential shown once."""

    identity_id: UUID
    identity_name: str
    identity_type: str
    role: str | None
    credential: IssuedCredential


@dataclass(frozen=True, slots=True)
class CompanyProvisioningResult:
    company_id: UUID
    company_name: str
    company_slug: str
    identities: tuple[ProvisionedIdentity, ...]


@dataclass(frozen=True, slots=True)
class CompanyIdentityMetadata:
    identity_id: UUID
    identity_name: str
    identity_type: str
    role: str | None
    is_active: bool
    credentials: tuple[CredentialMetadata, ...]


@dataclass(frozen=True, slots=True)
class CompanyInspection:
    company_id: UUID
    company_name: str
    company_slug: str
    created_at: datetime
    identities: tuple[CompanyIdentityMetadata, ...]


def _normalize_company_name(value: str) -> str:
    if not isinstance(value, str):
        raise InvalidProvisioningInputError("Company name must be text.")
    name = value.strip()
    if not name:
        raise InvalidProvisioningInputError("Company name must not be empty.")
    if len(name) > COMPANY_NAME_MAX_LENGTH:
        raise InvalidProvisioningInputError(
            f"Company name must be at most {COMPANY_NAME_MAX_LENGTH} characters."
        )
    return name


def _normalize_slug(value: str) -> str:
    if not isinstance(value, str):
        raise InvalidProvisioningInputError("Company slug must be text.")
    slug = value.strip()
    if not slug or len(slug) > COMPANY_SLUG_MAX_LENGTH:
        raise InvalidProvisioningInputError(
            f"Company slug must be 1-{COMPANY_SLUG_MAX_LENGTH} characters."
        )
    if SLUG_PATTERN.fullmatch(slug) is None:
        raise InvalidProvisioningInputError(
            "Company slug must contain lowercase letters, digits, and single hyphens."
        )
    return slug


def _default_identity_name(company_name: str, suffix: str) -> str:
    max_base = IDENTITY_NAME_MAX_LENGTH - len(suffix)
    base = company_name[:max_base].rstrip()
    return f"{base}{suffix}"


def _normalize_identity_name(
    value: str | None,
    *,
    company_name: str,
    suffix: str,
    label: str,
) -> str:
    if value is None:
        return _default_identity_name(company_name, suffix)
    if not isinstance(value, str):
        raise InvalidProvisioningInputError(f"{label} identity name must be text.")
    name = value.strip()
    if not name:
        raise InvalidProvisioningInputError(f"{label} identity name must not be empty.")
    if len(name) > IDENTITY_NAME_MAX_LENGTH:
        raise InvalidProvisioningInputError(
            f"{label} identity name must be at most "
            f"{IDENTITY_NAME_MAX_LENGTH} characters."
        )
    return name


def _identity_specs(
    request: CompanyProvisioningInput,
    company_name: str,
) -> tuple[tuple[str, str, str | None], ...]:
    names = (
        _normalize_identity_name(
            request.feed_identity_name,
            company_name=company_name,
            suffix=FEED_SUFFIX,
            label="Feed",
        ),
        _normalize_identity_name(
            request.operations_identity_name,
            company_name=company_name,
            suffix=OPERATIONS_SUFFIX,
            label="Operations",
        ),
        _normalize_identity_name(
            request.finance_identity_name,
            company_name=company_name,
            suffix=FINANCE_SUFFIX,
            label="Finance",
        ),
    )
    if len(set(names)) != len(names):
        raise InvalidProvisioningInputError(
            "Feed, Operations, and Finance identity names must be distinct."
        )
    return (
        (names[0], IdentityType.FEED.value, None),
        (names[1], IdentityType.READER.value, ReaderRole.OPERATIONS.value),
        (names[2], IdentityType.READER.value, ReaderRole.FINANCE.value),
    )


def _integrity_constraint_name(exc: IntegrityError) -> str | None:
    orig = getattr(exc, "orig", None)
    diag = getattr(orig, "diag", None)
    return getattr(diag, "constraint_name", None)


def provision_company(
    session_factory: sessionmaker[Session],
    request: CompanyProvisioningInput,
    hmac_secret: str,
    settings: Settings,
    *,
    now: datetime | None = None,
) -> CompanyProvisioningResult:
    """Create company, three fixed identities, and credentials atomically.

    Identity types and roles are hard-coded. A duplicate slug (including a
    concurrent race caught by the unique constraint) rolls back and raises
    :class:`CompanySlugAlreadyExistsError` without issuing credentials.
    """

    if len(hmac_secret) < MIN_HMAC_SECRET_LENGTH:
        raise ValueError(
            f"HMAC secret must be at least {MIN_HMAC_SECRET_LENGTH} characters."
        )

    company_name = _normalize_company_name(request.name)
    slug = _normalize_slug(request.slug)
    specs = _identity_specs(request, company_name)
    now_utc = ensure_utc(now, field_name="now") if now is not None else utc_now()
    expires_at = resolve_credential_expiration(
        settings,
        expires_at=request.credential_expires_at,
        non_expiring=request.non_expiring,
        now=now_utc,
    )

    try:
        with session_factory() as session:
            with session.begin():
                existing_id = session.execute(
                    select(Company.id).where(Company.slug == slug)
                ).scalar_one_or_none()
                if existing_id is not None:
                    raise CompanySlugAlreadyExistsError(
                        "A company with this slug already exists."
                    )

                company = Company(name=company_name, slug=slug)
                session.add(company)
                session.flush()

                created: list[tuple[Identity, IssuedCredential]] = []
                for identity_name, identity_type, role in specs:
                    identity = Identity(
                        company_id=company.id,
                        identity_name=identity_name,
                        identity_type=identity_type,
                        role=role,
                        is_active=True,
                    )
                    session.add(identity)
                    session.flush()
                    credential = issue_credential(
                        session,
                        identity.id,
                        hmac_secret,
                        expires_at=expires_at,
                    )
                    created.append((identity, credential))

                result = CompanyProvisioningResult(
                    company_id=company.id,
                    company_name=company.name,
                    company_slug=company.slug,
                    identities=tuple(
                        ProvisionedIdentity(
                            identity_id=identity.id,
                            identity_name=identity.identity_name,
                            identity_type=identity.identity_type,
                            role=identity.role,
                            credential=credential,
                        )
                        for identity, credential in created
                    ),
                )
    except IntegrityError as exc:
        if _integrity_constraint_name(exc) == "uq_companies_slug":
            raise CompanySlugAlreadyExistsError(
                "A company with this slug already exists."
            ) from exc
        raise

    return result


def _identity_sort_key(identity: Identity) -> tuple[int, str]:
    if identity.identity_type == IdentityType.FEED.value:
        return (0, identity.identity_name)
    if identity.role == ReaderRole.OPERATIONS.value:
        return (1, identity.identity_name)
    if identity.role == ReaderRole.FINANCE.value:
        return (2, identity.identity_name)
    return (3, identity.identity_name)


def inspect_company(
    session_factory: sessionmaker[Session],
    *,
    company_slug: str | None = None,
    company_id: UUID | None = None,
) -> CompanyInspection:
    """Return company, identity, and credential metadata without secrets."""

    if (company_slug is None) == (company_id is None):
        raise InvalidProvisioningInputError(
            "Provide exactly one of company_slug or company_id."
        )

    with session_factory() as session:
        query = select(Company)
        if company_slug is not None:
            query = query.where(Company.slug == company_slug.strip())
        else:
            query = query.where(Company.id == company_id)
        company = session.execute(query).scalar_one_or_none()
        if company is None:
            raise CompanyNotFoundError("Company was not found.")

        identities = session.execute(
            select(Identity).where(Identity.company_id == company.id)
        ).scalars().all()
        identities_sorted = sorted(identities, key=_identity_sort_key)

        metadata: list[CompanyIdentityMetadata] = []
        for identity in identities_sorted:
            credentials = session.execute(
                select(ApiCredential)
                .where(ApiCredential.identity_id == identity.id)
                .order_by(ApiCredential.created_at.desc(), ApiCredential.id.desc())
            ).scalars().all()
            metadata.append(
                CompanyIdentityMetadata(
                    identity_id=identity.id,
                    identity_name=identity.identity_name,
                    identity_type=identity.identity_type,
                    role=identity.role,
                    is_active=identity.is_active,
                    credentials=tuple(
                        credential_metadata(credential) for credential in credentials
                    ),
                )
            )

        return CompanyInspection(
            company_id=company.id,
            company_name=company.name,
            company_slug=company.slug,
            created_at=company.created_at,
            identities=tuple(metadata),
        )
