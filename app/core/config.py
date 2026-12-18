"""Application settings shared by the app, Alembic, and operational scripts."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL, make_url

PROJECT_ROOT = Path(__file__).resolve().parents[2]
MIN_HMAC_SECRET_LENGTH = 32
MIN_PLATFORM_ADMIN_KEY_LENGTH = 32


class Settings(BaseSettings):
    """Environment-driven settings.

    ``DATABASE_URL`` is authoritative when set. Otherwise the URL is assembled
    from the ``POSTGRES_*`` fields so Docker Compose and the app can share the
    same environment file.
    """

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    app_name: str = "Synq AI"
    app_env: str = "development"

    # Comma-separated browser origins allowed by CORS. Empty disables CORS
    # headers. "*" allows any origin; safe only because the API never uses
    # cookies/credentials (authentication is always an explicit bearer key).
    cors_allowed_origins: str = ""

    database_url: str | None = Field(default=None, repr=False)
    postgres_host: str = "localhost"
    postgres_port: int = Field(default=5432, ge=1, le=65535)
    postgres_db: str = "synq_db"
    postgres_user: str = "synq_user"
    postgres_password: SecretStr | None = None

    credential_hmac_secret: SecretStr | None = None

    # Platform administration is deliberately separate from company API keys.
    platform_admin_api_key: SecretStr | None = Field(default=None, repr=False)

    # New credentials expire by default; non-expiring credentials require an
    # explicit configuration opt-in and an explicit request flag.
    credential_default_ttl_days: int = Field(default=365, ge=1, le=3650)
    credential_allow_non_expiring: bool = False

    # Avoid a write on every authenticated request. 0 means update every time.
    credential_last_used_update_interval_seconds: int = Field(
        default=300, ge=0, le=86400
    )
    credential_rotation_grace_minutes: int = Field(default=15, ge=1, le=1440)

    @field_validator("database_url", mode="before")
    @classmethod
    def _empty_database_url_is_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("database_url")
    @classmethod
    def _validate_database_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        url = make_url(value)
        if url.get_backend_name() != "postgresql" or url.get_driver_name() != "psycopg":
            raise ValueError(
                "DATABASE_URL must use the PostgreSQL psycopg 3 driver "
                "(postgresql+psycopg://...)."
            )
        if not url.database:
            raise ValueError("DATABASE_URL must include a database name.")
        return value

    @property
    def cors_origins(self) -> tuple[str, ...]:
        """Parsed, de-duplicated CORS allowlist; empty tuple disables CORS."""

        origins: list[str] = []
        for raw in self.cors_allowed_origins.split(","):
            origin = raw.strip().rstrip("/")
            if origin and origin not in origins:
                origins.append(origin)
        return tuple(origins)

    @property
    def sqlalchemy_database_url(self) -> str:
        """Return the SQLAlchemy URL, deriving it from POSTGRES_* if needed."""

        if self.database_url:
            return self.database_url
        if self.postgres_password is None:
            raise ValueError(
                "Set DATABASE_URL or POSTGRES_PASSWORD in the environment or .env file."
            )
        return URL.create(
            drivername="postgresql+psycopg",
            username=self.postgres_user,
            password=self.postgres_password.get_secret_value(),
            host=self.postgres_host,
            port=self.postgres_port,
            database=self.postgres_db,
        ).render_as_string(hide_password=False)

    def require_credential_hmac_secret(self) -> str:
        """Return the HMAC secret or fail closed if it is absent or too weak."""

        if self.credential_hmac_secret is None:
            raise ValueError("CREDENTIAL_HMAC_SECRET must be configured.")
        secret = self.credential_hmac_secret.get_secret_value()
        if len(secret) < MIN_HMAC_SECRET_LENGTH:
            raise ValueError(
                f"CREDENTIAL_HMAC_SECRET must be at least {MIN_HMAC_SECRET_LENGTH} characters."
            )
        return secret

    def require_platform_admin_api_key(self) -> str:
        """Return the platform administrator key or fail closed."""

        if self.platform_admin_api_key is None:
            raise ValueError("PLATFORM_ADMIN_API_KEY must be configured.")
        key = self.platform_admin_api_key.get_secret_value()
        if len(key) < MIN_PLATFORM_ADMIN_KEY_LENGTH:
            raise ValueError(
                "PLATFORM_ADMIN_API_KEY must be at least "
                f"{MIN_PLATFORM_ADMIN_KEY_LENGTH} characters."
            )
        return key


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
