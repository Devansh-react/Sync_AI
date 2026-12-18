"""Unit tests for Stage 6A database-failure classification."""

from __future__ import annotations

from psycopg import errors as psycopg_errors
from sqlalchemy.exc import (
    DisconnectionError,
    IntegrityError,
    InterfaceError,
    OperationalError,
    ProgrammingError,
    SQLAlchemyError,
    TimeoutError as SQLAlchemyTimeoutError,
)

from app.db.errors import is_database_unavailable_error


class _FakeOrig(Exception):
    """Minimal driver exception carrying only a SQLSTATE for classification."""

    def __init__(self, message: str, sqlstate: str | None = None) -> None:
        super().__init__(message)
        self.sqlstate = sqlstate


def _operational(message: str, sqlstate: str | None = None) -> OperationalError:
    return OperationalError(
        "SELECT 1",
        {},
        _FakeOrig(message, sqlstate),
    )


def test_connection_and_capacity_errors_are_classified_unavailable() -> None:
    assert is_database_unavailable_error(_operational("connection failed", "08006"))
    assert is_database_unavailable_error(_operational("connection failed", "57P03"))
    assert is_database_unavailable_error(_operational("too many clients", "53300"))
    assert is_database_unavailable_error(
        OperationalError("SELECT 1", {}, ConnectionRefusedError("refused"))
    )
    assert is_database_unavailable_error(
        OperationalError(
            "SELECT 1",
            {},
            psycopg_errors.ConnectionTimeout("connection timeout"),
        )
    )
    assert is_database_unavailable_error(
        InterfaceError(
            "SELECT 1",
            {},
            psycopg_errors.InterfaceError("connection already closed"),
        )
    )
    assert is_database_unavailable_error(DisconnectionError("connection invalidated"))
    assert is_database_unavailable_error(SQLAlchemyTimeoutError("pool exhausted"))


def test_ordinary_database_and_programming_errors_are_not_unavailable() -> None:
    assert not is_database_unavailable_error(
        SQLAlchemyError("SELECT secret FROM somewhere")
    )
    assert not is_database_unavailable_error(
        _operational("canceling statement due to statement timeout", "57014")
    )
    assert not is_database_unavailable_error(
        ProgrammingError(
            "SELECT broken",
            {},
            _FakeOrig("syntax error", "42601"),
        )
    )
    assert not is_database_unavailable_error(
        IntegrityError(
            "INSERT duplicate",
            {},
            _FakeOrig("duplicate key", "23505"),
        )
    )
    assert not is_database_unavailable_error(
        InterfaceError(
            "SELECT broken",
            {},
            _FakeOrig("protocol misuse", "42601"),
        )
    )
    assert not is_database_unavailable_error(InterfaceError("SELECT 1", {}, None))


def test_non_database_errors_are_not_classified_unavailable() -> None:
    assert not is_database_unavailable_error(RuntimeError("unexpected"))
    assert not is_database_unavailable_error(ValueError("bad input"))
    assert not is_database_unavailable_error(ConnectionRefusedError("not wrapped"))
