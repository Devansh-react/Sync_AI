"""Deterministic, evidence-backed supplier answers.

The service performs one READ COMMITTED SELECT. It joins each company document
to the revision referenced by ``documents.latest_revision_id`` and applies
withdrawal/visibility/supplier filters only after that join. Older revisions
are never considered, so an inaccessible or withdrawn latest revision cannot
fall back to historical content.
"""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.constants import ReaderRole, RevisionOperation, RevisionVisibility
from app.db.models import Document, DocumentRevision
from app.services.payment_term_extractor import extract_payment_terms

SUPPORTED_QUESTION = "What are the payment terms?"
_SUPPORTED_QUESTION_FOLDED = SUPPORTED_QUESTION.casefold()

_OPERATIONS = ReaderRole.OPERATIONS.value
_FINANCE = ReaderRole.FINANCE.value
_OPERATIONS_VISIBILITY = RevisionVisibility.OPERATIONS.value
_FINANCE_VISIBILITY = RevisionVisibility.FINANCE.value
_ALLOWED_ROLES = frozenset({_OPERATIONS, _FINANCE})

ANSWER_ANSWERED = "answered"
ANSWER_INSUFFICIENT = "insufficient_evidence"
ANSWER_CONFLICTING = "conflicting_evidence"


class InvalidAnswerInputError(Exception):
    """The answer request violates the supported input contract."""


@dataclass(frozen=True, slots=True)
class EvidenceRecord:
    """One extracted evidence line retained internally before resolution."""

    document_id: str
    revision: int
    supplier: str
    visibility: str
    evidence: str
    net_days: int


@dataclass(frozen=True, slots=True)
class Citation:
    """Public citation for one extracted evidence line."""

    document_id: str
    revision: int
    supplier: str
    evidence: str


@dataclass(frozen=True, slots=True)
class AnswerResult:
    """Deterministic answer with optional value and citations."""

    status: str
    net_days: int | None
    citations: tuple[Citation, ...]


def normalize_supplier(value: object) -> str:
    """Validate and trim a supplier request value."""

    if not isinstance(value, str):
        raise InvalidAnswerInputError("supplier must be a non-empty string.")
    normalized = value.strip()
    if not normalized:
        raise InvalidAnswerInputError("supplier must be a non-empty string.")
    return normalized


def is_supported_question(value: object) -> bool:
    """Return whether a trimmed question is the one supported question."""

    return (
        isinstance(value, str)
        and value.strip().casefold() == _SUPPORTED_QUESTION_FOLDED
    )


def normalize_question(value: object) -> str:
    """Validate and trim the one supported payment-term question."""

    if not isinstance(value, str):
        raise InvalidAnswerInputError("question must be a non-empty string.")
    normalized = value.strip()
    if not normalized:
        raise InvalidAnswerInputError("question must be a non-empty string.")
    if normalized.casefold() != _SUPPORTED_QUESTION_FOLDED:
        raise InvalidAnswerInputError(
            "Unsupported question. Only 'What are the payment terms?' is supported."
        )
    return normalized


def _visible_visibilities(role: str | None) -> tuple[str, ...]:
    if role == _OPERATIONS:
        return (_OPERATIONS_VISIBILITY,)
    if role == _FINANCE:
        return (_OPERATIONS_VISIBILITY, _FINANCE_VISIBILITY)
    raise InvalidAnswerInputError("Unsupported reader role.")


def _retrieve_latest_revisions(
    session: Session,
    company_id: UUID,
    supplier: str,
    role: str | None,
):
    """Return latest-revision rows for matching documents in one statement.

    The join is to ``documents.latest_revision_id``. Operation, supplier, and
    visibility predicates are applied to that joined latest revision only;
    historical revisions are never selected as candidates.
    """

    normalized_supplier = supplier.strip().casefold()
    statement = (
        select(
            Document.external_document_id.label("document_id"),
            DocumentRevision.revision.label("revision"),
            DocumentRevision.supplier.label("supplier"),
            DocumentRevision.visibility.label("visibility"),
            DocumentRevision.excerpt.label("excerpt"),
        )
        .join(
            DocumentRevision,
            DocumentRevision.id == Document.latest_revision_id,
        )
        .where(
            Document.company_id == company_id,
            DocumentRevision.operation == RevisionOperation.UPSERT.value,
            func.lower(func.btrim(DocumentRevision.supplier))
            == normalized_supplier,
            DocumentRevision.visibility.in_(_visible_visibilities(role)),
        )
        .order_by(
            Document.external_document_id.asc(),
            DocumentRevision.revision.asc(),
        )
    )
    return session.execute(statement).all()


def _collect_evidence(rows) -> tuple[EvidenceRecord, ...]:
    evidence: list[EvidenceRecord] = []
    for row in rows:
        if not row.supplier or not row.excerpt:
            continue
        for extracted in extract_payment_terms(row.excerpt):
            evidence.append(
                EvidenceRecord(
                    document_id=row.document_id,
                    revision=row.revision,
                    supplier=row.supplier,
                    visibility=row.visibility,
                    evidence=extracted.evidence,
                    net_days=extracted.net_days,
                )
            )
    return tuple(evidence)


def _resolve(evidence: tuple[EvidenceRecord, ...]) -> AnswerResult:
    citations = tuple(
        Citation(
            document_id=record.document_id,
            revision=record.revision,
            supplier=record.supplier,
            evidence=record.evidence,
        )
        for record in evidence
    )
    if not evidence:
        return AnswerResult(ANSWER_INSUFFICIENT, None, ())
    values = {record.net_days for record in evidence}
    if len(values) > 1:
        return AnswerResult(ANSWER_CONFLICTING, None, citations)
    return AnswerResult(ANSWER_ANSWERED, next(iter(values)), citations)


def answer_supplier_question(
    session: Session,
    company_id: UUID,
    role: str | None,
    supplier: str,
    question: str,
) -> AnswerResult:
    """Answer the supported question for one company-scoped supplier.

    The session must not require a write transaction. A single SELECT observes
    one READ COMMITTED statement snapshot; no document locks are acquired.
    """

    if not isinstance(company_id, UUID):
        raise InvalidAnswerInputError("company_id must be a UUID.")
    supplier_clean = normalize_supplier(supplier)
    normalize_question(question)

    rows = _retrieve_latest_revisions(
        session,
        company_id,
        supplier_clean,
        role,
    )
    return _resolve(_collect_evidence(rows))
