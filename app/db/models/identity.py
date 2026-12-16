"""Feed and reader identity model."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.constants import IdentityType, ReaderRole

_ALLOWED_IDENTITY_TYPES = frozenset(member.value for member in IdentityType)
_ALLOWED_READER_ROLES = frozenset(member.value for member in ReaderRole)


class Identity(Base):
    """An authenticated feed or reader identity owned by one company."""

    __tablename__ = "identities"
    __table_args__ = (
        UniqueConstraint(
            "company_id",
            "identity_name",
            name="uq_identities_company_identity_name",
        ),
        CheckConstraint(
            "identity_type IN ('feed', 'reader')",
            name="ck_identities_identity_type",
        ),
        CheckConstraint(
            "(identity_type = 'feed' AND role IS NULL) OR "
            "(identity_type = 'reader' AND role IS NOT NULL "
            "AND role IN ('finance', 'operations'))",
            name="ck_identities_identity_type_role",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("gen_random_uuid()"),
    )
    company_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("companies.id", name="fk_identities_company_id"),
        nullable=False,
    )
    identity_name: Mapped[str] = mapped_column(String(100), nullable=False)
    identity_type: Mapped[str] = mapped_column(String(20), nullable=False)
    role: Mapped[str | None] = mapped_column(String(20), nullable=True)
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=text("true"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    def validate(self) -> None:
        """Mirror the identity type/role CHECK constraints before flush."""

        if self.identity_type not in _ALLOWED_IDENTITY_TYPES:
            raise ValueError(
                "identity_type must be 'feed' or 'reader' "
                f"(got {self.identity_type!r})."
            )
        if self.identity_type == IdentityType.FEED.value:
            if self.role is not None:
                raise ValueError("Feed identities must have role=None.")
            return
        if self.role not in _ALLOWED_READER_ROLES:
            raise ValueError(
                "Reader identities must have role 'finance' or 'operations' "
                f"(got {self.role!r})."
            )
