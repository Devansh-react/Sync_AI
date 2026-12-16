"""Pydantic request/response schemas for company provisioning."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from app.services.company_provisioning import (
    CompanyProvisioningInput,
    CompanyProvisioningResult,
)

SLUG_REGEX = r"^[a-z0-9]+(?:-[a-z0-9]+)*$"

CompanyName = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=120),
]
CompanySlug = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=1,
        max_length=80,
        pattern=SLUG_REGEX,
    ),
]
IdentityName = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=100),
]


class CompanyProvisionRequest(BaseModel):
    """Protected admin registration payload; unknown fields are rejected."""

    model_config = ConfigDict(extra="forbid")

    name: CompanyName
    slug: CompanySlug
    feed_identity_name: IdentityName | None = None
    operations_identity_name: IdentityName | None = None
    finance_identity_name: IdentityName | None = None
    credential_expires_at: datetime | None = None
    non_expiring: bool = False

    @field_validator("credential_expires_at")
    @classmethod
    def _validate_expiration(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("credential_expires_at must be timezone-aware.")
        normalized = value.astimezone(timezone.utc)
        if normalized <= datetime.now(timezone.utc):
            raise ValueError("credential_expires_at must be in the future.")
        return normalized

    @model_validator(mode="after")
    def _reject_conflicting_non_expiring(self) -> CompanyProvisionRequest:
        if self.non_expiring and self.credential_expires_at is not None:
            raise ValueError(
                "credential_expires_at cannot be combined with non_expiring=true."
            )
        return self

    def to_service_input(self) -> CompanyProvisioningInput:
        return CompanyProvisioningInput(
            name=self.name,
            slug=self.slug,
            feed_identity_name=self.feed_identity_name,
            operations_identity_name=self.operations_identity_name,
            finance_identity_name=self.finance_identity_name,
            credential_expires_at=self.credential_expires_at,
            non_expiring=self.non_expiring,
        )


class ProvisionedIdentityResponse(BaseModel):
    """One provisioned identity; api_key is present only in this creation response."""

    model_config = ConfigDict(extra="forbid")

    identity_id: UUID
    identity_name: str
    identity_type: str
    role: str | None
    credential_id: UUID
    key_id: UUID
    expires_at: datetime | None
    api_key: str = Field(repr=False)


class CompanyProvisionResponse(BaseModel):
    """Registration response. No credential hash field exists in this schema."""

    model_config = ConfigDict(extra="forbid")

    company_id: UUID
    company_name: str
    company_slug: str
    identities: list[ProvisionedIdentityResponse]

    @classmethod
    def from_result(
        cls,
        result: CompanyProvisioningResult,
    ) -> CompanyProvisionResponse:
        return cls(
            company_id=result.company_id,
            company_name=result.company_name,
            company_slug=result.company_slug,
            identities=[
                ProvisionedIdentityResponse(
                    identity_id=identity.identity_id,
                    identity_name=identity.identity_name,
                    identity_type=identity.identity_type,
                    role=identity.role,
                    credential_id=identity.credential.credential_id,
                    key_id=identity.credential.key_id,
                    expires_at=identity.credential.expires_at,
                    api_key=identity.credential.api_key,
                )
                for identity in result.identities
            ],
        )
