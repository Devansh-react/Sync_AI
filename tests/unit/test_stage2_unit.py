"""Unit tests for Stage 2 security helpers, schemas, and expiry policy."""

from __future__ import annotations

from dataclasses import fields
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.auth.api_key import extract_bearer_token
from app.core.security import constant_time_equals, ensure_utc, utc_now
from app.db.session import create_db_engine
from app.schemas.provisioning import (
    CompanyProvisionRequest,
    CompanyProvisionResponse,
    ProvisionedIdentityResponse,
)
from app.services.company_provisioning import CompanyProvisioningResult, ProvisionedIdentity
from app.services.credential_service import (
    CredentialExpirationError,
    CredentialMetadata,
    IssuedCredential,
    NonExpiringCredentialsNotAllowedError,
    resolve_credential_expiration,
)
from tests.fixtures.stage2 import make_stage2_settings

NOW = datetime(2026, 1, 15, 12, 0, tzinfo=timezone.utc)
HMAC_SECRET = "unit-stage2-hmac-secret-0123456789abcdef"


def test_create_db_engine_hides_bind_parameters() -> None:
    engine = create_db_engine(
        "postgresql+psycopg://unit_user:unit_pass@localhost:5432/unit_db"
    )
    try:
        assert engine.hide_parameters is True
    finally:
        engine.dispose()


def test_utc_helpers_reject_naive_and_normalize_aware_timestamps() -> None:
    assert utc_now().tzinfo is timezone.utc
    with pytest.raises(ValueError, match="timezone-aware"):
        ensure_utc(datetime(2026, 1, 1, 0, 0))

    offset = timezone(timedelta(hours=5, minutes=30))
    aware = datetime(2026, 1, 15, 17, 30, tzinfo=offset)
    normalized = ensure_utc(aware)
    assert normalized == NOW
    assert normalized.tzinfo is timezone.utc


def test_constant_time_equals_handles_matches_mismatches_and_missing_values() -> None:
    assert constant_time_equals("secret-value", "secret-value")
    assert not constant_time_equals("secret-value", "secret-valuE")
    assert not constant_time_equals(None, "secret-value")
    assert not constant_time_equals("secret-value", None)
    assert not constant_time_equals(None, None)
    assert not constant_time_equals("", "secret-value")


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("Bearer synq_key.secret", "synq_key.secret"),
        ("bearer\tsynq_key.secret", "synq_key.secret"),
        ("  BEARER   synq_key.secret  ", "synq_key.secret"),
        (None, None),
        ("", None),
        ("Basic synq_key.secret", None),
        ("Bearer", None),
        ("Bearer ", None),
        ("Bearer token extra", None),
        ("Bearer  token  extra", None),
    ],
)
def test_extract_bearer_token(header: str | None, expected: str | None) -> None:
    assert extract_bearer_token(header) == expected


def test_default_credential_expiration_uses_configured_ttl() -> None:
    settings = make_stage2_settings(
        credential_default_ttl_days=7,
        credential_allow_non_expiring=False,
    )
    assert resolve_credential_expiration(
        settings, expires_at=None, non_expiring=False, now=NOW
    ) == NOW + timedelta(days=7)


def test_explicit_expiration_is_normalized_to_utc() -> None:
    settings = make_stage2_settings()
    offset = timezone(timedelta(hours=-4))
    explicit = (NOW + timedelta(days=2)).astimezone(offset)
    resolved = resolve_credential_expiration(
        settings, expires_at=explicit, non_expiring=False, now=NOW
    )
    assert resolved == NOW + timedelta(days=2)
    assert resolved is not None and resolved.tzinfo is timezone.utc


def test_invalid_explicit_expiration_is_rejected() -> None:
    settings = make_stage2_settings()
    for expires_at in (
        NOW,
        NOW - timedelta(seconds=1),
        datetime(2027, 1, 1, 0, 0),  # naive
        "tomorrow",  # type: ignore[arg-type]
    ):
        with pytest.raises(CredentialExpirationError):
            resolve_credential_expiration(
                settings,
                expires_at=expires_at,  # type: ignore[arg-type]
                non_expiring=False,
                now=NOW,
            )


def test_non_expiring_requires_server_opt_in_and_no_explicit_expiration() -> None:
    disabled = make_stage2_settings(credential_allow_non_expiring=False)
    with pytest.raises(NonExpiringCredentialsNotAllowedError):
        resolve_credential_expiration(
            disabled, expires_at=None, non_expiring=True, now=NOW
        )

    enabled = make_stage2_settings(credential_allow_non_expiring=True)
    assert resolve_credential_expiration(
        enabled, expires_at=None, non_expiring=True, now=NOW
    ) is None
    with pytest.raises(CredentialExpirationError, match="cannot be combined"):
        resolve_credential_expiration(
            enabled,
            expires_at=NOW + timedelta(days=1),
            non_expiring=True,
            now=NOW,
        )


def test_provision_request_accepts_documented_minimal_payload() -> None:
    request = CompanyProvisionRequest(
        name="  Acme Manufacturing  ",
        slug="  acme-manufacturing  ",
    )
    assert request.name == "Acme Manufacturing"
    assert request.slug == "acme-manufacturing"
    assert request.feed_identity_name is None
    assert request.operations_identity_name is None
    assert request.finance_identity_name is None
    assert request.credential_expires_at is None
    assert request.non_expiring is False

    service_input = request.to_service_input()
    assert service_input.name == "Acme Manufacturing"
    assert service_input.slug == "acme-manufacturing"
    assert not hasattr(service_input, "identity_type")
    assert not hasattr(service_input, "role")


def test_provision_request_normalizes_explicit_expiration() -> None:
    offset = timezone(timedelta(hours=3))
    explicit = (utc_now() + timedelta(days=2)).astimezone(offset)
    request = CompanyProvisionRequest(
        name="Acme",
        slug="acme",
        credential_expires_at=explicit,
    )
    assert request.credential_expires_at == explicit.astimezone(timezone.utc)
    assert request.to_service_input().credential_expires_at == explicit.astimezone(
        timezone.utc
    )


@pytest.mark.parametrize(
    "extra_field",
    [
        {"identity_type": "reader"},
        {"role": "finance"},
        {"identities": []},
        {"is_platform_admin": True},
    ],
)
def test_provision_request_rejects_arbitrary_privilege_fields(
    extra_field: dict[str, object],
) -> None:
    with pytest.raises(ValidationError):
        CompanyProvisionRequest(
            name="Acme",
            slug="acme",
            **extra_field,
        )


@pytest.mark.parametrize(
    "slug",
    ["", "Acme", "acme_manufacturing", "-acme", "acme-", "acme--co", "a" * 81],
)
def test_provision_request_rejects_invalid_slugs(slug: str) -> None:
    with pytest.raises(ValidationError):
        CompanyProvisionRequest(name="Acme", slug=slug)


def test_provision_request_rejects_naive_past_and_conflicting_expiration() -> None:
    with pytest.raises(ValidationError, match="timezone-aware"):
        CompanyProvisionRequest(
            name="Acme",
            slug="acme",
            credential_expires_at="2030-01-01T00:00:00",
        )
    with pytest.raises(ValidationError, match="future"):
        CompanyProvisionRequest(
            name="Acme",
            slug="acme",
            credential_expires_at=(utc_now() - timedelta(seconds=1)).isoformat(),
        )
    with pytest.raises(ValidationError, match="cannot be combined"):
        CompanyProvisionRequest(
            name="Acme",
            slug="acme",
            non_expiring=True,
            credential_expires_at=(utc_now() + timedelta(days=1)).isoformat(),
        )


def test_response_schema_exposes_new_key_once_but_never_credential_hash() -> None:
    assert set(CompanyProvisionResponse.model_fields) == {
        "company_id",
        "company_name",
        "company_slug",
        "identities",
    }
    assert set(ProvisionedIdentityResponse.model_fields) == {
        "identity_id",
        "identity_name",
        "identity_type",
        "role",
        "credential_id",
        "key_id",
        "expires_at",
        "api_key",
    }
    assert "credential_hash" not in ProvisionedIdentityResponse.model_fields
    assert "credential_hash" not in CompanyProvisionResponse.model_fields

    company_id = uuid4()
    identity_id = uuid4()
    credential_id = uuid4()
    key_id = uuid4()
    api_key = f"synq_{key_id}." + "A" * 43
    credential = IssuedCredential(
        credential_id=credential_id,
        identity_id=identity_id,
        key_id=key_id,
        api_key=api_key,
        expires_at=NOW,
    )
    result = CompanyProvisioningResult(
        company_id=company_id,
        company_name="Acme",
        company_slug="acme",
        identities=(
            ProvisionedIdentity(
                identity_id=identity_id,
                identity_name="Acme Feed",
                identity_type="feed",
                role=None,
                credential=credential,
            ),
        ),
    )
    response = CompanyProvisionResponse.from_result(result)
    dumped = response.model_dump()
    assert dumped["identities"][0]["api_key"] == api_key
    assert "credential_hash" not in dumped["identities"][0]
    assert api_key not in repr(response)
    assert api_key not in repr(response.identities[0])
    assert api_key not in repr(result)
    assert api_key not in repr(credential)

    with pytest.raises(ValidationError):
        ProvisionedIdentityResponse(
            identity_id=identity_id,
            identity_name="Acme Feed",
            identity_type="feed",
            role=None,
            credential_id=credential_id,
            key_id=key_id,
            expires_at=NOW,
            api_key=api_key,
            credential_hash="f" * 64,  # type: ignore[call-arg]
        )


def test_service_metadata_dataclasses_have_no_secret_fields() -> None:
    assert {item.name for item in fields(CredentialMetadata)} == {
        "credential_id",
        "identity_id",
        "key_id",
        "created_at",
        "expires_at",
        "revoked_at",
        "last_used_at",
    }
    assert {item.name for item in fields(IssuedCredential)} == {
        "credential_id",
        "identity_id",
        "key_id",
        "api_key",
        "expires_at",
    }
    issued = IssuedCredential(
        credential_id=uuid4(),
        identity_id=uuid4(),
        key_id=uuid4(),
        api_key=f"synq_{uuid4()}." + "B" * 43,
        expires_at=NOW,
    )
    assert issued.api_key not in repr(issued)
