"""Immutable-style revision history model for documents."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.constants import RevisionOperation, RevisionVisibility

_ALLOWED_OPERATIONS = frozenset(member.value for member in RevisionOperation)
_ALLOWED_VISIBILITIES = frozenset(member.value for member in RevisionVisibility)


class DocumentRevision(Base):
    """One historical revision (upsert or withdrawal) of a document."""

    __tablename__ = "document_revisions"

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("gen_random_uuid()"),
    )
    document_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), nullable=False
    )
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    operation: Mapped[str] = mapped_column(String(20), nullable=False)
    supplier: Mapped[str | None] = mapped_column(String(255), nullable=True)
    visibility: Mapped[str | None] = mapped_column(String(20), nullable=True)
    excerpt: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["document_id"],
            ["documents.id"],
            name="fk_document_revisions_document_id",
        ),
        UniqueConstraint(
            "document_id",
            "revision",
            name="uq_document_revisions_document_revision",
        ),
        UniqueConstraint(
            "document_id",
            "id",
            name="uq_document_revisions_document_id_id",
        ),
        CheckConstraint(
            "revision > 0",
            name="ck_document_revisions_revision_positive",
        ),
        CheckConstraint(
            "operation IN ('upsert', 'withdraw')",
            name="ck_document_revisions_operation_valid",
        ),
        CheckConstraint(
            "visibility IS NULL OR visibility IN ('finance', 'operations')",
            name="ck_document_revisions_visibility_valid",
        ),
        CheckConstraint(
            "(operation = 'upsert' AND supplier IS NOT NULL "
            "AND visibility IS NOT NULL AND excerpt IS NOT NULL) OR "
            "(operation = 'withdraw' AND supplier IS NULL "
            "AND visibility IS NULL AND excerpt IS NULL)",
            name="ck_document_revisions_operation_fields",
        ),
        Index(
            "idx_revisions_supplier_normalized",
            func.lower(func.btrim(supplier)),
        ),
    )

    def validate(self) -> None:
        """Mirror revision CHECK constraints before flush."""

        if (
            isinstance(self.revision, bool)
            or not isinstance(self.revision, int)
            or self.revision <= 0
        ):
            raise ValueError("revision must be an integer greater than zero.")
        if self.operation not in _ALLOWED_OPERATIONS:
            raise ValueError("operation must be 'upsert' or 'withdraw'.")

        if self.operation == RevisionOperation.UPSERT.value:
            if self.visibility not in _ALLOWED_VISIBILITIES:
                raise ValueError(
                    "visibility must be 'finance' or 'operations' for an upsert."
                )
            if self.supplier is None or self.excerpt is None:
                raise ValueError(
                    "Upsert revisions require supplier, visibility, and excerpt."
                )
            return

        if any(
            value is not None
            for value in (self.supplier, self.visibility, self.excerpt)
        ):
            raise ValueError(
                "Withdraw revisions require supplier, visibility, and excerpt to be NULL."
            )
