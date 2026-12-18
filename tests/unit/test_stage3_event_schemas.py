"""Unit tests for Stage 3 event request schemas and normalization."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest
from pydantic import ValidationError

from app.schemas.events import EventIngestionResponse, EventRequest
from app.services.event_ingestion_service import (
    EventIngestionInput,
    EventIngestionResult,
    InvalidEventInputError,
    normalize_event_input,
    normalized_payload,
)
from tests.fixtures.stage3 import upsert_payload, withdraw_payload

BASE_UPSERT: dict[str, Any] = upsert_payload()


def make_request(**overrides: Any) -> EventRequest:
    values = dict(BASE_UPSERT)
    values.update(overrides)
    return EventRequest(**values)


def test_upsert_request_normalizes_strings_and_maps_to_service_input() -> None:
    request = make_request(
        event_id="  evt-1  ",
        document_id="  doc-1  ",
        supplier="  Kite Bearings  ",
        excerpt="  Payment terms: net 45 days.  ",
    )

    assert request.event_id == "evt-1"
    assert request.document_id == "doc-1"
    assert request.supplier == "Kite Bearings"
    assert request.excerpt == "Payment terms: net 45 days."
    assert request.to_service_input() == EventIngestionInput(
        event_id="evt-1",
        document_id="doc-1",
        revision=1,
        operation="upsert",
        supplier="Kite Bearings",
        visibility="finance",
        excerpt="Payment terms: net 45 days.",
    )


@pytest.mark.parametrize(
    "payload",
    [
        withdraw_payload(),
        withdraw_payload(supplier=None, visibility=None, excerpt=None),
    ],
)
def test_withdraw_request_accepts_omitted_and_explicit_null_fields(
    payload: dict[str, Any],
) -> None:
    request = EventRequest(**payload)
    assert request.operation == "withdraw"
    assert request.supplier is None
    assert request.visibility is None
    assert request.excerpt is None
    assert request.to_service_input().supplier is None


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("supplier", "Kite Bearings"),
        ("supplier", ""),
        ("visibility", "finance"),
        ("excerpt", "Payment terms."),
    ],
)
def test_withdraw_request_rejects_non_null_upsert_fields(
    field: str,
    value: str,
) -> None:
    payload = withdraw_payload(**{field: value})
    with pytest.raises(ValidationError):
        EventRequest(**payload)


@pytest.mark.parametrize("field", ["supplier", "visibility", "excerpt"])
def test_upsert_request_requires_all_business_fields(field: str) -> None:
    values = dict(BASE_UPSERT)
    values.pop(field)
    with pytest.raises(ValidationError):
        EventRequest(**values)


@pytest.mark.parametrize(
    "revision",
    [0, -1, -100, True, False, 1.0, "1", None, 2_147_483_648],
)
def test_revision_rejects_invalid_values(revision: object) -> None:
    with pytest.raises(ValidationError):
        make_request(revision=revision)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("event_id", ""),
        ("event_id", "   "),
        ("event_id", 123),
        ("event_id", True),
        ("event_id", None),
        ("event_id", "x" * 256),
        ("document_id", ""),
        ("document_id", "   "),
        ("document_id", 123),
        ("document_id", True),
        ("document_id", None),
        ("document_id", "x" * 256),
    ],
)
def test_identifiers_reject_invalid_values(field: str, value: object) -> None:
    with pytest.raises(ValidationError):
        make_request(**{field: value})


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("supplier", ""),
        ("supplier", "   "),
        ("supplier", 123),
        ("supplier", True),
        ("supplier", "x" * 256),
        ("excerpt", ""),
        ("excerpt", "   "),
        ("excerpt", 123),
        ("excerpt", True),
    ],
)
def test_upsert_text_fields_reject_invalid_values(
    field: str,
    value: object,
) -> None:
    with pytest.raises(ValidationError):
        make_request(**{field: value})


@pytest.mark.parametrize("visibility", ["public", "", 1, True])
def test_visibility_rejects_unknown_values(visibility: object) -> None:
    with pytest.raises(ValidationError):
        make_request(visibility=visibility)


@pytest.mark.parametrize(
    "extra",
    [
        {"company_id": "11111111-1111-1111-1111-111111111111"},
        {"unexpected": "field"},
        {"is_platform_admin": True},
    ],
)
def test_unknown_request_fields_are_rejected(extra: dict[str, Any]) -> None:
    values = dict(BASE_UPSERT)
    values.update(extra)
    with pytest.raises(ValidationError):
        EventRequest(**values)


def test_unknown_operation_is_rejected() -> None:
    with pytest.raises(ValidationError):
        make_request(operation="delete")


def test_missing_required_fields_are_rejected() -> None:
    for field in ("event_id", "document_id", "revision", "operation"):
        values = dict(BASE_UPSERT)
        values.pop(field)
        with pytest.raises(ValidationError):
            EventRequest(**values)


def test_normalize_event_input_strips_and_normalizes_withdraw_fields() -> None:
    normalized = normalize_event_input(
        EventIngestionInput(
            event_id="  evt-1 ",
            document_id=" doc-1 ",
            revision=2,
            operation="withdraw",
            supplier=None,
            visibility=None,
            excerpt=None,
        )
    )
    assert normalized == EventIngestionInput(
        event_id="evt-1",
        document_id="doc-1",
        revision=2,
        operation="withdraw",
        supplier=None,
        visibility=None,
        excerpt=None,
    )


def test_normalized_payload_is_key_order_independent() -> None:
    first = normalized_payload(
        EventIngestionInput(
            event_id="evt-1",
            document_id="doc-1",
            revision=2,
            operation="upsert",
            supplier="Kite Bearings",
            visibility="finance",
            excerpt="Net 45.",
        )
    )
    second = dict(reversed(list(first.items())))
    assert first == second


def test_normalized_payload_distinguishes_meaningful_changes() -> None:
    base = EventIngestionInput(
        event_id="evt-1",
        document_id="doc-1",
        revision=2,
        operation="upsert",
        supplier="Kite Bearings",
        visibility="finance",
        excerpt="Net 45.",
    )
    assert normalized_payload(base) == normalized_payload(base)
    assert normalized_payload(base) != normalized_payload(
        replace(base, excerpt="Net 60.")
    )
    assert normalized_payload(base) != normalized_payload(
        replace(base, revision=3)
    )
    assert normalized_payload(base) != normalized_payload(
        EventIngestionInput(
            event_id="evt-1",
            document_id="doc-1",
            revision=2,
            operation="withdraw",
        )
    )


def test_normalized_withdraw_payload_has_explicit_null_keys() -> None:
    payload = normalized_payload(
        EventIngestionInput(
            event_id="evt-1",
            document_id="doc-1",
            revision=2,
            operation="withdraw",
        )
    )
    assert payload == {
        "event_id": "evt-1",
        "document_id": "doc-1",
        "revision": 2,
        "operation": "withdraw",
        "supplier": None,
        "visibility": None,
        "excerpt": None,
    }


@pytest.mark.parametrize(
    "event",
    [
        EventIngestionInput("", "doc-1", 1, "upsert", "S", "finance", "E"),
        EventIngestionInput("evt", "   ", 1, "upsert", "S", "finance", "E"),
        EventIngestionInput("evt", "doc", 0, "upsert", "S", "finance", "E"),
        EventIngestionInput("evt", "doc", True, "upsert", "S", "finance", "E"),
        EventIngestionInput("evt", "doc", 1.0, "upsert", "S", "finance", "E"),
        EventIngestionInput("evt", "doc", 1, "delete", "S", "finance", "E"),
        EventIngestionInput("evt", "doc", 1, "upsert", "", "finance", "E"),
        EventIngestionInput("evt", "doc", 1, "upsert", "S", "public", "E"),
        EventIngestionInput("evt", "doc", 1, "upsert", "S", "finance", ""),
        EventIngestionInput("evt", "doc", 1, "withdraw", "S", None, None),
        EventIngestionInput("evt", "doc", 1, "withdraw", None, "finance", None),
        EventIngestionInput("evt", "doc", 1, "withdraw", None, None, "E"),
        EventIngestionInput("x" * 256, "doc", 1, "upsert", "S", "finance", "E"),
        EventIngestionInput("evt", "x" * 256, 1, "upsert", "S", "finance", "E"),
        EventIngestionInput("evt", "doc", 1, "upsert", "x" * 256, "finance", "E"),
        EventIngestionInput("evt", "doc", 2_147_483_648, "upsert", "S", "finance", "E"),
    ],
)
def test_normalize_event_input_rejects_invalid_direct_input(
    event: EventIngestionInput,
) -> None:
    with pytest.raises(InvalidEventInputError):
        normalize_event_input(event)


def test_response_model_has_the_four_field_contract() -> None:
    response = EventIngestionResponse.from_result(
        EventIngestionResult(
            event_id="evt-1",
            document_id="doc-1",
            revision=1,
            status="applied",
        )
    )
    assert response.model_dump() == {
        "event_id": "evt-1",
        "document_id": "doc-1",
        "revision": 1,
        "status": "applied",
    }

    retry = EventIngestionResponse.from_result(
        EventIngestionResult(
            event_id="evt-1",
            document_id="doc-1",
            revision=1,
            status="retry",
        )
    )
    assert retry.model_dump() == {
        "event_id": "evt-1",
        "document_id": "doc-1",
        "revision": 1,
        "status": "retry",
    }


def test_openapi_exposes_events_endpoint_and_strict_request_schema() -> None:
    from app.main import create_app

    schema = create_app().openapi()
    assert "/events" in schema["paths"]
    post = schema["paths"]["/events"]["post"]
    assert "200" in post["responses"]
    assert "409" in post["responses"]
    assert "422" in post["responses"]

    ref = post["requestBody"]["content"]["application/json"]["schema"]["$ref"]
    name = ref.rsplit("/", 1)[-1]
    request_schema = schema["components"]["schemas"][name]
    assert request_schema["additionalProperties"] is False
    assert set(request_schema["properties"]["operation"]["enum"]) == {
        "upsert",
        "withdraw",
    }
