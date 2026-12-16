"""Import every model so Base.metadata is complete for Alembic and tests."""

from app.db.models.api_credential import ApiCredential
from app.db.models.company import Company
from app.db.models.document import Document
from app.db.models.document_revision import DocumentRevision
from app.db.models.identity import Identity
from app.db.models.ingestion_event import IngestionEvent

__all__ = [
    "ApiCredential",
    "Company",
    "Document",
    "DocumentRevision",
    "Identity",
    "IngestionEvent",
]
