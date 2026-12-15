"""Database connectivity and isolation tests."""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.engine import Connection, make_url


def test_select_one_works_through_sqlalchemy_psycopg(db_conn: Connection) -> None:
    assert db_conn.execute(text("SELECT 1")).scalar_one() == 1


def test_engine_uses_read_committed_isolation(db_conn: Connection) -> None:
    assert db_conn.get_isolation_level() == "READ COMMITTED"


def test_tests_run_on_a_disposable_database_not_the_development_database(
    db_conn: Connection,
    test_database: object,
    base_database_url: str,
) -> None:
    current = db_conn.execute(text("SELECT current_database()")).scalar_one()
    assert current == test_database.name  # type: ignore[attr-defined]
    assert current.startswith("synq_test_")
    assert current != make_url(base_database_url).database


def test_server_is_postgresql_13_or_newer(db_conn: Connection) -> None:
    version_text = db_conn.execute(text("SELECT version()")).scalar_one()
    version_num = int(
        db_conn.execute(text("SELECT current_setting('server_version_num')")).scalar_one()
    )
    assert version_text.startswith("PostgreSQL ")
    # gen_random_uuid() is built in starting with PostgreSQL 13.
    assert version_num >= 130000
