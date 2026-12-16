"""Settings validation and secret-redaction unit tests."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.core.config import Settings


def make_settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "database_url": None,
        "postgres_host": "db.internal",
        "postgres_port": 5544,
        "postgres_db": "synq_unit",
        "postgres_user": "unit_user",
        "postgres_password": "unit-password",
        "credential_hmac_secret": None,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)  # type: ignore[arg-type]


def test_database_url_is_derived_from_postgres_fields() -> None:
    settings = make_settings()
    assert (
        settings.sqlalchemy_database_url
        == "postgresql+psycopg://unit_user:unit-password@db.internal:5544/synq_unit"
    )


def test_explicit_database_url_takes_precedence() -> None:
    settings = make_settings(
        database_url="postgresql+psycopg://explicit:pw@localhost:5432/explicit_db"
    )
    assert (
        settings.sqlalchemy_database_url
        == "postgresql+psycopg://explicit:pw@localhost:5432/explicit_db"
    )


@pytest.mark.parametrize(
    "bad_url",
    [
        "sqlite:///synq.db",
        "postgresql://user:pw@localhost:5432/synq_db",
        "postgresql+psycopg2://user:pw@localhost:5432/synq_db",
        "postgresql+psycopg://user:pw@localhost:5432/",
    ],
)
def test_invalid_database_urls_are_rejected(bad_url: str) -> None:
    with pytest.raises(ValidationError):
        make_settings(database_url=bad_url)


def test_derived_url_requires_postgres_password() -> None:
    settings = make_settings(postgres_password=None)
    with pytest.raises(ValueError, match="POSTGRES_PASSWORD"):
        _ = settings.sqlalchemy_database_url


def test_repr_never_exposes_passwords_or_secrets() -> None:
    settings = make_settings(
        database_url="postgresql+psycopg://user:super-secret-db-pw@localhost:5432/db",
        postgres_password="another-db-pw",
        credential_hmac_secret="hmac-secret-that-is-long-enough-for-tests",
    )
    rendered = repr(settings)
    assert "super-secret-db-pw" not in rendered
    assert "another-db-pw" not in rendered
    assert "hmac-secret-that-is-long-enough-for-tests" not in rendered
    assert "database_url=" not in rendered


def test_hmac_secret_validation() -> None:
    with pytest.raises(ValueError, match="CREDENTIAL_HMAC_SECRET"):
        make_settings(credential_hmac_secret=None).require_credential_hmac_secret()
    with pytest.raises(ValueError, match="at least 32"):
        make_settings(credential_hmac_secret="too-short").require_credential_hmac_secret()
    valid = "x" * 32
    assert make_settings(credential_hmac_secret=valid).require_credential_hmac_secret() == valid
