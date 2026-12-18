"""Transactional Stage 3 event ingestion.

One call owns exactly one READ COMMITTED transaction. The caller must provide a
SQLAlchemy ``Session`` with no active transaction; the FastAPI request session
is committed by authentication before the route invokes this service.

Lock order is fixed:

1. reserve ``(company_id, event_id)`` in ``ingestion_events``;
2. create or select the ``(company_id, external_document_id)`` document;
3. lock that single document row with ``SELECT ... FOR UPDATE``;
4. inspect/insert the revision and advance the latest-revision pointer.

Different documents never share a lock, so unrelated events stay concurrent.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.core.security import utc_now
from app.db.constants import (
    IngestionEventStatus,
    RevisionOperation,
    RevisionVisibility,
)
from app.db.models import Document, DocumentRevision, IngestionEvent

MAX_IDENTIFIER_LENGTH = 255
MAX_SUPPLIER_LENGTH = 255
MAX_REVISION = 2_147_483_647

_UPSERT = RevisionOperation.UPSERT.value
_WITHDRAW = RevisionOperation.WITHDRAW.value
_ALLOWED_OPERATIONS = frozenset({_UPSERT, _WITHDRAW})
_ALLOWED_VISIBILITIES = frozenset(member.value for member in RevisionVisibility)
_FINAL_STATUSES = frozenset(
    {
        IngestionEventStatus.APPLIED.value,
        IngestionEventStatus.STALE.value,
        IngestionEventStatus.DUPLICATE_REVISION.value,
    }
)


class EventIngestionError(Exception):
    """Base class for expected event-ingestion failures."""


class InvalidEventInputError(EventIngestionError):
    """The service was called with input that violates the event contract."""


class EventConflictError(EventIngestionError):
    """The event ID or revision conflicts with an already accepted record."""


class EventConsistencyError(EventIngestionError):
    """Stored state is inconsistent; refuse to overwrite it silently."""


@dataclass(frozen=True, slots=True)
class EventIngestionInput:
    """One validated-or-to-be-validated event supplied to the service."""

    event_id: str
    document_id: str
    revision: int
    operation: str
    supplier: str | None = None
    visibility: str | None = None
    excerpt: str | None = None


@dataclass(frozen=True, slots=True)
class EventIngestionResult:
    """Safe outcome returned to the API layer (external document identifier)."""

    event_id: str
    document_id: str
    revision: int
    status: str


def _is_non_empty_string(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def normalize_event_input(event: EventIngestionInput) -> EventIngestionInput:
    """Validate and normalize one event.

    Strings are stripped. Withdrawal fields are normalized to ``None`` so an
    omitted field and an explicitly ``null`` field have the same semantic
    representation in the ledger and in retry comparisons.
    """

    if not _is_non_empty_string(event.event_id):
        raise InvalidEventInputError("event_id must be a non-empty string.")
    if not _is_non_empty_string(event.document_id):
        raise InvalidEventInputError("document_id must be a non-empty string.")
    if isinstance(event.revision, bool) or not isinstance(event.revision, int):
        raise InvalidEventInputError("revision must be a positive integer.")
    if event.revision <= 0 or event.revision > MAX_REVISION:
        raise InvalidEventInputError("revision must be a positive integer.")

    event_id = event.event_id.strip()
    document_id = event.document_id.strip()
    if len(event_id) > MAX_IDENTIFIER_LENGTH:
        raise InvalidEventInputError(
            f"event_id must be at most {MAX_IDENTIFIER_LENGTH} characters."
        )
    if len(document_id) > MAX_IDENTIFIER_LENGTH:
        raise InvalidEventInputError(
            f"document_id must be at most {MAX_IDENTIFIER_LENGTH} characters."
        )

    if event.operation not in _ALLOWED_OPERATIONS:
        raise InvalidEventInputError("operation must be 'upsert' or 'withdraw'.")

    if event.operation == _UPSERT:
        if not _is_non_empty_string(event.supplier):
            raise InvalidEventInputError(
                "Upsert events require a non-empty supplier."
            )
        supplier = event.supplier.strip()
        if len(supplier) > MAX_SUPPLIER_LENGTH:
            raise InvalidEventInputError(
                f"supplier must be at most {MAX_SUPPLIER_LENGTH} characters."
            )
        if event.visibility not in _ALLOWED_VISIBILITIES:
            raise InvalidEventInputError(
                "visibility must be 'operations' or 'finance' for an upsert."
            )
        if not _is_non_empty_string(event.excerpt):
            raise InvalidEventInputError(
                "Upsert events require a non-empty excerpt."
            )
        return EventIngestionInput(
            event_id=event_id,
            document_id=document_id,
            revision=event.revision,
            operation=_UPSERT,
            supplier=supplier,
            visibility=event.visibility,
            excerpt=event.excerpt.strip(),
        )

    if any(
        value is not None
        for value in (event.supplier, event.visibility, event.excerpt)
    ):
        raise InvalidEventInputError(
            "Withdraw events must not include supplier, visibility, or excerpt."
        )
    return EventIngestionInput(
        event_id=event_id,
        document_id=document_id,
        revision=event.revision,
        operation=_WITHDRAW,
        supplier=None,
        visibility=None,
        excerpt=None,
    )


def _payload_from_normalized(event: EventIngestionInput) -> dict[str, Any]:
    return {
        "event_id": event.event_id,
        "document_id": event.document_id,
        "revision": event.revision,
        "operation": event.operation,
        "supplier": event.supplier,
        "visibility": event.visibility,
        "excerpt": event.excerpt,
    }


def normalized_payload(event: EventIngestionInput) -> dict[str, Any]:
    """Build the JSONB payload used for storage and retry comparison.

    JSONB equality ignores object key order; using the same normalized dict on
    both sides of the comparison keeps omitted and explicit-null withdrawal
    fields equivalent.
    """

    return _payload_from_normalized(normalize_event_input(event))


def _reserve_event(
    session: Session,
    company_id: UUID,
    event: EventIngestionInput,
    payload: dict[str, Any],
) -> UUID | None:
    """Insert the event reservation, returning ``None`` for an existing event.

    ``ON CONFLICT DO NOTHING`` is essential: a preceding ``SELECT`` would let
    two concurrent requests both believe they own the event. PostgreSQL makes
    the loser wait for the winner's transaction outcome and then returns no row.
    """

    return session.execute(
        pg_insert(IngestionEvent)
        .values(
            company_id=company_id,
            document_id=None,
            event_id=event.event_id,
            revision=event.revision,
            payload=payload,
            status=IngestionEventStatus.PROCESSING.value,
        )
        .on_conflict_do_nothing(index_elements=["company_id", "event_id"])
        .returning(IngestionEvent.id)
    ).scalar_one_or_none()


def _existing_event_result(
    session: Session,
    company_id: UUID,
    event: EventIngestionInput,
    payload: dict[str, Any],
) -> EventIngestionResult:
    """Resolve an event that lost the unique-index race.

    The winning transaction has committed before PostgreSQL returns no row from
    the reservation insert, so this read observes a finalized event. The event
    is never modified.
    """

    row = session.execute(
        select(
            IngestionEvent.payload,
            IngestionEvent.status,
            IngestionEvent.revision,
            IngestionEvent.document_id,
        ).where(
            IngestionEvent.company_id == company_id,
            IngestionEvent.event_id == event.event_id,
        )
    ).one_or_none()
    if row is None:
        raise EventConsistencyError("Reserved event disappeared.")

    if row.payload != payload:
        raise EventConflictError(
            "Event ID conflicts with a previously accepted event."
        )

    if row.status not in _FINAL_STATUSES or row.document_id is None:
        raise EventConsistencyError("Existing event is not finalized.")

    external_document_id = session.execute(
        select(Document.external_document_id).where(
            Document.company_id == company_id,
            Document.id == row.document_id,
        )
    ).scalar_one_or_none()
    if external_document_id is None:
        raise EventConsistencyError(
            "Existing event references a missing document."
        )

    return EventIngestionResult(
        event_id=event.event_id,
        document_id=external_document_id,
        revision=row.revision,
        status="retry",
    )


def _create_or_select_document(
    session: Session,
    company_id: UUID,
    external_document_id: str,
) -> None:
    """Create the document if absent, tolerating a concurrent creator.

    The unique constraint on ``(company_id, external_document_id)`` is the
    authority; ``ON CONFLICT DO NOTHING`` makes simultaneous initial creation
    converge on exactly one row.
    """

    inserted = session.execute(
        pg_insert(Document)
        .values(
            company_id=company_id,
            external_document_id=external_document_id,
        )
        .on_conflict_do_nothing(
            index_elements=["company_id", "external_document_id"]
        )
        .returning(Document.id)
    ).scalar_one_or_none()
    if inserted is not None:
        return

    existing = session.execute(
        select(Document.id).where(
            Document.company_id == company_id,
            Document.external_document_id == external_document_id,
        )
    ).scalar_one_or_none()
    if existing is None:
        raise EventConsistencyError(
            "Document creation conflicted but no document was found."
        )


def _lock_document(
    session: Session,
    company_id: UUID,
    external_document_id: str,
) -> Document:
    """Serialize processing for one document without locking any other row."""

    document = session.execute(
        select(Document)
        .where(
            Document.company_id == company_id,
            Document.external_document_id == external_document_id,
        )
        .with_for_update()
    ).scalar_one_or_none()
    if document is None:
        raise EventConsistencyError("Document disappeared during ingestion.")
    return document


def _current_revision(
    session: Session,
    document: Document,
) -> DocumentRevision | None:
    if document.latest_revision_id is None:
        return None

    revision = session.execute(
        select(DocumentRevision).where(
            DocumentRevision.document_id == document.id,
            DocumentRevision.id == document.latest_revision_id,
        )
    ).scalar_one_or_none()
    if revision is None:
        raise EventConsistencyError(
            "Document points at a revision that does not exist."
        )
    return revision


def _existing_revision(
    session: Session,
    document: Document,
    revision_number: int,
) -> DocumentRevision | None:
    return session.execute(
        select(DocumentRevision).where(
            DocumentRevision.document_id == document.id,
            DocumentRevision.revision == revision_number,
        )
    ).scalar_one_or_none()


def _revision_matches(
    revision: DocumentRevision,
    event: EventIngestionInput,
) -> bool:
    """Compare every business field, not just the revision number."""

    return (
        revision.operation == event.operation
        and revision.supplier == event.supplier
        and revision.visibility == event.visibility
        and revision.excerpt == event.excerpt
    )


def _insert_revision(
    session: Session,
    document: Document,
    event: EventIngestionInput,
) -> DocumentRevision:
    revision = DocumentRevision(
        document_id=document.id,
        revision=event.revision,
        operation=event.operation,
        supplier=event.supplier,
        visibility=event.visibility,
        excerpt=event.excerpt,
    )
    session.add(revision)
    session.flush()
    return revision


def _finalize_event(
    session: Session,
    company_id: UUID,
    event_row_id: UUID,
    document_id: UUID,
    final_status: str,
) -> None:
    """Set the terminal status and document link in the same transaction."""

    session.execute(
        update(IngestionEvent)
        .where(
            IngestionEvent.company_id == company_id,
            IngestionEvent.id == event_row_id,
        )
        .values(status=final_status, document_id=document_id)
        .execution_options(synchronize_session=False)
    )


def ingest_event(
    session: Session,
    company_id: UUID,
    event: EventIngestionInput,
) -> EventIngestionResult:
    """Process one event atomically and return its safe outcome.

    The caller must not already have an open transaction. All reservation,
    document, revision, pointer, and finalization writes commit together or
    roll back together.
    """

    if not isinstance(company_id, UUID):
        raise InvalidEventInputError("company_id must be a UUID.")

    normalized = normalize_event_input(event)
    payload = _payload_from_normalized(normalized)

    with session.begin():
        reserved_id = _reserve_event(session, company_id, normalized, payload)
        if reserved_id is None:
            return _existing_event_result(
                session, company_id, normalized, payload
            )

        _create_or_select_document(
            session, company_id, normalized.document_id
        )
        document = _lock_document(
            session, company_id, normalized.document_id
        )

        # Mandatory order: an already-seen revision is compared by content
        # before the incoming number is classified as stale. A stale revision
        # with different content must still be a 409, never "stale".
        existing_revision = _existing_revision(
            session, document, normalized.revision
        )
        if existing_revision is not None:
            if not _revision_matches(existing_revision, normalized):
                raise EventConflictError(
                    f"Revision {normalized.revision} conflicts with an "
                    "existing revision."
                )
            _finalize_event(
                session,
                company_id,
                reserved_id,
                document.id,
                IngestionEventStatus.DUPLICATE_REVISION.value,
            )
            return EventIngestionResult(
                event_id=normalized.event_id,
                document_id=normalized.document_id,
                revision=normalized.revision,
                status=IngestionEventStatus.DUPLICATE_REVISION.value,
            )

        current_revision = _current_revision(session, document)
        if current_revision is None:
            outcome = IngestionEventStatus.APPLIED.value
        elif normalized.revision > current_revision.revision:
            outcome = IngestionEventStatus.APPLIED.value
        elif normalized.revision < current_revision.revision:
            outcome = IngestionEventStatus.STALE.value
        else:
            # Equal revision but no matching history row: never overwrite the
            # pointer or pretend the event was handled.
            raise EventConsistencyError(
                "Document latest revision does not match its revision history."
            )

        revision = _insert_revision(session, document, normalized)
        if outcome == IngestionEventStatus.APPLIED.value:
            document.latest_revision_id = revision.id
            document.updated_at = utc_now()
            # Flush the pointer before finalizing so a failure at either point
            # is still rolled back as one unit (and tests can observe it).
            session.flush()

        _finalize_event(
            session,
            company_id,
            reserved_id,
            document.id,
            outcome,
        )
        return EventIngestionResult(
            event_id=normalized.event_id,
            document_id=normalized.document_id,
            revision=normalized.revision,
            status=outcome,
        )
