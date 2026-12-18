"""Unit tests for Stage 4 strict answer schemas, service guards, and OpenAPI."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.schemas.answers import (
    AnswerRequest,
    AnswerResponse,
    CitationResponse,
)
from app.services.answer_service import (
    ANSWER_ANSWERED,
    ANSWER_CONFLICTING,
    ANSWER_INSUFFICIENT,
    SUPPORTED_QUESTION,
    AnswerResult,
    Citation,
    InvalidAnswerInputError,
    answer_supplier_question,
    is_supported_question,
    normalize_question,
    normalize_supplier,
)
from tests.fixtures.stage4 import answer_payload


def make_request(**overrides: Any) -> AnswerRequest:
    values = answer_payload()
    values.update(overrides)
    return AnswerRequest(**values)


def test_answer_request_trims_strings_and_accepts_trimmed_payload() -> None:
    request = make_request(
        supplier="  Kite Bearings  ",
        question="  What are the payment terms?  ",
    )

    assert request.supplier == "Kite Bearings"
    assert request.question == SUPPORTED_QUESTION


@pytest.mark.parametrize(
    "question",
    [
        "what are the payment terms?",
        "WHAT ARE THE PAYMENT TERMS?",
        "  WhAt ArE tHe PaYmEnT tErMs?  ",
    ],
)
def test_answer_request_accepts_supported_question_case_insensitively(
    question: str,
) -> None:
    assert make_request(question=question).question.strip().casefold() == (
        SUPPORTED_QUESTION.casefold()
    )


@pytest.mark.parametrize(
    "question",
    [
        "",
        "   ",
        "What are the payment terms",
        "What are the payment terms??",
        "What is the payment terms?",
        "What are the payment terms? please",
        "Payment terms?",
    ],
)
def test_answer_request_rejects_empty_or_unsupported_questions(
    question: str,
) -> None:
    with pytest.raises(ValidationError):
        make_request(question=question)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("supplier", ""),
        ("supplier", "   "),
        ("supplier", 123),
        ("supplier", True),
        ("supplier", None),
        ("supplier", ["Kite Bearings"]),
        ("question", ""),
        ("question", "   "),
        ("question", 123),
        ("question", True),
        ("question", None),
        ("question", ["What are the payment terms?"]),
    ],
)
def test_answer_request_rejects_missing_or_non_string_fields(
    field: str,
    value: object,
) -> None:
    with pytest.raises(ValidationError):
        make_request(**{field: value})


@pytest.mark.parametrize("field", ["supplier", "question"])
def test_answer_request_requires_both_fields(field: str) -> None:
    values = answer_payload()
    values.pop(field)
    with pytest.raises(ValidationError):
        AnswerRequest(**values)


@pytest.mark.parametrize(
    "extra",
    [
        {"company_id": str(uuid4())},
        {"role": "finance"},
        {"is_platform_admin": True},
        {"unexpected": "field"},
    ],
)
def test_answer_request_rejects_extra_fields(extra: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        make_request(**extra)


def test_answer_response_answered_has_exact_shape() -> None:
    response = AnswerResponse(
        status="answered",
        net_days=45,
        citations=[
            CitationResponse(
                document_id="doc-1",
                revision=2,
                supplier="Kite Bearings",
                evidence="Payment terms: net 45 days.",
            )
        ],
    )

    assert response.model_dump() == {
        "status": "answered",
        "net_days": 45,
        "citations": [
            {
                "document_id": "doc-1",
                "revision": 2,
                "supplier": "Kite Bearings",
                "evidence": "Payment terms: net 45 days.",
            }
        ],
    }


def test_insufficient_response_serializes_null_net_days_and_empty_citations() -> None:
    response = AnswerResponse(
        status=ANSWER_INSUFFICIENT,
        net_days=None,
        citations=[],
    )

    payload = response.model_dump()
    assert set(payload) == {"status", "net_days", "citations"}
    assert payload["net_days"] is None
    assert payload["citations"] == []
    assert '"net_days":null' in response.model_dump_json()


def test_conflicting_response_allows_null_net_days_with_citations() -> None:
    response = AnswerResponse(
        status=ANSWER_CONFLICTING,
        net_days=None,
        citations=[
            CitationResponse(
                document_id="doc-1",
                revision=1,
                supplier="Kite Bearings",
                evidence="Payment terms: net 30 days.",
            )
        ],
    )

    assert response.net_days is None
    assert len(response.citations) == 1


@pytest.mark.parametrize(
    "values",
    [
        {"status": ANSWER_ANSWERED, "net_days": None, "citations": []},
        {"status": ANSWER_ANSWERED, "net_days": 30, "citations": []},
        {"status": ANSWER_ANSWERED, "net_days": 0, "citations": [{}]},
        {"status": ANSWER_ANSWERED, "net_days": -1, "citations": [{}]},
        {"status": ANSWER_ANSWERED, "net_days": True, "citations": [{}]},
        {"status": ANSWER_ANSWERED, "net_days": "45", "citations": [{}]},
        {"status": ANSWER_INSUFFICIENT, "net_days": 45, "citations": []},
        {"status": ANSWER_INSUFFICIENT, "net_days": None, "citations": [{}]},
        {"status": ANSWER_CONFLICTING, "net_days": 45, "citations": [{}]},
        {"status": ANSWER_CONFLICTING, "net_days": None, "citations": []},
        {"status": "unknown", "net_days": None, "citations": []},
    ],
)
def test_answer_response_enforces_status_invariants(
    values: dict[str, Any],
) -> None:
    citation = {
        "document_id": "doc-1",
        "revision": 1,
        "supplier": "Kite Bearings",
        "evidence": "Payment terms: net 30 days.",
    }
    if values["citations"] == [{}]:
        values = {**values, "citations": [citation]}
    with pytest.raises(ValidationError):
        AnswerResponse(**values)


@pytest.mark.parametrize("extra", [{"company_id": str(uuid4())}, {"debug": True}])
def test_answer_response_rejects_extra_fields(extra: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        AnswerResponse(
            status=ANSWER_INSUFFICIENT,
            net_days=None,
            citations=[],
            **extra,
        )


@pytest.mark.parametrize("revision", [0, -1, True, False, "1", 1.0, None])
def test_citation_response_requires_positive_strict_revision(revision: object) -> None:
    with pytest.raises(ValidationError):
        CitationResponse(
            document_id="doc-1",
            revision=revision,
            supplier="Kite Bearings",
            evidence="Payment terms: net 30 days.",
        )


@pytest.mark.parametrize(
    "field",
    ["document_id", "revision", "supplier", "evidence"],
)
def test_citation_response_requires_all_fields(field: str) -> None:
    values = {
        "document_id": "doc-1",
        "revision": 1,
        "supplier": "Kite Bearings",
        "evidence": "Payment terms: net 30 days.",
    }
    values.pop(field)
    with pytest.raises(ValidationError):
        CitationResponse(**values)


def test_answer_response_from_result_preserves_order_and_fields() -> None:
    result = AnswerResult(
        status=ANSWER_CONFLICTING,
        net_days=None,
        citations=(
            Citation(
                document_id="doc-a",
                revision=2,
                supplier="Kite Bearings",
                evidence="Payment terms: net 30 days.",
            ),
            Citation(
                document_id="doc-b",
                revision=1,
                supplier="Kite Bearings",
                evidence="Payment terms: net 45 days.",
            ),
        ),
    )

    response = AnswerResponse.from_result(result)

    assert response.model_dump() == {
        "status": "conflicting_evidence",
        "net_days": None,
        "citations": [
            {
                "document_id": "doc-a",
                "revision": 2,
                "supplier": "Kite Bearings",
                "evidence": "Payment terms: net 30 days.",
            },
            {
                "document_id": "doc-b",
                "revision": 1,
                "supplier": "Kite Bearings",
                "evidence": "Payment terms: net 45 days.",
            },
        ],
    }


def test_normalize_supplier_trims_and_rejects_invalid_values() -> None:
    assert normalize_supplier("  Kite Bearings  ") == "Kite Bearings"
    for value in ("", "   ", None, 123, True, ["Kite Bearings"]):
        with pytest.raises(InvalidAnswerInputError):
            normalize_supplier(value)


def test_question_helpers_trim_match_case_insensitively_and_reject_invalid() -> None:
    assert is_supported_question("  what are the payment terms?  ")
    assert is_supported_question("what are the payment terms? \n")
    assert not is_supported_question("what are the payment terms")
    assert normalize_question("  WHAT ARE THE PAYMENT TERMS?  ") == (
        "WHAT ARE THE PAYMENT TERMS?"
    )
    for value in (
        "",
        "   ",
        None,
        123,
        "What are the payment terms",
        "What is the payment terms?",
    ):
        assert not is_supported_question(value)
        with pytest.raises(InvalidAnswerInputError):
            normalize_question(value)


class _NoQuerySession:
    def execute(self, *args: object, **kwargs: object) -> object:
        raise AssertionError("invalid input must not reach the database")


@pytest.mark.parametrize(
    "kwargs",
    [
        {"company_id": "not-a-uuid", "role": "finance", "supplier": "Kite Bearings", "question": SUPPORTED_QUESTION},
        {"company_id": None, "role": "finance", "supplier": "Kite Bearings", "question": SUPPORTED_QUESTION},
        {"company_id": uuid4(), "role": "finance", "supplier": "", "question": SUPPORTED_QUESTION},
        {"company_id": uuid4(), "role": "finance", "supplier": "   ", "question": SUPPORTED_QUESTION},
        {"company_id": uuid4(), "role": "finance", "supplier": 123, "question": SUPPORTED_QUESTION},
        {"company_id": uuid4(), "role": "finance", "supplier": "Kite Bearings", "question": ""},
        {"company_id": uuid4(), "role": "finance", "supplier": "Kite Bearings", "question": "Unsupported?"},
        {"company_id": uuid4(), "role": "finance", "supplier": "Kite Bearings", "question": 123},
        {"company_id": uuid4(), "role": None, "supplier": "Kite Bearings", "question": SUPPORTED_QUESTION},
        {"company_id": uuid4(), "role": "feed", "supplier": "Kite Bearings", "question": SUPPORTED_QUESTION},
        {"company_id": uuid4(), "role": "admin", "supplier": "Kite Bearings", "question": SUPPORTED_QUESTION},
    ],
)
def test_answer_service_validates_inputs_before_any_query(
    kwargs: dict[str, object],
) -> None:
    with pytest.raises(InvalidAnswerInputError):
        answer_supplier_question(
            _NoQuerySession(),  # type: ignore[arg-type]
            kwargs["company_id"],  # type: ignore[arg-type]
            kwargs["role"],  # type: ignore[arg-type]
            kwargs["supplier"],  # type: ignore[arg-type]
            kwargs["question"],  # type: ignore[arg-type]
        )


def test_openapi_exposes_answers_endpoint_with_strict_schemas() -> None:
    from app.main import create_app

    schema = create_app().openapi()
    assert schema["info"]["version"] == "0.4.0"
    assert "/answers" in schema["paths"]
    assert "/events" in schema["paths"]

    post = schema["paths"]["/answers"]["post"]
    assert "200" in post["responses"]
    assert "401" in post["responses"]
    assert "403" in post["responses"]
    assert "422" in post["responses"]
    assert "500" in post["responses"]

    request_ref = post["requestBody"]["content"]["application/json"]["schema"][
        "$ref"
    ]
    request_name = request_ref.rsplit("/", 1)[-1]
    request_schema = schema["components"]["schemas"][request_name]
    assert request_schema["additionalProperties"] is False
    assert set(request_schema["properties"]) == {"supplier", "question"}
    assert set(request_schema["required"]) == {"supplier", "question"}

    response_name = post["responses"]["200"]["content"]["application/json"][
        "schema"
    ]["$ref"].rsplit("/", 1)[-1]
    response_schema = schema["components"]["schemas"][response_name]
    assert response_schema["additionalProperties"] is False
    assert set(response_schema["properties"]) == {
        "status",
        "net_days",
        "citations",
    }
    assert set(response_schema["required"]) == {
        "status",
        "net_days",
        "citations",
    }
    net_days_schema = response_schema["properties"]["net_days"]
    assert any(
        option.get("type") == "null"
        for option in net_days_schema.get("anyOf", [net_days_schema])
    )

    citation_ref = response_schema["properties"]["citations"]["items"]["$ref"]
    citation_name = citation_ref.rsplit("/", 1)[-1]
    citation_schema = schema["components"]["schemas"][citation_name]
    assert citation_schema["additionalProperties"] is False
    assert set(citation_schema["properties"]) == {
        "document_id",
        "revision",
        "supplier",
        "evidence",
    }
    assert set(citation_schema["required"]) == {
        "document_id",
        "revision",
        "supplier",
        "evidence",
    }
