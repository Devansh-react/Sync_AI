"""Initial Synq AI schema: six tables, constraints, indexes, and event guard.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-15 00:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0001_initial_schema"
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # ------------------------------------------------------------------ companies
    op.create_table(
        "companies",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("slug", sa.String(length=80), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_companies"),
        sa.UniqueConstraint("slug", name="uq_companies_slug"),
    )

    # ------------------------------------------------------------------ identities
    op.create_table(
        "identities",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("company_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("identity_name", sa.String(length=100), nullable=False),
        sa.Column("identity_type", sa.String(length=20), nullable=False),
        sa.Column("role", sa.String(length=20), nullable=True),
        sa.Column(
            "is_active",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["company_id"],
            ["companies.id"],
            name="fk_identities_company_id",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_identities"),
        sa.UniqueConstraint(
            "company_id",
            "identity_name",
            name="uq_identities_company_identity_name",
        ),
        sa.CheckConstraint(
            "identity_type IN ('feed', 'reader')",
            name="ck_identities_identity_type",
        ),
        sa.CheckConstraint(
            "(identity_type = 'feed' AND role IS NULL) OR "
            "(identity_type = 'reader' AND role IS NOT NULL "
            "AND role IN ('finance', 'operations'))",
            name="ck_identities_identity_type_role",
        ),
    )

    # ------------------------------------------------------------------ api_credentials
    op.create_table(
        "api_credentials",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("identity_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("key_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("credential_hash", sa.LargeBinary(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["identity_id"],
            ["identities.id"],
            name="fk_api_credentials_identity_id",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_api_credentials"),
        sa.UniqueConstraint("key_id", name="uq_api_credentials_key_id"),
        sa.CheckConstraint(
            "octet_length(credential_hash) = 32",
            name="ck_api_credentials_hash_length",
        ),
    )
    op.create_index(
        "idx_api_credentials_identity_id",
        "api_credentials",
        ["identity_id"],
        unique=False,
    )

    # ------------------------------------------------------------------ documents
    # latest_revision_id is nullable so the document can be inserted before its
    # first revision. The composite FK to document_revisions is added after the
    # revisions table exists, breaking the circular dependency.
    op.create_table(
        "documents",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("company_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("external_document_id", sa.String(length=255), nullable=False),
        sa.Column(
            "latest_revision_id", postgresql.UUID(as_uuid=True), nullable=True
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["company_id"],
            ["companies.id"],
            name="fk_documents_company_id",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_documents"),
        sa.UniqueConstraint(
            "company_id",
            "external_document_id",
            name="uq_documents_company_external_id",
        ),
        sa.UniqueConstraint(
            "company_id",
            "id",
            name="uq_documents_company_id_id",
        ),
    )

    # ------------------------------------------------------------------ document_revisions
    op.create_table(
        "document_revisions",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("document_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("operation", sa.String(length=20), nullable=False),
        sa.Column("supplier", sa.String(length=255), nullable=True),
        sa.Column("visibility", sa.String(length=20), nullable=True),
        sa.Column("excerpt", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["documents.id"],
            name="fk_document_revisions_document_id",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_document_revisions"),
        sa.UniqueConstraint(
            "document_id",
            "revision",
            name="uq_document_revisions_document_revision",
        ),
        sa.UniqueConstraint(
            "document_id",
            "id",
            name="uq_document_revisions_document_id_id",
        ),
        sa.CheckConstraint(
            "revision > 0",
            name="ck_document_revisions_revision_positive",
        ),
        sa.CheckConstraint(
            "operation IN ('upsert', 'withdraw')",
            name="ck_document_revisions_operation_valid",
        ),
        sa.CheckConstraint(
            "visibility IS NULL OR visibility IN ('finance', 'operations')",
            name="ck_document_revisions_visibility_valid",
        ),
        sa.CheckConstraint(
            "(operation = 'upsert' AND supplier IS NOT NULL "
            "AND visibility IS NOT NULL AND excerpt IS NOT NULL) OR "
            "(operation = 'withdraw' AND supplier IS NULL "
            "AND visibility IS NULL AND excerpt IS NULL)",
            name="ck_document_revisions_operation_fields",
        ),
    )
    op.create_index(
        "idx_revisions_supplier_normalized",
        "document_revisions",
        [sa.text("LOWER(BTRIM(supplier))")],
        unique=False,
    )

    # Composite self-document FK: a latest revision must belong to this document.
    op.create_foreign_key(
        "fk_documents_latest_revision",
        "documents",
        "document_revisions",
        ["id", "latest_revision_id"],
        ["document_id", "id"],
    )

    # ------------------------------------------------------------------ ingestion_events
    op.create_table(
        "ingestion_events",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("company_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("document_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("event_id", sa.String(length=255), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column(
            "payload",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
        ),
        sa.Column("status", sa.String(length=30), nullable=False),
        sa.Column(
            "received_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["company_id"],
            ["companies.id"],
            name="fk_ingestion_events_company_id",
        ),
        sa.ForeignKeyConstraint(
            ["company_id", "document_id"],
            ["documents.company_id", "documents.id"],
            name="fk_ingestion_events_company_document",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_ingestion_events"),
        sa.UniqueConstraint(
            "company_id",
            "event_id",
            name="uq_ingestion_events_company_event",
        ),
        sa.CheckConstraint(
            "revision > 0",
            name="ck_ingestion_events_revision_positive",
        ),
        sa.CheckConstraint(
            "status IN ('processing', 'applied', 'stale', 'duplicate_revision')",
            name="ck_ingestion_events_status_valid",
        ),
        sa.CheckConstraint(
            "status = 'processing' OR document_id IS NOT NULL",
            name="ck_ingestion_events_final_requires_document",
        ),
    )
    op.create_index(
        "idx_events_company_document_revision",
        "ingestion_events",
        ["company_id", "document_id", "revision"],
        unique=False,
    )

    # Commit-time guard: a transaction may temporarily reserve an event as
    # 'processing' (with NULL document_id), but may not COMMIT it in that state.
    # PostgreSQL CHECK constraints are immediate, so a deferred constraint
    # trigger is required to enforce finalization at COMMIT.
    op.execute(
        """
        CREATE FUNCTION synq_assert_ingestion_event_finalized()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        DECLARE
            current_status VARCHAR(30);
            current_document_id UUID;
        BEGIN
            SELECT status, document_id
              INTO current_status, current_document_id
              FROM ingestion_events
             WHERE id = NEW.id;

            IF NOT FOUND THEN
                RETURN NULL;
            END IF;

            IF current_status NOT IN ('applied', 'stale', 'duplicate_revision') THEN
                RAISE EXCEPTION
                    'ingestion_events row % must be finalized before commit (status=%)',
                    NEW.id, current_status
                    USING ERRCODE = 'check_violation';
            END IF;

            IF current_document_id IS NULL THEN
                RAISE EXCEPTION
                    'ingestion_events row % must reference a document before commit',
                    NEW.id
                    USING ERRCODE = 'check_violation';
            END IF;

            RETURN NULL;
        END;
        $$;
        """
    )
    op.execute(
        """
        CREATE CONSTRAINT TRIGGER trg_ingestion_events_finalized
        AFTER INSERT OR UPDATE ON ingestion_events
        DEFERRABLE INITIALLY DEFERRED
        FOR EACH ROW
        EXECUTE FUNCTION synq_assert_ingestion_event_finalized();
        """
    )


def downgrade() -> None:
    op.execute(
        "DROP TRIGGER IF EXISTS trg_ingestion_events_finalized ON ingestion_events;"
    )
    op.execute("DROP FUNCTION IF EXISTS synq_assert_ingestion_event_finalized();")

    op.drop_index(
        "idx_events_company_document_revision",
        table_name="ingestion_events",
    )
    op.drop_table("ingestion_events")

    # Break the documents <-> document_revisions cycle before dropping either.
    op.drop_constraint(
        "fk_documents_latest_revision",
        "documents",
        type_="foreignkey",
    )
    op.drop_index(
        "idx_revisions_supplier_normalized",
        table_name="document_revisions",
    )
    op.drop_table("document_revisions")
    op.drop_table("documents")

    op.drop_index(
        "idx_api_credentials_identity_id",
        table_name="api_credentials",
    )
    op.drop_table("api_credentials")
    op.drop_table("identities")
    op.drop_table("companies")
