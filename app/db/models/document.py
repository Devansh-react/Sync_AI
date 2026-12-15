"""Current-state document model."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class Document(Base):
    """A document owned by a company, pointing at its latest revision.

    The composite foreign key ``(id, latest_revision_id) ->
    document_revisions(document_id, id)`` guarantees that the pointer references
    a revision of the same document. ``latest_revision_id`` is nullable only so
    the document row can be created before its first revision; Stage 3 must set
    it in the same transaction that records the first revision.

    ``use_alter=True`` breaks the table-creation cycle in metadata; the Alembic
    migration adds this FK explicitly after both tables exist.
    """

    __tablename__ = "documents"
    __table_args__ = (
        UniqueConstraint(
            "company_id",
            "external_document_id",
            name="uq_documents_company_external_id",
        ),
        UniqueConstraint("company_id", "id", name="uq_documents_company_id_id"),
        ForeignKeyConstraint(
            ["id", "latest_revision_id"],
            ["document_revisions.document_id", "document_revisions.id"],
            name="fk_documents_latest_revision",
            use_alter=True,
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
        ForeignKey("companies.id", name="fk_documents_company_id"),
        nullable=False,
    )
    external_document_id: Mapped[str] = mapped_column(String(255), nullable=False)
    latest_revision_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )
