"""Shared pytest fixtures backed by a disposable real PostgreSQL database."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings
from tests.fixtures.database import (
    DisposableDatabase,
    create_disposable_database,
    drop_disposable_database,
    upgrade_database,
)

ALL_TABLES_TRUNCATE = (
    "TRUNCATE TABLE ingestion_events, document_revisions, documents, "
    "api_credentials, identities, companies RESTART IDENTITY CASCADE"
)


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Tag tests by suite directory so ``-m integration``/``-m concurrency`` work."""

    for item in items:
        path_parts = item.path.parts
        if "acceptance" in path_parts:
            item.add_marker(pytest.mark.acceptance)
        elif "concurrency" in path_parts:
            item.add_marker(pytest.mark.concurrency)
        elif "integration" in path_parts:
            item.add_marker(pytest.mark.integration)


@pytest.fixture(scope="session")
def base_database_url() -> str:
    """Server/credential URL from shared settings; used only for admin actions."""

    return get_settings().sqlalchemy_database_url


@pytest.fixture(scope="session")
def test_database(base_database_url: str) -> Iterator[DisposableDatabase]:
    """Create a fresh disposable database, migrate it, and drop it afterwards."""

    database = create_disposable_database(base_database_url)
    try:
        upgrade_database(database.url, "head")
        yield database
    finally:
        drop_disposable_database(base_database_url, database)


@pytest.fixture(scope="session")
def db_engine(test_database: DisposableDatabase) -> Iterator[Engine]:
    engine = create_engine(
        test_database.url,
        pool_pre_ping=True,
        isolation_level="READ COMMITTED",
    )
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture(scope="session")
def session_factory(db_engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(
        bind=db_engine,
        autoflush=False,
        expire_on_commit=False,
        class_=Session,
    )


@pytest.fixture
def db_conn(db_engine: Engine) -> Iterator[Connection]:
    """A connection inside an outer transaction that is always rolled back."""

    with db_engine.connect() as connection:
        transaction = connection.begin()
        try:
            yield connection
        finally:
            transaction.rollback()


@pytest.fixture
def committed_engine(db_engine: Engine) -> Iterator[Engine]:
    """Engine with committed-write tests; tables are truncated before and after."""

    with db_engine.begin() as connection:
        connection.execute(text(ALL_TABLES_TRUNCATE))
    try:
        yield db_engine
    finally:
        with db_engine.begin() as connection:
            connection.execute(text(ALL_TABLES_TRUNCATE))
