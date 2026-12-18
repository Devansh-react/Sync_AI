"""Strict request/response schemas for the Stage 4 Answer API."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

from app.services.answer_service import (
    SUPPORTED_QUESTION,
    AnswerResult,
    is_supported_question,
)

AnswerText = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, strict=True),
]
AnswerStatus = Literal[
    "answered",
    "insufficient_evidence",
    "conflicting_evidence",
]
PositiveNetDays = Annotated[int, Field(strict=True, gt=0)]


class AnswerRequest(BaseModel):
    """One supported supplier question.

    ``extra="forbid"`` rejects unexpected fields, including caller-supplied
    ``company_id`` and ``role``. Tenancy and role come only from the
    authenticated principal.
    """

    model_config = ConfigDict(extra="forbid")

    supplier: AnswerText
    question: AnswerText

    @model_validator(mode="after")
    def _validate_supported_question(self) -> AnswerRequest:
        if not is_supported_question(self.question):
            raise ValueError(
                f"Unsupported question. Only '{SUPPORTED_QUESTION}' is supported."
            )
        return self


class CitationResponse(BaseModel):
    """Exact evidence citation for one valid extracted line."""

    model_config = ConfigDict(extra="forbid")

    document_id: str
    revision: PositiveNetDays
    supplier: str
    evidence: str


class AnswerResponse(BaseModel):
    """Strict three-field response for every successful answer."""

    model_config = ConfigDict(extra="forbid")

    status: AnswerStatus
    net_days: PositiveNetDays | None
    citations: list[CitationResponse]

    @model_validator(mode="after")
    def _validate_answer_shape(self) -> AnswerResponse:
        if self.status == "answered":
            if self.net_days is None or not self.citations:
                raise ValueError(
                    "answered responses require net_days and citations."
                )
        elif self.status == "insufficient_evidence":
            if self.net_days is not None or self.citations:
                raise ValueError(
                    "insufficient_evidence responses require null net_days "
                    "and empty citations."
                )
        elif self.net_days is not None or not self.citations:
            raise ValueError(
                "conflicting_evidence responses require null net_days and "
                "non-empty citations."
            )
        return self

    @classmethod
    def from_result(cls, result: AnswerResult) -> AnswerResponse:
        return cls(
            status=result.status,
            net_days=result.net_days,
            citations=[
                CitationResponse(
                    document_id=citation.document_id,
                    revision=citation.revision,
                    supplier=citation.supplier,
                    evidence=citation.evidence,
                )
                for citation in result.citations
            ],
        )
