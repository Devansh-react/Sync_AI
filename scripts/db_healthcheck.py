"""Read-only PostgreSQL readiness and schema-status check.

Examples:
    python -m scripts.db_healthcheck
    python -m scripts.db_healthcheck --wait 30
    python -m scripts.db_healthcheck --require-schema
"""

from __future__ import annotations

import argparse
import sys
import time
from dataclasses import dataclass

from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from app.db.session import dispose_engine, get_engine

REQUIRED_TABLES: tuple[str, ...] = (
    "companies",
    "identities",
    "api_credentials",
    "documents",
    "document_revisions",
    "ingestion_events",
)


@dataclass(frozen=True, slots=True)
class DatabaseHealth:
    database: str
    server_version: str
    tables_present: tuple[str, ...]
    tables_missing: tuple[str, ...]
    alembic_revision: str | None

    @property
    def schema_ready(self) -> bool:
        return not self.tables_missing and self.alembic_revision is not None


def check_database(engine: Engine) -> DatabaseHealth:
    """Return database connectivity and schema status without exposing secrets."""

    with engine.connect() as connection:
        row = connection.execute(
            text(
                "SELECT current_database(), current_setting('server_version')"
            )
        ).one()
        existing_tables = set(inspect(connection).get_table_names())

        present = tuple(name for name in REQUIRED_TABLES if name in existing_tables)
        missing = tuple(name for name in REQUIRED_TABLES if name not in existing_tables)

        alembic_revision: str | None = None
        if "alembic_version" in existing_tables:
            alembic_revision = connection.execute(
                text("SELECT version_num FROM alembic_version LIMIT 1")
            ).scalar_one_or_none()

    return DatabaseHealth(
        database=str(row[0]),
        server_version=str(row[1]),
        tables_present=present,
        tables_missing=missing,
        alembic_revision=alembic_revision,
    )


def wait_for_database(
    engine: Engine,
    wait_seconds: float = 0.0,
    interval_seconds: float = 0.5,
) -> DatabaseHealth:
    """Retry connectivity checks until ``wait_seconds`` elapses."""

    deadline = time.monotonic() + max(wait_seconds, 0.0)
    while True:
        try:
            return check_database(engine)
        except SQLAlchemyError:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise
            time.sleep(min(interval_seconds, remaining))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Check PostgreSQL connectivity and Stage 1 schema readiness."
    )
    parser.add_argument(
        "--wait",
        type=float,
        default=0.0,
        metavar="SECONDS",
        help="retry until PostgreSQL accepts connections for up to this many seconds",
    )
    parser.add_argument(
        "--interval",
        type=float,
        default=0.5,
        metavar="SECONDS",
        help="delay between retries (default: 0.5)",
    )
    parser.add_argument(
        "--require-schema",
        action="store_true",
        help="exit non-zero unless all six tables and an Alembic revision exist",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    engine: Engine | None = None
    try:
        engine = get_engine()
        health = wait_for_database(engine, args.wait, args.interval)
    except (SQLAlchemyError, OSError) as exc:
        print(
            f"Database not ready: {type(exc).__name__}. "
            "Check that PostgreSQL is running and the connection settings are valid.",
            file=sys.stderr,
        )
        return 1
    finally:
        dispose_engine()

    print(
        f"Database ready: {health.database} "
        f"(PostgreSQL {health.server_version})"
    )
    print(
        f"Schema: {len(health.tables_present)}/{len(REQUIRED_TABLES)} tables present; "
        f"Alembic revision: {health.alembic_revision or 'none'}"
    )

    if not health.schema_ready:
        detail = []
        if health.tables_missing:
            detail.append(f"missing tables: {', '.join(health.tables_missing)}")
        if health.alembic_revision is None:
            detail.append("no Alembic revision recorded")
        print(
            "Schema warning: " + "; ".join(detail) + ". Run `alembic upgrade head`."
        )

    if args.require_schema and not health.schema_ready:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
