"""Unit tests for ORM model validation (no database required)."""

from __future__ import annotations

from uuid import uuid4

import pytest

from app.db.models import ApiCredential, DocumentRevision, Identity, IngestionEvent


# --------------------------------------------------------------------- identities


@pytest.mark.parametrize(
    ("identity_type", "role"),
    [
        ("feed", None),
        ("reader", "finance"),
        ("reader", "operations"),
    ],
)
def test_valid_identity_type_role_combinations(identity_type: str, role: str | None) -> None:
    identity = Identity(
        company_id=uuid4(),
        identity_name="unit_identity",
        identity_type=identity_type,
        role=role,
    )
    identity.validate()


@pytest.mark.parametrize(
    ("identity_type", "role"),
    [
        ("feed", "finance"),
        ("feed", "operations"),
        ("reader", None),
        ("reader", "admin"),
        ("reader", ""),
        ("admin", None),
        ("FEED", None),
    ],
)
def test_invalid_identity_type_or_role_combinations(identity_type: str, role: str | None) -> None:
    identity = Identity(
        company_id=uuid4(),
        identity_name="bad_identity",
        identity_type=identity_type,
        role=role,
    )
    with pytest.raises(ValueError):
        identity.validate()


# --------------------------------------------------------------------- revisions


@pytest.mark.parametrize(
    ("visibility", "supplier", "excerpt"),
    [
        ("finance", "Acme", "Net 30"),
        ("operations", " Birch Logistics ", "45 days"),
    ],
)
def test_valid_upsert_revision(visibility: str, supplier: str, excerpt: str) -> None:
    revision = DocumentRevision(
        document_id=uuid4(),
        revision=1,
        operation="upsert",
        supplier=supplier,
        visibility=visibility,
        excerpt=excerpt,
    )
    revision.validate()


@pytest.mark.parametrize("revision_number", [0, -1, -100])
def test_revision_must_be_positive(revision_number: int) -> None:
    revision = DocumentRevision(
        document_id=uuid4(),
        revision=revision_number,
        operation="withdraw",
        supplier=None,
        visibility=None,
        excerpt=None,
    )
    with pytest.raises(ValueError, match="greater than zero"):
        revision.validate()


@pytest.mark.parametrize("bad_revision", [None, True, False, "1", 1.5])
def test_revision_must_be_an_integer(bad_revision: object) -> None:
    revision = DocumentRevision(
        document_id=uuid4(),
        revision=bad_revision,  # type: ignore[arg-type]
        operation="withdraw",
        supplier=None,
        visibility=None,
        excerpt=None,
    )
    with pytest.raises(ValueError, match="greater than zero"):
        revision.validate()


@pytest.mark.parametrize("operation", ["delete", "UPSERT", "", None])
def test_invalid_operation_is_rejected(operation: object) -> None:
    revision = DocumentRevision(
        document_id=uuid4(),
        revision=1,
        operation=operation,  # type: ignore[arg-type]
        supplier=None,
        visibility=None,
        excerpt=None,
    )
    with pytest.raises(ValueError, match="operation"):
        revision.validate()


@pytest.mark.parametrize("visibility", ["public", "FINANCE", "", None])
def test_upsert_requires_allowed_visibility(visibility: str | None) -> None:
    revision = DocumentRevision(
        document_id=uuid4(),
        revision=1,
        operation="upsert",
        supplier="Acme",
        visibility=visibility,
        excerpt="Net 30",
    )
    with pytest.raises(ValueError, match="visibility"):
        revision.validate()


@pytest.mark.parametrize(
    ("supplier", "excerpt"),
    [(None, "Net 30"), ("Acme", None), (None, None)],
)
def test_upsert_requires_supplier_and_excerpt(supplier: str | None, excerpt: str | None) -> None:
    revision = DocumentRevision(
        document_id=uuid4(),
        revision=1,
        operation="upsert",
        supplier=supplier,
        visibility="finance",
        excerpt=excerpt,
    )
    with pytest.raises(ValueError, match="Upsert revisions require"):
        revision.validate()


def test_valid_withdraw_revision_has_no_business_fields() -> None:
    revision = DocumentRevision(
        document_id=uuid4(),
        revision=3,
        operation="withdraw",
        supplier=None,
        visibility=None,
        excerpt=None,
    )
    revision.validate()


@pytest.mark.parametrize(
    ("supplier", "visibility", "excerpt"),
    [
        ("Acme", "finance", "Net 30"),
        ("Acme", None, None),
        (None, "finance", None),
        (None, None, "Net 30"),
        ("", None, None),
        (None, "", None),
        (None, None, ""),
    ],
)
def test_withdraw_requires_null_business_fields(
    supplier: str | None,
    visibility: str | None,
    excerpt: str | None,
) -> None:
    revision = DocumentRevision(
        document_id=uuid4(),
        revision=3,
        operation="withdraw",
        supplier=supplier,
        visibility=visibility,
        excerpt=excerpt,
    )
    with pytest.raises(ValueError, match="Withdraw revisions require"):
        revision.validate()


# --------------------------------------------------------------------- credentials


def test_valid_credential_hash_is_32_bytes() -> None:
    credential = ApiCredential(
        identity_id=uuid4(),
        key_id=uuid4(),
        credential_hash=b"\xab" * 32,
    )
    credential.validate()


@pytest.mark.parametrize(
    "bad_hash",
    [b"", b"\x01" * 31, b"\x01" * 33, b"\x01" * 64],
)
def test_credential_hash_length_must_be_32_bytes(bad_hash: bytes) -> None:
    credential = ApiCredential(
        identity_id=uuid4(),
        key_id=uuid4(),
        credential_hash=bad_hash,
    )
    with pytest.raises(ValueError, match="32 bytes"):
        credential.validate()


def test_credential_hash_must_be_bytes() -> None:
    credential = ApiCredential(
        identity_id=uuid4(),
        key_id=uuid4(),
        credential_hash="a" * 32,  # type: ignore[arg-type]
    )
    with pytest.raises(ValueError, match="raw bytes"):
        credential.validate()


def test_credential_key_id_is_required() -> None:
    credential = ApiCredential(
        identity_id=uuid4(),
        key_id=None,  # type: ignore[arg-type]
        credential_hash=b"\x01" * 32,
    )
    with pytest.raises(ValueError, match="key_id"):
        credential.validate()


# --------------------------------------------------------------------- ingestion events


@pytest.mark.parametrize(
    ("status", "document_id"),
    [
        ("processing", None),
        ("processing", uuid4()),
        ("applied", uuid4()),
        ("stale", uuid4()),
        ("duplicate_revision", uuid4()),
    ],
)
def test_valid_event_status_combinations(status: str, document_id: object) -> None:
    event = IngestionEvent(
        company_id=uuid4(),
        document_id=document_id,
        event_id="EVT-1",
        revision=1,
        payload={"document_id": "DOC-1"},
        status=status,
    )
    event.validate()


@pytest.mark.parametrize("status", ["applied", "stale", "duplicate_revision"])
def test_finalized_event_requires_document(status: str) -> None:
    event = IngestionEvent(
        company_id=uuid4(),
        document_id=None,
        event_id="EVT-1",
        revision=1,
        payload={"document_id": "DOC-1"},
        status=status,
    )
    with pytest.raises(ValueError, match="document_id"):
        event.validate()


@pytest.mark.parametrize("status", ["failed", "rejected", "APPLIED", "", None])
def test_invalid_event_status_is_rejected(status: object) -> None:
    event = IngestionEvent(
        company_id=uuid4(),
        document_id=uuid4(),
        event_id="EVT-1",
        revision=1,
        payload={"document_id": "DOC-1"},
        status=status,  # type: ignore[arg-type]
    )
    with pytest.raises(ValueError, match="status"):
        event.validate()


@pytest.mark.parametrize("revision_number", [0, -1, None, True])
def test_event_revision_must_be_positive_integer(revision_number: object) -> None:
    event = IngestionEvent(
        company_id=uuid4(),
        document_id=uuid4(),
        event_id="EVT-1",
        revision=revision_number,  # type: ignore[arg-type]
        payload={"document_id": "DOC-1"},
        status="applied",
    )
    with pytest.raises(ValueError, match="greater than zero"):
        event.validate()


def test_event_payload_is_required() -> None:
    event = IngestionEvent(
        company_id=uuid4(),
        document_id=uuid4(),
        event_id="EVT-1",
        revision=1,
        payload=None,  # type: ignore[arg-type]
        status="applied",
    )
    with pytest.raises(ValueError, match="payload"):
        event.validate()
