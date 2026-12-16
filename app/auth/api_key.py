"""Bearer token extraction and API-key helpers for request authentication."""

from __future__ import annotations

import re

from app.core.credentials import (
    GeneratedApiCredential,
    ParsedApiKey,
    generate_api_credential,
    parse_api_key,
    verify_api_key,
)

_BEARER_RE = re.compile(r"^Bearer[ \t]+(\S+)$", re.IGNORECASE)


def extract_bearer_token(authorization: str | None) -> str | None:
    """Extract the token from ``Authorization: Bearer <token>``.

    Any missing, malformed, or non-Bearer header returns ``None``; callers must
    turn that into a generic HTTP 401 without echoing the header value.
    """

    if not isinstance(authorization, str):
        return None
    match = _BEARER_RE.fullmatch(authorization.strip())
    if match is None:
        return None
    return match.group(1)


__all__ = [
    "GeneratedApiCredential",
    "ParsedApiKey",
    "extract_bearer_token",
    "generate_api_credential",
    "parse_api_key",
    "verify_api_key",
]
