"""Small security helpers shared by authentication and administration."""

from __future__ import annotations

import hmac
from datetime import datetime, timezone


def utc_now() -> datetime:
    """Return the current UTC time as a timezone-aware datetime."""

    return datetime.now(timezone.utc)


def ensure_utc(value: datetime, *, field_name: str = "timestamp") -> datetime:
    """Normalize an aware datetime to UTC; reject naive datetimes."""

    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must be timezone-aware.")
    return value.astimezone(timezone.utc)


def constant_time_equals(provided: str | None, expected: str | None) -> bool:
    """Compare two secrets without short-circuiting on the first mismatch."""

    if provided is None or expected is None:
        return False
    return hmac.compare_digest(
        provided.encode("utf-8"),
        expected.encode("utf-8"),
    )
