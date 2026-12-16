"""Role and identity-type authorization dependencies."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Header, HTTPException, status

from app.auth.api_key import extract_bearer_token
from app.auth.dependencies import get_current_principal
from app.auth.principal import AuthenticatedPrincipal
from app.core.config import Settings, get_settings
from app.core.security import constant_time_equals
from app.db.constants import IdentityType, ReaderRole

_INSUFFICIENT_PERMISSIONS = "Insufficient permissions."


def _forbidden() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail=_INSUFFICIENT_PERMISSIONS,
    )


def require_feed_identity(
    principal: Annotated[AuthenticatedPrincipal, Depends(get_current_principal)],
) -> AuthenticatedPrincipal:
    """Allow only an active company ``feed`` identity (role NULL)."""

    if principal.identity_type != IdentityType.FEED.value or principal.role is not None:
        raise _forbidden()
    return principal


def require_reader_identity(
    principal: Annotated[AuthenticatedPrincipal, Depends(get_current_principal)],
) -> AuthenticatedPrincipal:
    """Allow only company reader identities with finance/operations role."""

    if (
        principal.identity_type != IdentityType.READER.value
        or principal.role not in {role.value for role in ReaderRole}
    ):
        raise _forbidden()
    return principal


def _platform_auth_failed() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Platform administrator authentication failed.",
    )


def require_platform_admin(
    x_platform_admin_key: Annotated[
        str | None, Header(alias="X-Platform-Admin-Key")
    ] = None,
    authorization: Annotated[str | None, Header(alias="Authorization")] = None,
    settings: Settings = Depends(get_settings),
) -> None:
    """Authenticate the separate platform administrator secret.

    Preferred header: ``X-Platform-Admin-Key``. For operator convenience the
    same platform secret may also be sent as ``Authorization: Bearer <key>``;
    company API keys are still rejected because this never touches company
    credentials. The comparison is constant-time and fail-closed.
    """

    try:
        expected = settings.require_platform_admin_api_key()
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Platform administration is not configured.",
        ) from None

    if x_platform_admin_key is not None:
        provided = x_platform_admin_key
    else:
        provided = extract_bearer_token(authorization)

    if not constant_time_equals(provided, expected):
        raise _platform_auth_failed()
