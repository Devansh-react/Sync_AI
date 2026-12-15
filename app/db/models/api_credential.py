"""API credential model. Only key IDs and HMAC-SHA256 hashes are stored."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    LargeBinary,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class ApiCredential(Base):
    """A credential belonging to an identity.

    Multiple credentials per identity are allowed, which supports rotation,
    expiration, and revocation. Plaintext API keys are never stored.
    """

    __tablename__ = "api_credentials"
    __table_args__ = (
        UniqueConstraint("key_id", name="uq_api_credentials_key_id"),
        CheckConstraint(
            "octet_length(credential_hash) = 32",
            name="ck_api_credentials_hash_length",
        ),
        Index("idx_api_credentials_identity_id", "identity_id"),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("gen_random_uuid()"),
    )
    identity_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("identities.id", name="fk_api_credentials_identity_id"),
        nullable=False,
    )
    key_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    credential_hash: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_used_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    def validate(self) -> None:
        """Check the pieces that do not require database access."""

        if self.key_id is None:
            raise ValueError("key_id is required.")
        if not isinstance(self.credential_hash, (bytes, bytearray, memoryview)):
            raise ValueError("credential_hash must be raw bytes.")
        if len(self.credential_hash) != 32:
            raise ValueError("credential_hash must be exactly 32 bytes (HMAC-SHA256).")
