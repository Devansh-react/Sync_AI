"""Allowed domain values mirrored by PostgreSQL CHECK constraints."""

from enum import StrEnum


class IdentityType(StrEnum):
    FEED = "feed"
    READER = "reader"


class ReaderRole(StrEnum):
    FINANCE = "finance"
    OPERATIONS = "operations"


class RevisionOperation(StrEnum):
    UPSERT = "upsert"
    WITHDRAW = "withdraw"


class RevisionVisibility(StrEnum):
    FINANCE = "finance"
    OPERATIONS = "operations"


class IngestionEventStatus(StrEnum):
    PROCESSING = "processing"
    APPLIED = "applied"
    STALE = "stale"
    DUPLICATE_REVISION = "duplicate_revision"


assert set(ReaderRole) == set(RevisionVisibility)
