"""Disposable test-database and Alembic helpers.

Only databases whose names match ``synq_test_<12 lowercase hex chars>`` can be
created or dropped by these helpers. The development database is never touched.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

PROJECT_ROOT = Path(__file__).resolve().parents[2]
TEST_DB_NAME_RE = re.compile(r"^synq_test_[0-9a-f]{12}$")


@dataclass(frozen=True, slots=True)
class DisposableDatabase:
    name: str
    url: str


def _safe_test_db_name(name: str) -> str:
    if not TEST_DB_NAME_RE.fullmatch(name):
        raise RuntimeError(
            f"Refusing to operate on non-test database name: {name!r}. "
            "Disposable test databases must match synq_test_<12 hex chars>."
        )
    return name


def _admin_database_url(base_url: str) -> str:
    url = make_url(base_url)
    if url.get_backend_name() != "postgresql" or url.get_driver_name() != "psycopg":
        raise RuntimeError("Tests require a postgresql+psycopg DATABASE_URL.")
    return url.set(database="postgres").render_as_string(hide_password=False)


def create_disposable_database(base_url: str) -> DisposableDatabase:
    """Create a uniquely named disposable database on the configured server."""

    name = _safe_test_db_name(f"synq_test_{uuid.uuid4().hex[:12]}")
    admin_engine = create_engine(
        _admin_database_url(base_url),
        isolation_level="AUTOCOMMIT",
        pool_pre_ping=True,
    )
    try:
        with admin_engine.connect() as connection:
            connection.execute(text(f'CREATE DATABASE "{name}"'))
    finally:
        admin_engine.dispose()

    url = make_url(base_url).set(database=name).render_as_string(hide_password=False)
    return DisposableDatabase(name=name, url=url)


def drop_disposable_database(base_url: str, database: DisposableDatabase) -> None:
    """Force-drop a disposable test database created by this helper."""

    name = _safe_test_db_name(database.name)
    admin_engine = create_engine(
        _admin_database_url(base_url),
        isolation_level="AUTOCOMMIT",
        pool_pre_ping=True,
    )
    try:
        with admin_engine.connect() as connection:
            connection.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
    finally:
        admin_engine.dispose()


def alembic_config(database_url: str) -> Config:
    config = Config(str(PROJECT_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(PROJECT_ROOT / "migrations"))
    config.attributes["database_url"] = database_url
    return config


def upgrade_database(database_url: str, revision: str = "head") -> None:
    command.upgrade(alembic_config(database_url), revision)


def downgrade_database(database_url: str, revision: str) -> None:
    command.downgrade(alembic_config(database_url), revision)
