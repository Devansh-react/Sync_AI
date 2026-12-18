"""Shared helpers for Stage 4 deterministic answer tests."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterator
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.db.models import Document, DocumentRevision
from app.services.company_provisioning import CompanyProvisioningResult
from app.services.event_ingestion_service import EventIngestionResult
from tests.fixtures.stage2 import (
    bearer_headers,
    build_admin_test_app,
    identity_credential_map,
    make_stage2_settings,
    provision_test_company,
)
from tests.fixtures.stage3 import (
    run_ingest,
    upsert_payload,
    withdraw_payload,
)

SUPPORTED_QUESTION = "What are the payment terms?"
DEFAULT_SUPPLIER = "Kite Bearings"


@dataclass(frozen=True, slots=True)
class Stage4Context:
    company: CompanyProvisioningResult
    settings: Settings
    client: TestClient


@pytest.fixture
def stage4_context(
    committed_engine: Engine,
    session_factory: sessionmaker[Session],
) -> Iterator[Stage4Context]:
    """Provision one company and expose a TestClient with test DB overrides."""

    del committed_engine
    settings = make_stage2_settings(
        credential_last_used_update_interval_seconds=0
    )
    company = provision_test_company(session_factory, settings)
    app = build_admin_test_app(session_factory, settings)
    with TestClient(app) as client:
        yield Stage4Context(company=company, settings=settings, client=client)


def feed_key(context: Stage4Context) -> str:
    return identity_credential_map(context.company)[("feed", None)][1].api_key


def reader_key(context: Stage4Context, role: str) -> str:
    return identity_credential_map(context.company)[("reader", role)][1].api_key


def answer_payload(
    supplier: str = DEFAULT_SUPPLIER,
    question: str = SUPPORTED_QUESTION,
) -> dict[str, Any]:
    return {"supplier": supplier, "question": question}


def post_answer(
    client: TestClient,
    api_key: str,
    payload: dict[str, Any],
    **kwargs: Any,
):
    return client.post(
        "/answers",
        headers=bearer_headers(api_key),
        json=payload,
        **kwargs,
    )


def ask(
    client: TestClient,
    api_key: str,
    supplier: str = DEFAULT_SUPPLIER,
    question: str = SUPPORTED_QUESTION,
    **kwargs: Any,
):
    return post_answer(client, api_key, answer_payload(supplier, question), **kwargs)


def seed_upsert(
    session_factory: sessionmaker[Session],
    company_id: UUID,
    *,
    event_id: str,
    document_id: str,
    revision: int = 1,
    supplier: str = DEFAULT_SUPPLIER,
    visibility: str = "finance",
    excerpt: str = "Payment terms: net 45 days.",
) -> EventIngestionResult:
    """Seed one applied upsert through the real Stage 3 service."""

    payload = upsert_payload(
        event_id=event_id,
        document_id=document_id,
        revision=revision,
        supplier=supplier,
        visibility=visibility,
        excerpt=excerpt,
    )
    result = run_ingest(session_factory, company_id, payload)
    assert result.status == "applied"
    return result


def seed_withdraw(
    session_factory: sessionmaker[Session],
    company_id: UUID,
    *,
    event_id: str,
    document_id: str,
    revision: int,
) -> EventIngestionResult:
    """Seed one applied withdrawal through the real Stage 3 service."""

    payload = withdraw_payload(
        event_id=event_id,
        document_id=document_id,
        revision=revision,
    )
    result = run_ingest(session_factory, company_id, payload)
    assert result.status == "applied"
    return result


def document_id_for(
    session_factory: sessionmaker[Session],
    company_id: UUID,
    external_document_id: str,
) -> UUID:
    with session_factory() as session:
        return session.execute(
            select(Document.id).where(
                Document.company_id == company_id,
                Document.external_document_id == external_document_id,
            )
        ).scalar_one()


def set_stored_supplier(
    session_factory: sessionmaker[Session],
    company_id: UUID,
    external_document_id: str,
    supplier: str,
) -> None:
    """Rewrite the stored supplier text for the document's revisions.

    Stage 3 normalizes supplier input before storing it, so this helper lets
    tests prove the SQL ``LOWER(BTRIM(supplier))`` matching predicate against
    legacy or externally-written whitespace/case.
    """

    internal_id = document_id_for(
        session_factory, company_id, external_document_id
    )
    with session_factory() as session, session.begin():
        session.execute(
            update(DocumentRevision)
            .where(DocumentRevision.document_id == internal_id)
            .values(supplier=supplier)
        )
