"""Reusable FastAPI authentication dependencies."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends, Header, HTTPException, status
from sqlalchemy.orm import Session, sessionmaker

from app.auth.api_key import extract_bearer_token
from app.auth.principal import AuthenticatedPrincipal
from app.core.config import Settings, get_settings
from app.db.session import get_session_factory
from app.services.authentication_service import (
    AuthenticationError,
    authenticate_api_key,
)

_AUTHENTICATION_FAILED = "Authentication failed."


def get_db_session(
    session_factory: Annotated[
        sessionmaker[Session], Depends(get_session_factory)
    ],
) -> Iterator[Session]:
    """Yield one SQLAlchemy session per request and always close it."""

    session = session_factory()
    try:
        yield session
    finally:
        session.close()


def authentication_error() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=_AUTHENTICATION_FAILED,
        headers={"WWW-Authenticate": "Bearer"},
    )


def get_current_principal(
    authorization: Annotated[str | None, Header(alias="Authorization")] = None,
    session: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> AuthenticatedPrincipal:
    """Authenticate ``Authorization: Bearer synq_<key_id>.<secret>``.

    All failures (missing/malformed header, unknown key ID, bad secret, expired
    or revoked credential, inactive identity) produce the same HTTP 401 body.
    """

    raw_api_key = extract_bearer_token(authorization)
    if raw_api_key is None:
        raise authentication_error()

    try:
        hmac_secret = settings.require_credential_hmac_secret()
        principal = authenticate_api_key(
            session,
            raw_api_key,
            hmac_secret,
            settings,
        )
    except (AuthenticationError, ValueError):
        raise authentication_error() from None

    # Commit the throttled last_used_at write (or the read-only auth
    # transaction) before endpoint work begins.
    session.commit()
    return principal
