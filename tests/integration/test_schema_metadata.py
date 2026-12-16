"""Catalog-level verification of the migrated PostgreSQL schema."""

from __future__ import annotations

from sqlalchemy import inspect, text
from sqlalchemy.engine import Connection

SIX_TABLES = {
    "companies",
    "identities",
    "api_credentials",
    "documents",
    "document_revisions",
    "ingestion_events",
}

EXPECTED_UNIQUE_CONSTRAINTS: dict[str, set[tuple[str, tuple[str, ...]]]] = {
    "companies": {("uq_companies_slug", ("slug",))},
    "identities": {
        ("uq_identities_company_identity_name", ("company_id", "identity_name"))
    },
    "api_credentials": {("uq_api_credentials_key_id", ("key_id",))},
    "documents": {
        (
            "uq_documents_company_external_id",
            ("company_id", "external_document_id"),
        ),
        ("uq_documents_company_id_id", ("company_id", "id")),
    },
    "document_revisions": {
        (
            "uq_document_revisions_document_revision",
            ("document_id", "revision"),
        ),
        ("uq_document_revisions_document_id_id", ("document_id", "id")),
    },
    "ingestion_events": {
        ("uq_ingestion_events_company_event", ("company_id", "event_id"))
    },
}

EXPECTED_FOREIGN_KEYS: dict[
    str, set[tuple[str, tuple[str, ...], str, tuple[str, ...]]]
] = {
    "companies": set(),
    "identities": {
        ("fk_identities_company_id", ("company_id",), "companies", ("id",))
    },
    "api_credentials": {
        (
            "fk_api_credentials_identity_id",
            ("identity_id",),
            "identities",
            ("id",),
        )
    },
    "documents": {
        ("fk_documents_company_id", ("company_id",), "companies", ("id",)),
        (
            "fk_documents_latest_revision",
            ("id", "latest_revision_id"),
            "document_revisions",
            ("document_id", "id"),
        ),
    },
    "document_revisions": {
        ("fk_document_revisions_document_id", ("document_id",), "documents", ("id",))
    },
    "ingestion_events": {
        (
            "fk_ingestion_events_company_id",
            ("company_id",),
            "companies",
            ("id",),
        ),
        (
            "fk_ingestion_events_company_document",
            ("company_id", "document_id"),
            "documents",
            ("company_id", "id"),
        ),
    },
}

EXPECTED_CHECK_CONSTRAINTS = {
    "identities": {
        "ck_identities_identity_type",
        "ck_identities_identity_type_role",
    },
    "api_credentials": {"ck_api_credentials_hash_length"},
    "document_revisions": {
        "ck_document_revisions_revision_positive",
        "ck_document_revisions_operation_valid",
        "ck_document_revisions_visibility_valid",
        "ck_document_revisions_operation_fields",
    },
    "ingestion_events": {
        "ck_ingestion_events_revision_positive",
        "ck_ingestion_events_status_valid",
        "ck_ingestion_events_final_requires_document",
    },
}

EXPECTED_INDEXES: dict[str, set[str]] = {
    "companies": {"pk_companies", "uq_companies_slug"},
    "identities": {"pk_identities", "uq_identities_company_identity_name"},
    "api_credentials": {
        "pk_api_credentials",
        "uq_api_credentials_key_id",
        "idx_api_credentials_identity_id",
    },
    "documents": {
        "pk_documents",
        "uq_documents_company_external_id",
        "uq_documents_company_id_id",
    },
    "document_revisions": {
        "pk_document_revisions",
        "uq_document_revisions_document_revision",
        "uq_document_revisions_document_id_id",
        "idx_revisions_supplier_normalized",
    },
    "ingestion_events": {
        "pk_ingestion_events",
        "uq_ingestion_events_company_event",
        "idx_events_company_document_revision",
    },
}

# (data_type, is_nullable, character_maximum_length)
EXPECTED_COLUMNS: dict[str, dict[str, tuple[str, str, int | None]]] = {
    "companies": {
        "id": ("uuid", "NO", None),
        "name": ("character varying", "NO", 120),
        "slug": ("character varying", "NO", 80),
        "created_at": ("timestamp with time zone", "NO", None),
    },
    "identities": {
        "id": ("uuid", "NO", None),
        "company_id": ("uuid", "NO", None),
        "identity_name": ("character varying", "NO", 100),
        "identity_type": ("character varying", "NO", 20),
        "role": ("character varying", "YES", 20),
        "is_active": ("boolean", "NO", None),
        "created_at": ("timestamp with time zone", "NO", None),
    },
    "api_credentials": {
        "id": ("uuid", "NO", None),
        "identity_id": ("uuid", "NO", None),
        "key_id": ("uuid", "NO", None),
        "credential_hash": ("bytea", "NO", None),
        "created_at": ("timestamp with time zone", "NO", None),
        "expires_at": ("timestamp with time zone", "YES", None),
        "revoked_at": ("timestamp with time zone", "YES", None),
        "last_used_at": ("timestamp with time zone", "YES", None),
    },
    "documents": {
        "id": ("uuid", "NO", None),
        "company_id": ("uuid", "NO", None),
        "external_document_id": ("character varying", "NO", 255),
        "latest_revision_id": ("uuid", "YES", None),
        "created_at": ("timestamp with time zone", "NO", None),
        "updated_at": ("timestamp with time zone", "NO", None),
    },
    "document_revisions": {
        "id": ("uuid", "NO", None),
        "document_id": ("uuid", "NO", None),
        "revision": ("integer", "NO", None),
        "operation": ("character varying", "NO", 20),
        "supplier": ("character varying", "YES", 255),
        "visibility": ("character varying", "YES", 20),
        "excerpt": ("text", "YES", None),
        "created_at": ("timestamp with time zone", "NO", None),
    },
    "ingestion_events": {
        "id": ("uuid", "NO", None),
        "company_id": ("uuid", "NO", None),
        "document_id": ("uuid", "YES", None),
        "event_id": ("character varying", "NO", 255),
        "revision": ("integer", "NO", None),
        "payload": ("jsonb", "NO", None),
        "status": ("character varying", "NO", 30),
        "received_at": ("timestamp with time zone", "NO", None),
    },
}


def test_all_six_tables_and_alembic_version_exist(db_conn: Connection) -> None:
    tables = set(inspect(db_conn).get_table_names())
    assert tables == SIX_TABLES | {"alembic_version"}


def test_every_table_has_single_uuid_id_primary_key(db_conn: Connection) -> None:
    inspector = inspect(db_conn)
    for table in sorted(SIX_TABLES):
        pk = inspector.get_pk_constraint(table)
        assert pk["constrained_columns"] == ["id"], table
        id_type = db_conn.execute(
            text(
                "SELECT data_type FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = :table "
                "AND column_name = 'id'"
            ),
            {"table": table},
        ).scalar_one()
        assert id_type == "uuid"


def test_all_expected_unique_constraints_exist(db_conn: Connection) -> None:
    inspector = inspect(db_conn)
    for table, expected in EXPECTED_UNIQUE_CONSTRAINTS.items():
        actual = {
            (constraint["name"], tuple(constraint["column_names"]))
            for constraint in inspector.get_unique_constraints(table)
        }
        assert actual == expected, table


def test_all_expected_foreign_keys_exist_with_no_action(db_conn: Connection) -> None:
    inspector = inspect(db_conn)
    for table, expected in EXPECTED_FOREIGN_KEYS.items():
        actual_constraints = inspector.get_foreign_keys(table)
        actual = {
            (
                fk["name"],
                tuple(fk["constrained_columns"]),
                fk["referred_table"],
                tuple(fk["referred_columns"]),
            )
            for fk in actual_constraints
        }
        assert actual == expected, table
        for fk in actual_constraints:
            # Default NO ACTION prevents silent cascades/deletes or pointer rewrites.
            assert (fk["options"].get("ondelete") or "NO ACTION") == "NO ACTION"
            assert (fk["options"].get("onupdate") or "NO ACTION") == "NO ACTION"


def test_all_expected_check_constraints_exist(db_conn: Connection) -> None:
    rows = db_conn.execute(
        text(
            """
            SELECT c.relname AS table_name,
                   con.conname AS constraint_name,
                   pg_get_constraintdef(con.oid) AS definition
            FROM pg_constraint AS con
            JOIN pg_class AS c ON c.oid = con.conrelid
            JOIN pg_namespace AS n ON n.oid = c.relnamespace
            WHERE con.contype = 'c' AND n.nspname = 'public'
            ORDER BY c.relname, con.conname
            """
        )
    ).all()
    actual: dict[str, set[str]] = {}
    definitions: dict[str, str] = {}
    for table_name, constraint_name, definition in rows:
        actual.setdefault(table_name, set()).add(constraint_name)
        definitions[constraint_name] = definition

    assert actual == EXPECTED_CHECK_CONSTRAINTS
    assert "identity_type" in definitions["ck_identities_identity_type"]
    assert "role IS NULL" in definitions["ck_identities_identity_type_role"]
    assert "octet_length" in definitions["ck_api_credentials_hash_length"]
    revision_fields = definitions["ck_document_revisions_operation_fields"]
    assert "'upsert'" in revision_fields and "'withdraw'" in revision_fields
    assert "supplier IS NULL" in revision_fields and "excerpt IS NULL" in revision_fields
    assert "document_id IS NOT NULL" in definitions["ck_ingestion_events_final_requires_document"]


def test_explicit_indexes_are_exactly_the_reviewed_set(db_conn: Connection) -> None:
    rows = db_conn.execute(
        text(
            """
            SELECT tablename, indexname, indexdef
            FROM pg_indexes
            WHERE schemaname = 'public' AND tablename <> 'alembic_version'
            ORDER BY tablename, indexname
            """
        )
    ).all()
    actual: dict[str, set[str]] = {}
    definitions: dict[str, str] = {}
    for table_name, index_name, index_def in rows:
        actual.setdefault(table_name, set()).add(index_name)
        definitions[index_name] = index_def

    assert actual == EXPECTED_INDEXES
    # Company-scoped document lookups use uq_documents_company_external_id's
    # leading company_id column; no redundant idx_documents_company is created.
    assert "idx_documents_company" not in definitions
    normalized_supplier_def = definitions["idx_revisions_supplier_normalized"].lower()
    assert "lower(btrim" in normalized_supplier_def
    assert "supplier" in normalized_supplier_def
    events_index = definitions["idx_events_company_document_revision"].lower()
    assert "(company_id, document_id, revision)" in events_index


def test_columns_types_lengths_and_nullability_match_specification(
    db_conn: Connection,
) -> None:
    rows = db_conn.execute(
        text(
            """
            SELECT table_name, column_name, data_type, is_nullable,
                   character_maximum_length
            FROM information_schema.columns
            WHERE table_schema = 'public' AND table_name <> 'alembic_version'
            ORDER BY table_name, ordinal_position
            """
        )
    ).all()
    actual: dict[str, dict[str, tuple[str, str, int | None]]] = {}
    for table_name, column_name, data_type, is_nullable, max_length in rows:
        actual.setdefault(table_name, {})[column_name] = (
            data_type,
            is_nullable,
            max_length,
        )

    assert actual == EXPECTED_COLUMNS


def test_server_defaults_match_specification(db_conn: Connection) -> None:
    rows = db_conn.execute(
        text(
            """
            SELECT table_name, column_name, column_default
            FROM information_schema.columns
            WHERE table_schema = 'public'
              AND table_name <> 'alembic_version'
              AND column_default IS NOT NULL
            """
        )
    ).all()
    defaults = {(table, column): default for table, column, default in rows}

    expected = {
        ("companies", "id"): "gen_random_uuid()",
        ("companies", "created_at"): "now()",
        ("identities", "id"): "gen_random_uuid()",
        ("identities", "is_active"): "true",
        ("identities", "created_at"): "now()",
        ("api_credentials", "id"): "gen_random_uuid()",
        ("api_credentials", "created_at"): "now()",
        ("documents", "id"): "gen_random_uuid()",
        ("documents", "created_at"): "now()",
        ("documents", "updated_at"): "now()",
        ("document_revisions", "id"): "gen_random_uuid()",
        ("document_revisions", "created_at"): "now()",
        ("ingestion_events", "id"): "gen_random_uuid()",
        ("ingestion_events", "received_at"): "now()",
    }
    assert defaults == expected


def test_credential_table_contains_no_plaintext_key_column(db_conn: Connection) -> None:
    columns = set(EXPECTED_COLUMNS["api_credentials"])
    assert columns == {
        "id",
        "identity_id",
        "key_id",
        "credential_hash",
        "created_at",
        "expires_at",
        "revoked_at",
        "last_used_at",
    }
    assert not any(
        forbidden in column for column in columns for forbidden in ("api_key", "secret", "plaintext")
    )


def test_deferred_event_finalization_trigger_is_installed(db_conn: Connection) -> None:
    row = db_conn.execute(
        text(
            """
            SELECT t.tgname,
                   t.tgdeferrable,
                   t.tginitdeferred,
                   t.tgconstraint <> 0 AS is_constraint_trigger,
                   p.proname,
                   pg_get_triggerdef(t.oid) AS trigger_def
            FROM pg_trigger AS t
            JOIN pg_class AS c ON c.oid = t.tgrelid
            JOIN pg_proc AS p ON p.oid = t.tgfoid
            WHERE c.relname = 'ingestion_events'
              AND t.tgname = 'trg_ingestion_events_finalized'
            """
        )
    ).one()
    assert row.tgname == "trg_ingestion_events_finalized"
    assert row.tgdeferrable is True
    assert row.tginitdeferred is True
    assert row.is_constraint_trigger is True
    assert row.proname == "synq_assert_ingestion_event_finalized"
    assert "AFTER INSERT OR UPDATE ON public.ingestion_events" in row.trigger_def
    assert "DEFERRABLE INITIALLY DEFERRED" in row.trigger_def
