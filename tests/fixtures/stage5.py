"""Helpers for Stage 5 real-HTTP acceptance tests."""

from __future__ import annotations

import http.client
import json
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Iterator
from urllib.parse import urlsplit

from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from tests.fixtures.database import DisposableDatabase

ACCEPTANCE_HMAC_SECRET = "stage5-acceptance-hmac-secret-0123456789abcdef"
ACCEPTANCE_ADMIN_KEY = "stage5-acceptance-platform-admin-key-0123456789abcdef"
SUPPORTED_QUESTION = "What are the payment terms?"
DEFAULT_SUPPLIER = "Kite Bearings"
DEFAULT_EXCERPT = "Payment terms: net 30 days."

GENERIC_AUTH_FAILURE = {"detail": "Authentication failed."}
FORBIDDEN = {"detail": "Insufficient permissions."}
GENERIC_ANSWER_500 = {"detail": "Answer processing failed."}


@dataclass(frozen=True, slots=True)
class LiveServer:
    """A real Uvicorn process pointed at a disposable PostgreSQL database."""

    base_url: str
    database: DisposableDatabase = field(repr=False)
    engine: Engine
    session_factory: sessionmaker[Session]
    process: Any = field(repr=False)
    log_path: str
    admin_key: str = field(repr=False)
    hmac_secret: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class HttpResponse:
    status: int
    headers: dict[str, str]
    body: bytes

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")

    def json(self) -> Any:
        return json.loads(self.text)


def http_request(
    base_url: str,
    method: str,
    path: str,
    *,
    headers: dict[str, str] | None = None,
    json_body: Any | None = None,
    raw_body: bytes | None = None,
    timeout: float = 30.0,
) -> HttpResponse:
    """Issue one real HTTP request over a fresh connection."""

    parsed = urlsplit(base_url)
    if parsed.scheme != "http" or parsed.hostname is None or parsed.port is None:
        raise ValueError("Acceptance tests require an http://host:port base URL.")
    request_headers = dict(headers or {})
    body: bytes | None
    if json_body is not None and raw_body is not None:
        raise ValueError("Pass either json_body or raw_body, not both.")
    if json_body is not None:
        body = json.dumps(json_body).encode("utf-8")
        request_headers.setdefault("Content-Type", "application/json")
    else:
        body = raw_body
        if raw_body is not None:
            request_headers.setdefault("Content-Type", "application/json")

    connection = http.client.HTTPConnection(
        parsed.hostname, parsed.port, timeout=timeout
    )
    try:
        connection.request(method, path, body=body, headers=request_headers)
        response = connection.getresponse()
        response_body = response.read()
        response_headers = {
            name.lower(): value for name, value in response.getheaders()
        }
        return HttpResponse(
            status=response.status,
            headers=response_headers,
            body=response_body,
        )
    finally:
        connection.close()


def get_openapi(server: LiveServer) -> HttpResponse:
    return http_request(server.base_url, "GET", "/openapi.json")


def admin_headers(admin_key: str | None = None) -> dict[str, str]:
    key = ACCEPTANCE_ADMIN_KEY if admin_key is None else admin_key
    return {"X-Platform-Admin-Key": key}


def bearer_headers(api_key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {api_key}"}


def admin_provision(
    server: LiveServer,
    *,
    name: str,
    slug: str,
    admin_key: str | None = None,
    extra: dict[str, Any] | None = None,
) -> HttpResponse:
    payload: dict[str, Any] = {"name": name, "slug": slug}
    if extra:
        payload.update(extra)
    return http_request(
        server.base_url,
        "POST",
        "/admin/companies",
        headers=admin_headers(admin_key),
        json_body=payload,
    )


class ProvisionedCompany:
    """Parsed provisioning response without ever showing API keys in repr."""

    def __init__(self, body: dict[str, Any]) -> None:
        self.company_id = body["company_id"]
        self.name = body["company_name"]
        self.slug = body["company_slug"]
        self.identities = body["identities"]
        self._api_keys = {
            (item["identity_type"], item["role"]): item["api_key"]
            for item in self.identities
        }
        self._identities_by_key = {
            (item["identity_type"], item["role"]): item
            for item in self.identities
        }

    def __repr__(self) -> str:
        return f"ProvisionedCompany(slug={self.slug!r})"

    def api_key(self, identity_type: str, role: str | None = None) -> str:
        return self._api_keys[(identity_type, role)]

    def identity(self, identity_type: str, role: str | None = None) -> dict[str, Any]:
        return self._identities_by_key[(identity_type, role)]

    def all_api_keys(self) -> list[str]:
        return list(self._api_keys.values())


def provision_company(
    server: LiveServer,
    name: str,
    slug: str,
) -> ProvisionedCompany:
    response = admin_provision(server, name=name, slug=slug)
    assert response.status == 201, (
        f"provisioning failed with status {response.status}"
    )
    body = response.json()
    assert set(body) == {
        "company_id",
        "company_name",
        "company_slug",
        "identities",
    }
    assert body["company_name"] == name
    assert body["company_slug"] == slug
    assert len(body["identities"]) == 3
    assert sorted(
        (item["identity_type"], item["role"]) for item in body["identities"]
    ) == sorted([("feed", None), ("reader", "operations"), ("reader", "finance")])
    return ProvisionedCompany(body)


def upsert_payload(
    *,
    event_id: str,
    document_id: str,
    revision: int = 1,
    supplier: str = DEFAULT_SUPPLIER,
    visibility: str = "operations",
    excerpt: str = DEFAULT_EXCERPT,
) -> dict[str, Any]:
    return {
        "event_id": event_id,
        "document_id": document_id,
        "revision": revision,
        "operation": "upsert",
        "supplier": supplier,
        "visibility": visibility,
        "excerpt": excerpt,
    }


def withdraw_payload(
    *,
    event_id: str,
    document_id: str,
    revision: int = 2,
    **extra: Any,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "event_id": event_id,
        "document_id": document_id,
        "revision": revision,
        "operation": "withdraw",
    }
    payload.update(extra)
    return payload


def post_event(
    server: LiveServer,
    api_key: str,
    payload: dict[str, Any],
    *,
    timeout: float = 30.0,
) -> HttpResponse:
    return http_request(
        server.base_url,
        "POST",
        "/events",
        headers=bearer_headers(api_key),
        json_body=payload,
        timeout=timeout,
    )


def answer_payload(
    supplier: str = DEFAULT_SUPPLIER,
    question: str = SUPPORTED_QUESTION,
) -> dict[str, Any]:
    return {"supplier": supplier, "question": question}


def post_answer(
    server: LiveServer,
    api_key: str,
    payload: Any,
    *,
    path: str = "/answers",
    raw_body: bytes | None = None,
    timeout: float = 30.0,
) -> HttpResponse:
    return http_request(
        server.base_url,
        "POST",
        path,
        headers=bearer_headers(api_key),
        json_body=payload if raw_body is None else None,
        raw_body=raw_body,
        timeout=timeout,
    )


def ask_answer(
    server: LiveServer,
    api_key: str,
    *,
    supplier: str = DEFAULT_SUPPLIER,
    question: str = SUPPORTED_QUESTION,
    path: str = "/answers",
    timeout: float = 30.0,
) -> HttpResponse:
    return post_answer(
        server,
        api_key,
        answer_payload(supplier, question),
        path=path,
        timeout=timeout,
    )


def assert_answer_shape(body: dict[str, Any]) -> None:
    assert set(body) == {"status", "net_days", "citations"}
    assert isinstance(body["citations"], list)
    for citation in body["citations"]:
        assert set(citation) == {
            "document_id",
            "revision",
            "supplier",
            "evidence",
        }


def citation(
    document_id: str,
    revision: int,
    evidence: str,
    supplier: str = DEFAULT_SUPPLIER,
) -> dict[str, Any]:
    return {
        "document_id": document_id,
        "revision": revision,
        "supplier": supplier,
        "evidence": evidence,
    }


def fetch_document(
    engine: Engine,
    company_id: str,
    external_document_id: str,
) -> dict[str, Any] | None:
    with engine.connect() as connection:
        document = connection.execute(
            text(
                "SELECT id, company_id, external_document_id, latest_revision_id "
                "FROM documents WHERE company_id = :company_id "
                "AND external_document_id = :document_id"
            ),
            {
                "company_id": company_id,
                "document_id": external_document_id,
            },
        ).mappings().one_or_none()
        if document is None:
            return None
        revisions = connection.execute(
            text(
                "SELECT id, revision, operation, supplier, visibility, excerpt "
                "FROM document_revisions WHERE document_id = :internal_id "
                "ORDER BY revision"
            ),
            {"internal_id": document["id"]},
        ).mappings().all()
        return {
            "id": document["id"],
            "company_id": document["company_id"],
            "latest_revision_id": document["latest_revision_id"],
            "revisions": [dict(row) for row in revisions],
        }


def fetch_event(
    engine: Engine,
    company_id: str,
    event_id: str,
) -> dict[str, Any] | None:
    with engine.connect() as connection:
        row = connection.execute(
            text(
                "SELECT document_id, revision, status, payload "
                "FROM ingestion_events WHERE company_id = :company_id "
                "AND event_id = :event_id"
            ),
            {"company_id": company_id, "event_id": event_id},
        ).mappings().one_or_none()
        return None if row is None else dict(row)


def fetch_credential(
    engine: Engine,
    credential_id: str,
) -> dict[str, Any] | None:
    with engine.connect() as connection:
        row = connection.execute(
            text(
                "SELECT id, identity_id, key_id, credential_hash, revoked_at, "
                "expires_at, last_used_at FROM api_credentials WHERE id = :id"
            ),
            {"id": credential_id},
        ).mappings().one_or_none()
        return None if row is None else dict(row)


def table_counts(engine: Engine) -> dict[str, int]:
    counts: dict[str, int] = {}
    with engine.connect() as connection:
        for table in (
            "companies",
            "identities",
            "api_credentials",
            "documents",
            "document_revisions",
            "ingestion_events",
        ):
            counts[table] = int(
                connection.execute(text(f"SELECT count(*) FROM {table}")).scalar_one()
            )
    return counts


def assert_database_integrity(engine: Engine) -> None:
    """Assert read-only integrity invariants over the acceptance database."""

    checks: dict[str, str] = {
        "duplicate_company_documents": (
            "SELECT count(*) FROM (SELECT company_id, external_document_id "
            "FROM documents GROUP BY company_id, external_document_id "
            "HAVING count(*) > 1) duplicates"
        ),
        "duplicate_document_revisions": (
            "SELECT count(*) FROM (SELECT document_id, revision "
            "FROM document_revisions GROUP BY document_id, revision "
            "HAVING count(*) > 1) duplicates"
        ),
        "duplicate_company_events": (
            "SELECT count(*) FROM (SELECT company_id, event_id "
            "FROM ingestion_events GROUP BY company_id, event_id "
            "HAVING count(*) > 1) duplicates"
        ),
        "processing_events": (
            "SELECT count(*) FROM ingestion_events WHERE status = 'processing'"
        ),
        "unfinalized_events": (
            "SELECT count(*) FROM ingestion_events WHERE "
            "status NOT IN ('applied', 'stale', 'duplicate_revision') "
            "OR document_id IS NULL"
        ),
        "event_document_cross_company_or_missing": (
            "SELECT count(*) FROM ingestion_events e "
            "LEFT JOIN documents d ON d.id = e.document_id "
            "WHERE d.id IS NULL OR d.company_id <> e.company_id"
        ),
        "document_revision_pointer_mismatch": (
            "SELECT count(*) FROM documents d "
            "LEFT JOIN document_revisions r ON r.id = d.latest_revision_id "
            "WHERE d.latest_revision_id IS NOT NULL "
            "AND (r.id IS NULL OR r.document_id <> d.id)"
        ),
        "documents_without_revisions": (
            "SELECT count(*) FROM documents d WHERE NOT EXISTS "
            "(SELECT 1 FROM document_revisions r WHERE r.document_id = d.id)"
        ),
        "documents_without_latest_pointer": (
            "SELECT count(*) FROM documents d WHERE d.latest_revision_id IS NULL "
            "AND EXISTS (SELECT 1 FROM document_revisions r "
            "WHERE r.document_id = d.id)"
        ),
        "latest_pointer_not_highest_revision": (
            "SELECT count(*) FROM documents d "
            "JOIN document_revisions latest ON latest.id = d.latest_revision_id "
            "WHERE latest.revision <> (SELECT max(r.revision) "
            "FROM document_revisions r WHERE r.document_id = d.id)"
        ),
        "latest_pointer_without_applied_event": (
            "SELECT count(*) FROM documents d "
            "JOIN document_revisions latest ON latest.id = d.latest_revision_id "
            "WHERE NOT EXISTS (SELECT 1 FROM ingestion_events e "
            "WHERE e.company_id = d.company_id AND e.document_id = d.id "
            "AND e.revision = latest.revision AND e.status = 'applied')"
        ),
        "documents_without_event_history": (
            "SELECT count(*) FROM documents d WHERE NOT EXISTS "
            "(SELECT 1 FROM ingestion_events e WHERE e.document_id = d.id "
            "AND e.company_id = d.company_id)"
        ),
        "revision_operation_field_violations": (
            "SELECT count(*) FROM document_revisions WHERE "
            "(operation = 'upsert' AND (supplier IS NULL OR visibility IS NULL "
            "OR excerpt IS NULL)) OR "
            "(operation = 'withdraw' AND (supplier IS NOT NULL "
            "OR visibility IS NOT NULL OR excerpt IS NOT NULL))"
        ),
        "identity_missing_company": (
            "SELECT count(*) FROM identities i LEFT JOIN companies c "
            "ON c.id = i.company_id WHERE c.id IS NULL"
        ),
        "credential_missing_identity": (
            "SELECT count(*) FROM api_credentials a LEFT JOIN identities i "
            "ON i.id = a.identity_id WHERE i.id IS NULL"
        ),
    }
    failures: list[str] = []
    with engine.connect() as connection:
        for name, query in checks.items():
            count = int(connection.execute(text(query)).scalar_one())
            if count != 0:
                failures.append(f"{name}={count}")
    assert not failures, "database integrity violations: " + ", ".join(failures)


def set_credential_expired(engine: Engine, credential_id: str) -> None:
    with engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE api_credentials SET expires_at = "
                "CURRENT_TIMESTAMP - INTERVAL '1 minute' WHERE id = :id"
            ),
            {"id": credential_id},
        )


def revoke_credential_row(engine: Engine, credential_id: str) -> None:
    with engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE api_credentials SET revoked_at = CURRENT_TIMESTAMP "
                "WHERE id = :id"
            ),
            {"id": credential_id},
        )


def deactivate_identity(engine: Engine, identity_id: str) -> None:
    with engine.begin() as connection:
        connection.execute(
            text("UPDATE identities SET is_active = false WHERE id = :id"),
            {"id": identity_id},
        )


def install_fail_trigger(
    engine: Engine,
    *,
    table: str = "api_credentials",
    timing: str = "BEFORE INSERT",
) -> tuple[str, str]:
    import uuid

    suffix = uuid.uuid4().hex[:12]
    function = f"fn_synq_test5_fail_{suffix}"
    trigger = f"trg_synq_test5_fail_{suffix}"
    with engine.begin() as connection:
        connection.execute(
            text(
                f"""
                CREATE FUNCTION {function}() RETURNS trigger
                LANGUAGE plpgsql
                AS $$
                BEGIN
                    RAISE EXCEPTION 'injected acceptance failure'
                        USING ERRCODE = 'P0001';
                END;
                $$;
                """
            )
        )
        connection.execute(
            text(
                f"""
                CREATE TRIGGER {trigger} {timing}
                ON {table}
                FOR EACH ROW
                EXECUTE FUNCTION {function}();
                """
            )
        )
    return trigger, function


def drop_trigger(
    engine: Engine,
    table: str,
    trigger: str,
    function: str,
) -> None:
    with engine.begin() as connection:
        connection.execute(text(f"DROP TRIGGER IF EXISTS {trigger} ON {table}"))
        connection.execute(text(f"DROP FUNCTION IF EXISTS {function}()"))


def install_pause_trigger(
    engine: Engine,
    *,
    table: str,
    timing: str = "BEFORE INSERT",
    document_id: str | None = None,
) -> tuple[str, str, int]:
    """Pause inserts on a test table until a held advisory lock is released.

    With ``document_id``, only revisions for that internal document UUID pause,
    so unrelated documents can proceed while the lock is held.
    """

    if table not in {"documents", "document_revisions"}:
        raise ValueError("Unsupported pause-trigger table.")
    if document_id is not None and table != "document_revisions":
        raise ValueError("document_id filtering requires document_revisions.")
    import uuid

    suffix = uuid.uuid4().hex[:12]
    function = f"fn_synq_test5_pause_{suffix}"
    trigger = f"trg_synq_test5_pause_{suffix}"
    lock_key = int.from_bytes(uuid.uuid4().bytes[:4], "big") % 2_000_000_000 + 1
    if document_id is None:
        body = (
            f"BEGIN\n"
            f"    PERFORM pg_advisory_xact_lock({lock_key});\n"
            f"    RETURN NEW;\n"
            f"END;"
        )
    else:
        parsed_document_id = uuid.UUID(document_id)
        body = (
            f"BEGIN\n"
            f"    IF NEW.document_id = '{parsed_document_id}'::uuid THEN\n"
            f"        PERFORM pg_advisory_xact_lock({lock_key});\n"
            f"    END IF;\n"
            f"    RETURN NEW;\n"
            f"END;"
        )
    with engine.begin() as connection:
        connection.execute(
            text(
                f"""
                CREATE FUNCTION {function}() RETURNS trigger
                LANGUAGE plpgsql
                AS $$
                {body}
                $$
                """
            )
        )
        connection.execute(
            text(
                f"""
                CREATE TRIGGER {trigger} {timing}
                ON {table}
                FOR EACH ROW
                EXECUTE FUNCTION {function}();
                """
            )
        )
    return trigger, function, lock_key


def wait_for_wait_event(
    engine: Engine,
    wait_event: str,
    expected: int = 1,
    *,
    timeout: float = 10.0,
) -> None:
    """Wait until ``expected`` live sessions wait on a specific lock event."""

    deadline = time.monotonic() + timeout
    last = -1
    while time.monotonic() < deadline:
        with engine.connect() as connection:
            last = int(
                connection.execute(
                    text(
                        "SELECT count(*) FROM pg_stat_activity "
                        "WHERE datname = current_database() "
                        "AND wait_event_type = 'Lock' "
                        "AND wait_event = :wait_event"
                    ),
                    {"wait_event": wait_event},
                ).scalar_one()
            )
        if last >= expected:
            return
        time.sleep(0.02)
    raise AssertionError(
        f"expected at least {expected} sessions waiting on {wait_event!r}, "
        f"last observed {last}"
    )


@contextmanager
def held_advisory_lock(engine: Engine, lock_key: int) -> Iterator[None]:
    """Hold a session-level PostgreSQL advisory lock on its own connection."""

    with engine.connect() as locker:
        locker.execute(
            text("SELECT pg_advisory_lock(:key)"), {"key": lock_key}
        )
        try:
            yield
        finally:
            unlocked = locker.execute(
                text("SELECT pg_advisory_unlock(:key)"), {"key": lock_key}
            ).scalar_one()
            locker.commit()
            if unlocked is not True:
                raise AssertionError("advisory lock was not held by blocker")


def wait_for_lock_waiters(
    engine: Engine,
    expected: int,
    *,
    timeout: float = 10.0,
) -> None:
    """Poll PostgreSQL until ``expected`` sessions wait on heavyweight locks."""

    deadline = time.monotonic() + timeout
    last_count = -1
    while time.monotonic() < deadline:
        with engine.connect() as connection:
            last_count = int(
                connection.execute(
                    text(
                        "SELECT count(*) FROM pg_stat_activity "
                        "WHERE datname = current_database() "
                        "AND wait_event_type = 'Lock'"
                    )
                ).scalar_one()
            )
        if last_count >= expected:
            return
        time.sleep(0.02)
    raise AssertionError(
        f"expected at least {expected} lock waiters, last observed {last_count}"
    )
