"""Stage 6A health, database-outage, and safe-logging integration tests."""

from __future__ import annotations

import logging
import socket
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.api.routes import answers as answers_route
from app.api.routes import events as events_route
from app.core.config import Settings
from tests.fixtures.stage2 import (
    HMAC_SECRET,
    PLATFORM_ADMIN_KEY,
    admin_headers,
    bearer_headers,
    build_admin_test_app,
    identity_credential_map,
    make_stage2_settings,
    provision_test_company,
)

OUTAGE_HMAC_SECRET = "stage6a-outage-hmac-secret-0123456789abcdef"
OUTAGE_ADMIN_KEY = "stage6a-outage-platform-admin-key-0123456789abcdef"
OUTAGE_DB_PASSWORD = "stage6a-outage-db-password-never-log-me"
OUTAGE_DB_USER = "stage6a_outage_user"
_OUTAGE_SETTINGS: dict[str, object] = {
    "app_env": "test",
    "database_url": None,
    "postgres_host": "127.0.0.1",
    "postgres_port": 5432,
    "postgres_db": "stage6a_outage_db",
    "postgres_user": OUTAGE_DB_USER,
    "postgres_password": OUTAGE_DB_PASSWORD,
    "credential_hmac_secret": OUTAGE_HMAC_SECRET,
    "platform_admin_api_key": OUTAGE_ADMIN_KEY,
    "credential_default_ttl_days": 30,
    "credential_allow_non_expiring": False,
    "credential_last_used_update_interval_seconds": 0,
    "credential_rotation_grace_minutes": 15,
}


@dataclass(frozen=True, slots=True)
class OutageContext:
    settings: Settings
    session_factory: sessionmaker[Session]
    database_url: str
    engine: Engine


def _closed_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.fixture
def outage_context() -> Iterator[OutageContext]:
    """A real SQLAlchemy/psycopg engine pointed at a closed PostgreSQL port."""

    port = _closed_loopback_port()
    database_url = (
        f"postgresql+psycopg://{OUTAGE_DB_USER}:{OUTAGE_DB_PASSWORD}"
        f"@127.0.0.1:{port}/stage6a_outage_db"
    )
    engine = create_engine(
        database_url,
        pool_pre_ping=True,
        hide_parameters=True,
        connect_args={"connect_timeout": 1},
    )
    session_factory = sessionmaker(
        bind=engine,
        autoflush=False,
        expire_on_commit=False,
        class_=Session,
    )
    settings = Settings(_env_file=None, **_OUTAGE_SETTINGS)  # type: ignore[arg-type]
    try:
        yield OutageContext(
            settings=settings,
            session_factory=session_factory,
            database_url=database_url,
            engine=engine,
        )
    finally:
        engine.dispose()


def _valid_company_key(identity_type: str, role: str | None = None) -> str:
    del identity_type, role
    return f"synq_{uuid4()}.{'A' * 43}"


def test_health_endpoints_available_with_real_postgres(
    session_factory: sessionmaker[Session],
) -> None:
    settings = make_stage2_settings(
        credential_last_used_update_interval_seconds=0
    )
    app = build_admin_test_app(session_factory, settings)

    with TestClient(app) as client:
        live = client.get("/health/live")
        ready = client.get("/health/ready")
        openapi = client.get("/openapi.json")

    assert live.status_code == 200
    assert live.json() == {"status": "alive"}
    assert live.headers.get("x-request-id")
    assert ready.status_code == 200
    assert ready.json() == {"status": "ready", "database": "available"}
    assert ready.headers.get("x-request-id")
    assert HMAC_SECRET not in ready.text
    assert PLATFORM_ADMIN_KEY not in ready.text
    assert openapi.status_code == 200
    assert {"/health/live", "/health/ready"} <= set(openapi.json()["paths"])


def test_liveness_and_readiness_when_postgres_unavailable(
    outage_context: OutageContext,
    caplog: pytest.LogCaptureFixture,
) -> None:
    app = build_admin_test_app(
        outage_context.session_factory,
        outage_context.settings,
    )
    caplog.clear()

    with TestClient(app, raise_server_exceptions=False) as client:
        live = client.get("/health/live")
        with caplog.at_level(logging.ERROR):
            ready = client.get("/health/ready")

    assert live.status_code == 200
    assert live.json() == {"status": "alive"}
    assert ready.status_code == 503
    assert ready.json() == {
        "status": "not_ready",
        "database": "unavailable",
    }
    ready_request_id = ready.headers.get("x-request-id")
    assert ready_request_id

    combined = ready.text + caplog.text
    for forbidden in (
        OUTAGE_DB_PASSWORD,
        OUTAGE_DB_USER,
        "postgresql+psycopg://",
        outage_context.database_url,
        "SELECT 1",
        "127.0.0.1",
        "Traceback",
        "connection failed",
        "connection timeout",
    ):
        assert forbidden not in combined

    readiness_records = [
        record
        for record in caplog.records
        if record.name == "app.api.routes.health"
    ]
    assert len(readiness_records) == 1
    record = readiness_records[0]
    assert record.exc_info is None
    assert "database_failure category=readiness_database_unavailable" in record.getMessage()
    assert "method=GET path=/health/ready" in record.getMessage()
    assert f"request_id={ready_request_id}" in record.getMessage()
    assert record.error_category == "readiness_database_unavailable"
    assert record.http_path == "/health/ready"
    assert record.request_id == ready_request_id


def test_protected_routes_return_503_when_postgres_unavailable(
    outage_context: OutageContext,
    caplog: pytest.LogCaptureFixture,
) -> None:
    app = build_admin_test_app(
        outage_context.session_factory,
        outage_context.settings,
    )
    valid_company_key = _valid_company_key("reader", "operations")
    caplog.clear()

    with TestClient(app, raise_server_exceptions=False) as client:
        with caplog.at_level(logging.ERROR):
            answers = client.post(
                "/answers",
                headers=bearer_headers(valid_company_key),
                json={
                    "supplier": "Outage Supplier",
                    "question": "What are the payment terms?",
                },
            )
            events = client.post(
                "/events",
                headers=bearer_headers(valid_company_key),
                json={
                    "event_id": "evt-outage",
                    "document_id": "doc-outage",
                    "revision": 1,
                    "operation": "upsert",
                    "supplier": "Outage Supplier",
                    "visibility": "operations",
                    "excerpt": "Payment terms: net 30 days.",
                },
            )
            admin = client.post(
                "/admin/companies",
                headers={"X-Platform-Admin-Key": OUTAGE_ADMIN_KEY},
                json={"name": "Outage Co", "slug": "outage-co"},
            )
            # Authentication failures that require no database lookup remain 401.
            missing_auth = client.post(
                "/answers",
                json={
                    "supplier": "Outage Supplier",
                    "question": "What are the payment terms?",
                },
            )
            wrong_admin = client.post(
                "/admin/companies",
                headers={"X-Platform-Admin-Key": "wrong-admin-key"},
                json={"name": "Outage Co", "slug": "outage-co"},
            )

    for response in (answers, events, admin):
        assert response.status_code == 503
        assert response.json() == {"detail": "Service temporarily unavailable."}
        assert response.headers.get("x-request-id")
        for forbidden in (
            valid_company_key,
            OUTAGE_ADMIN_KEY,
            OUTAGE_HMAC_SECRET,
            OUTAGE_DB_PASSWORD,
            OUTAGE_DB_USER,
            outage_context.database_url,
            "postgresql+psycopg://",
            "127.0.0.1",
            "Traceback",
            "connection failed",
            "Outage Supplier",
        ):
            assert forbidden not in response.text

    assert missing_auth.status_code == 401
    assert missing_auth.json() == {"detail": "Authentication failed."}
    assert wrong_admin.status_code == 401
    assert wrong_admin.json() == {
        "detail": "Platform administrator authentication failed."
    }

    log_text = caplog.text
    for forbidden in (
        valid_company_key,
        OUTAGE_ADMIN_KEY,
        OUTAGE_HMAC_SECRET,
        OUTAGE_DB_PASSWORD,
        OUTAGE_DB_USER,
        outage_context.database_url,
        "postgresql+psycopg://",
        "127.0.0.1",
        "Authorization",
        "Bearer",
        "Outage Supplier",
        "SELECT",
        "Traceback",
    ):
        assert forbidden not in log_text

    database_records = [
        record
        for record in caplog.records
        if record.getMessage().startswith("database_failure")
    ]
    assert len(database_records) == 3
    for record, expected_path, expected_method in (
        (database_records[0], "/answers", "POST"),
        (database_records[1], "/events", "POST"),
        (database_records[2], "/admin/companies", "POST"),
    ):
        assert record.exc_info is None
        assert record.error_category == "database_unavailable"
        assert record.http_path == expected_path
        assert record.http_method == expected_method
        assert record.request_id
        assert "category=database_unavailable" in record.getMessage()
        assert f"path={expected_path}" in record.getMessage()
        assert f"request_id={record.request_id}" in record.getMessage()


def test_successful_requests_and_authentication_failures_still_work(
    committed_engine: Engine,
    session_factory: sessionmaker[Session],
) -> None:
    del committed_engine
    settings = make_stage2_settings(
        credential_last_used_update_interval_seconds=0
    )
    company = provision_test_company(session_factory, settings)
    credentials = identity_credential_map(company)
    feed_key = credentials[("feed", None)][1].api_key
    reader_key = credentials[("reader", "finance")][1].api_key
    app = build_admin_test_app(session_factory, settings)

    with TestClient(app) as client:
        invalid = client.post(
            "/answers",
            headers=bearer_headers(_valid_company_key("reader", "finance")),
            json={
                "supplier": "Kite Bearings",
                "question": "What are the payment terms?",
            },
        )
        feed_ingest = client.post(
            "/events",
            headers=bearer_headers(feed_key),
            json={
                "event_id": "evt-stage6a-flow",
                "document_id": "doc-stage6a-flow",
                "revision": 1,
                "operation": "upsert",
                "supplier": "Kite Bearings",
                "visibility": "finance",
                "excerpt": "Payment terms: net 30 days.",
            },
        )
        answer = client.post(
            "/answers",
            headers=bearer_headers(reader_key),
            json={
                "supplier": "Kite Bearings",
                "question": "What are the payment terms?",
            },
        )
        ready = client.get("/health/ready")
        live = client.get("/health/live")

    assert invalid.status_code == 401
    assert invalid.json() == {"detail": "Authentication failed."}
    assert feed_ingest.status_code == 200
    assert feed_ingest.json()["status"] == "applied"
    assert answer.status_code == 200
    assert answer.json()["status"] == "answered"
    assert answer.json()["net_days"] == 30
    assert ready.status_code == 200
    assert ready.json() == {"status": "ready", "database": "available"}
    assert live.status_code == 200
    assert live.json() == {"status": "alive"}


def test_route_level_database_outage_is_503_and_unexpected_errors_remain_500(
    committed_engine: Engine,
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    del committed_engine
    settings = make_stage2_settings(
        credential_last_used_update_interval_seconds=0
    )
    company = provision_test_company(session_factory, settings)
    credentials = identity_credential_map(company)
    feed_key = credentials[("feed", None)][1].api_key
    reader_key = credentials[("reader", "operations")][1].api_key
    app = build_admin_test_app(session_factory, settings)

    class _OutageOrig(Exception):
        sqlstate = "08006"

    internal_marker = "postgres.internal.example"
    secret_message = (
        f"connection to {internal_marker} failed for password=route-secret-password"
    )

    def fail_with_outage(*args: object, **kwargs: object) -> object:
        raise OperationalError(
            "SELECT secret_column FROM internal_table",
            {},
            _OutageOrig(secret_message),
        )

    monkeypatch.setattr(
        answers_route, "answer_supplier_question", fail_with_outage
    )
    monkeypatch.setattr(events_route, "ingest_event", fail_with_outage)
    caplog.clear()

    with TestClient(app, raise_server_exceptions=False) as client:
        with caplog.at_level(logging.ERROR):
            answers = client.post(
                "/answers",
                headers=bearer_headers(reader_key),
                json={
                    "supplier": "Kite Bearings",
                    "question": "What are the payment terms?",
                },
            )
            events = client.post(
                "/events",
                headers=bearer_headers(feed_key),
                json={
                    "event_id": "evt-route-outage",
                    "document_id": "doc-route-outage",
                    "revision": 1,
                    "operation": "upsert",
                    "supplier": "Kite Bearings",
                    "visibility": "operations",
                    "excerpt": "Payment terms: net 30 days.",
                },
            )

        monkeypatch.setattr(
            answers_route,
            "answer_supplier_question",
            lambda *args, **kwargs: (_ for _ in ()).throw(
                RuntimeError("unexpected programming failure with route-secret")
            ),
        )
        with caplog.at_level(logging.ERROR):
            unexpected = client.post(
                "/answers",
                headers=bearer_headers(reader_key),
                json={
                    "supplier": "Kite Bearings",
                    "question": "What are the payment terms?",
                },
            )

        monkeypatch.setattr(
            answers_route,
            "answer_supplier_question",
            lambda *args, **kwargs: (_ for _ in ()).throw(
                SQLAlchemyError("SELECT broken FROM route-secret-table")
            ),
        )
        with caplog.at_level(logging.ERROR):
            database_programming_error = client.post(
                "/answers",
                headers=bearer_headers(reader_key),
                json={
                    "supplier": "Kite Bearings",
                    "question": "What are the payment terms?",
                },
            )

    for response in (answers, events):
        assert response.status_code == 503
        assert response.json() == {"detail": "Service temporarily unavailable."}
    assert "route-secret-password" not in answers.text + events.text

    assert unexpected.status_code == 500
    assert unexpected.json() == {"detail": "Answer processing failed."}
    assert database_programming_error.status_code == 500
    assert database_programming_error.json() == {
        "detail": "Answer processing failed."
    }
    assert "route-secret" not in unexpected.text
    assert "route-secret" not in database_programming_error.text

    for forbidden in (
        internal_marker,
        "route-secret-password",
        "route-secret-table",
        "route-secret",
        "SELECT secret_column",
        "SELECT broken",
        "internal_table",
        "postgresql+psycopg://",
        reader_key,
        feed_key,
        settings.require_platform_admin_api_key(),
        "Authorization",
        "Bearer",
        "Traceback",
    ):
        assert forbidden not in caplog.text

    outage_records = [
        record
        for record in caplog.records
        if record.error_category == "database_unavailable"
    ]
    assert len(outage_records) == 2
    assert {record.http_path for record in outage_records} == {
        "/answers",
        "/events",
    }
    for record in outage_records:
        assert record.exc_info is None
        assert "database_failure category=database_unavailable" in record.getMessage()
        assert record.request_id

    programming_records = [
        record
        for record in caplog.records
        if record.name == "app.api.routes.answers"
        and record.getMessage()
        in {
            "Answer processing failure (RuntimeError).",
            "Answer database failure (SQLAlchemyError).",
        }
    ]
    assert len(programming_records) == 2
    for record in programming_records:
        assert record.exc_info is None
        assert record.http_path == "/answers"
        assert record.http_method == "POST"
        assert record.request_id
        assert record.error_category in {
            "answer_processing_error",
            "database_error",
        }


def test_global_database_handler_separates_unexpected_sql_errors(
    committed_engine: Engine,
    session_factory: sessionmaker[Session],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Non-availability SQL errors in dependencies return 500, not 503."""

    del committed_engine
    settings = make_stage2_settings(
        credential_last_used_update_interval_seconds=0
    )
    company = provision_test_company(session_factory, settings)
    credentials = identity_credential_map(company)
    feed_key = credentials[("feed", None)][1].api_key

    class _BrokenExecuteSession(Session):
        def execute(self, *args: Any, **kwargs: Any) -> Any:
            raise SQLAlchemyError("SELECT secret FROM hidden_table")

    broken_factory = sessionmaker(
        bind=session_factory.kw["bind"],
        autoflush=False,
        expire_on_commit=False,
        class_=_BrokenExecuteSession,
    )
    app = build_admin_test_app(broken_factory, settings)
    caplog.clear()

    with TestClient(app, raise_server_exceptions=False) as client:
        with caplog.at_level(logging.ERROR):
            response = client.post(
                "/events",
                headers=bearer_headers(feed_key),
                json={
                    "event_id": "evt-unhandled",
                    "document_id": "doc-unhandled",
                    "revision": 1,
                    "operation": "upsert",
                    "supplier": "Kite Bearings",
                    "visibility": "operations",
                    "excerpt": "Payment terms: net 30 days.",
                },
            )

    assert response.status_code == 500
    assert response.json() == {"detail": "Internal server error."}
    assert "secret" not in response.text.lower()
    assert "hidden_table" not in response.text
    assert feed_key not in response.text
    assert feed_key not in caplog.text
    records = [
        record
        for record in caplog.records
        if record.name == "app.main"
    ]
    assert len(records) == 1
    record = records[0]
    assert record.exc_info is None
    assert record.getMessage() == "Unhandled database failure (SQLAlchemyError)."
    assert record.error_category == "database_error"
    assert record.http_method == "POST"
    assert record.http_path == "/events"
    assert record.request_id
    assert "SELECT secret" not in caplog.text
    assert "hidden_table" not in caplog.text
    assert "Authorization" not in caplog.text
    assert "Bearer" not in caplog.text