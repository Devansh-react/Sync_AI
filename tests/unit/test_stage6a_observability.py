"""Unit tests for Stage 6A request context and sanitized error logging."""

from __future__ import annotations

import logging

import pytest
from fastapi import Request
from sqlalchemy.exc import OperationalError

from app.core.observability import (
    log_database_failure,
    request_id_for,
    request_log_context,
)

CONNECTION_STRING = (
    "postgresql+psycopg://stage6a_user:super-secret-password@db.internal:5432/prod"
)
API_KEY = "synq_12345678-1234-1234-1234-123456789abc." + "S" * 43
INTERNAL_HOSTNAME = "postgres-primary.internal.example"


def _request(
    *,
    path: str = "/answers",
    method: str = "POST",
    request_id: str | None = "req-6a-123",
) -> Request:
    scope: dict[str, object] = {
        "type": "http",
        "method": method,
        "path": path,
        "query_string": b"api_key=query-secret-never-log",
        "scheme": "http",
        "server": ("testserver", 80),
        "headers": [
            (b"authorization", f"Bearer {API_KEY}".encode("latin-1")),
            (b"x-platform-admin-key", b"admin-secret-never-log"),
        ],
    }
    if request_id is not None:
        scope["state"] = {"request_id": request_id}
    return Request(scope)  # type: ignore[arg-type]


def test_request_context_excludes_headers_query_and_exception_text() -> None:
    exc = RuntimeError(
        f"connect failed: {CONNECTION_STRING} host={INTERNAL_HOSTNAME} "
        f"api_key={API_KEY}"
    )
    request = _request(path="/answers forged=entry")

    context = request_log_context(
        request,
        category="database\nerror",
        exc=exc,
    )

    assert context == {
        "error_category": "database_error",
        "error_type": "RuntimeError",
        "http_method": "POST",
        "http_path": "/answers_forged=entry",
        "request_id": "req-6a-123",
    }
    rendered = repr(context)
    for forbidden in (
        CONNECTION_STRING,
        "super-secret-password",
        INTERNAL_HOSTNAME,
        API_KEY,
        "query-secret-never-log",
        "admin-secret-never-log",
        "Authorization",
        "Bearer",
        "connect failed",
    ):
        assert forbidden not in rendered


def test_database_failure_log_record_is_sanitized_and_structured(
    caplog: pytest.LogCaptureFixture,
) -> None:
    orig = RuntimeError(
        f"connection to {INTERNAL_HOSTNAME} refused; dsn={CONNECTION_STRING}"
    )
    exc = OperationalError(
        "SELECT 1",
        {},
        orig,
    )
    logger = logging.getLogger("tests.stage6a.observability")
    request = _request(request_id="req-6a-456")

    with caplog.at_level(logging.ERROR, logger=logger.name):
        log_database_failure(
            logger,
            request,
            exc,
            category="database_unavailable",
        )

    records = [record for record in caplog.records if record.name == logger.name]
    assert len(records) == 1
    record = records[0]
    assert record.exc_info is None
    assert record.getMessage() == (
        "database_failure category=database_unavailable "
        "exception=OperationalError method=POST path=/answers "
        "request_id=req-6a-456"
    )
    assert record.error_category == "database_unavailable"
    assert record.error_type == "OperationalError"
    assert record.http_method == "POST"
    assert record.http_path == "/answers"
    assert record.request_id == "req-6a-456"
    assert "\n" not in record.getMessage()
    for forbidden in (
        CONNECTION_STRING,
        "super-secret-password",
        INTERNAL_HOSTNAME,
        API_KEY,
        "SELECT 1",
        "dsn=",
        "Authorization",
        "Bearer",
    ):
        assert forbidden not in caplog.text


def test_missing_request_id_falls_back_to_placeholder() -> None:
    request = _request(request_id=None)

    assert request_id_for(request) == "-"
    context = request_log_context(
        request,
        category="database_error",
        exc=ValueError("ignored"),
    )
    assert context["request_id"] == "-"
