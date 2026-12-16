"""Protected platform-administrator company registration API."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session, sessionmaker

from app.auth.permissions import require_platform_admin
from app.core.config import Settings, get_settings
from app.db.session import get_session_factory
from app.schemas.provisioning import (
    CompanyProvisionRequest,
    CompanyProvisionResponse,
)
from app.services import company_provisioning
from app.services.credential_service import (
    CredentialError,
    NonExpiringCredentialsNotAllowedError,
)
from app.services.company_provisioning import (
    CompanyNotFoundError,
    CompanySlugAlreadyExistsError,
    InvalidProvisioningInputError,
)

router = APIRouter(
    prefix="/admin",
    tags=["platform-admin"],
    dependencies=[Depends(require_platform_admin)],
)


@router.post(
    "/companies",
    response_model=CompanyProvisionResponse,
    status_code=status.HTTP_201_CREATED,
)
def register_company(
    payload: CompanyProvisionRequest,
    session_factory: Annotated[
        sessionmaker[Session], Depends(get_session_factory)
    ],
    settings: Annotated[Settings, Depends(get_settings)],
) -> CompanyProvisionResponse:
    """Provision a company and return its initial API keys exactly once."""

    try:
        hmac_secret = settings.require_credential_hmac_secret()
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Credential issuance is not configured.",
        ) from None

    try:
        result = company_provisioning.provision_company(
            session_factory,
            payload.to_service_input(),
            hmac_secret,
            settings,
        )
    except CompanySlugAlreadyExistsError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A company with this slug already exists.",
        ) from None
    except NonExpiringCredentialsNotAllowedError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from None
    except CredentialError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from None
    except (InvalidProvisioningInputError, CompanyNotFoundError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from None

    return CompanyProvisionResponse.from_result(result)
