"""Strict request/response schemas for the Stage 3 event ingestion API."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from app.db.constants import RevisionOperation
from app.services.event_ingestion_service import (
    EventIngestionInput,
    EventIngestionResult,
    MAX_IDENTIFIER_LENGTH,
    MAX_REVISION,
    MAX_SUPPLIER_LENGTH,
)

EventIdentifier = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=1,
        max_length=MAX_IDENTIFIER_LENGTH,
        strict=True,
    ),
]
Supplier = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=1,
        max_length=MAX_SUPPLIER_LENGTH,
        strict=True,
    ),
]
Excerpt = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, strict=True),
]
RevisionNumber = Annotated[
    int, Field(strict=True, gt=0, le=MAX_REVISION)
]
Visibility = Literal["operations", "finance"]


class EventRequest(BaseModel):
    """One upsert or withdrawal event.

    ``extra="forbid"`` rejects unexpected fields, including any caller-supplied
    ``company_id``: tenancy comes only from the authenticated principal.
    Withdrawal fields may be omitted or explicitly ``null``; upsert fields are
    required. Supplying upsert fields on a withdrawal is rejected.
    """

    model_config = ConfigDict(extra="forbid")

    event_id: EventIdentifier
    document_id: EventIdentifier
    revision: RevisionNumber
    operation: Literal["upsert", "withdraw"]
    supplier: Supplier | None = None
    visibility: Visibility | None = None
    excerpt: Excerpt | None = None

    @field_validator("revision", mode="before")
    @classmethod
    def _reject_boolean_revision(cls, value: object) -> object:
        # bool is an int subclass; never treat true/false as 1/0.
        if isinstance(value, bool):
            raise ValueError("revision must be a positive integer.")
        return value

    @model_validator(mode="after")
    def _validate_operation_fields(self) -> EventRequest:
        if self.operation == RevisionOperation.UPSERT.value:
            missing = [
                name
                for name, value in (
                    ("supplier", self.supplier),
                    ("visibility", self.visibility),
                    ("excerpt", self.excerpt),
                )
                if value is None
            ]
            if missing:
                raise ValueError(
                    "Upsert events require supplier, visibility, and excerpt."
                )
            return self

        non_null = [
            name
            for name, value in (
                ("supplier", self.supplier),
                ("visibility", self.visibility),
                ("excerpt", self.excerpt),
            )
            if value is not None
        ]
        if non_null:
            raise ValueError(
                "Withdraw events must not include supplier, visibility, or excerpt."
            )
        return self

    def to_service_input(self) -> EventIngestionInput:
        return EventIngestionInput(
            event_id=self.event_id,
            document_id=self.document_id,
            revision=self.revision,
            operation=self.operation,
            supplier=self.supplier,
            visibility=self.visibility,
            excerpt=self.excerpt,
        )


class EventIngestionResponse(BaseModel):
    """Consistent four-field response for every handled event.

    A retried event returns ``status = "retry"`` and does not expose or change
    the original event's stored terminal outcome.
    """

    model_config = ConfigDict(extra="forbid")

    event_id: str
    document_id: str
    revision: int
    status: Literal["applied", "stale", "retry", "duplicate_revision"]

    @classmethod
    def from_result(cls, result: EventIngestionResult) -> EventIngestionResponse:
        return cls(
            event_id=result.event_id,
            document_id=result.document_id,
            revision=result.revision,
            status=result.status,
        )
