"""Ingestion event ledger model."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.constants import IngestionEventStatus

_ALLOWED_STATUSES = frozenset(member.value for member in IngestionEventStatus)


class IngestionEvent(Base):
    """Event ledger row supporting idempotency and duplicate detection.

    A transaction may reserve the event with ``status='processing'`` and a NULL
    ``document_id`` before creating/locking the document. Before commit it must
    populate ``document_id`` and set one of the final statuses. The deferred
    constraint trigger added by the migration rejects any committed row that is
    not finalized.
    """

    __tablename__ = "ingestion_events"
    __table_args__ = (
        ForeignKeyConstraint(
            ["company_id"],
            ["companies.id"],
            name="fk_ingestion_events_company_id",
        ),
        ForeignKeyConstraint(
            ["company_id", "document_id"],
            ["documents.company_id", "documents.id"],
            name="fk_ingestion_events_company_document",
        ),
        UniqueConstraint(
            "company_id",
            "event_id",
            name="uq_ingestion_events_company_event",
        ),
        CheckConstraint(
            "revision > 0",
            name="ck_ingestion_events_revision_positive",
        ),
        CheckConstraint(
            "status IN ('processing', 'applied', 'stale', 'duplicate_revision')",
            name="ck_ingestion_events_status_valid",
        ),
        CheckConstraint(
            "status = 'processing' OR document_id IS NOT NULL",
            name="ck_ingestion_events_final_requires_document",
        ),
        Index(
            "idx_events_company_document_revision",
            "company_id",
            "document_id",
            "revision",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("gen_random_uuid()"),
    )
    company_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    document_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), nullable=True
    )
    event_id: Mapped[str] = mapped_column(String(255), nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    status: Mapped[str] = mapped_column(String(30), nullable=False)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    def validate(self) -> None:
        """Mirror event CHECK constraints before flush.

        ``processing`` is intentionally valid for an in-flight reservation only;
        a deferred database trigger enforces finalization at COMMIT.
        """

        if (
            isinstance(self.revision, bool)
            or not isinstance(self.revision, int)
            or self.revision <= 0
        ):
            raise ValueError("revision must be an integer greater than zero.")
        if self.status not in _ALLOWED_STATUSES:
            raise ValueError(
                "status must be one of 'processing', 'applied', 'stale', "
                f"'duplicate_revision' (got {self.status!r})."
            )
        if self.payload is None:
            raise ValueError("payload is required.")
        if (
            self.status != IngestionEventStatus.PROCESSING.value
            and self.document_id is None
        ):
            raise ValueError("Finalized events must reference a document_id.")
