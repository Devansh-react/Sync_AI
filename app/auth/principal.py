"""Trusted request principal derived exclusively from database records."""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID


@dataclass(frozen=True, slots=True)
class AuthenticatedPrincipal:
    """Resolved company identity for one authenticated request.

    Every field is populated from the credential/identity rows loaded by the
    authentication service. Never construct this from request input.
    """

    identity_id: UUID
    company_id: UUID
    identity_type: str
    role: str | None
    credential_id: UUID
