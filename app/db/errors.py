"""Classification of expected database availability failures.

Only connectivity, connection-loss, and database capacity errors should be
reported as service unavailability. SQL, constraint, and programming errors
must remain ordinary failures so they are not hidden behind HTTP 503.
"""

from __future__ import annotations

from sqlalchemy.exc import (
    DBAPIError,
    DisconnectionError,
    InterfaceError,
    OperationalError,
    TimeoutError as SQLAlchemyTimeoutError,
)

SERVICE_UNAVAILABLE_DETAIL = "Service temporarily unavailable."

_CONNECTION_SQLSTATE_PREFIXES = ("08",)
_UNAVAILABLE_SQLSTATES = frozenset(
    {
        "57P01",  # admin_shutdown
        "57P02",  # crash_shutdown
        "57P03",  # cannot_connect_now
        "57P04",  # database_dropped
        "57P05",  # idle_session_timeout
        "53300",  # too_many_connections
        "53400",  # configuration_limit_exceeded
    }
)
_NO_SQLSTATE_CONNECTION_ERROR_NAMES = frozenset(
    {
        "ConnectionTimeout",
        "OperationalError",
        "InterfaceError",
    }
)


def is_database_unavailable_error(exc: BaseException) -> bool:
    """Return ``True`` only for expected database availability failures.

    The classifier inspects exception types and SQLSTATE codes, never raw
    exception text, so it is safe to use without logging sensitive connection
    details. Authentication failures and ordinary SQL/constraint errors return
    ``False``.
    """

    if isinstance(exc, (DisconnectionError, SQLAlchemyTimeoutError)):
        return True
    if not isinstance(exc, DBAPIError):
        return False
    if bool(getattr(exc, "connection_invalidated", False)):
        return True

    orig = getattr(exc, "orig", None)
    if orig is None:
        return isinstance(exc, OperationalError)

    sqlstate = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
    if sqlstate is not None:
        state = str(sqlstate).upper()
        return state.startswith(_CONNECTION_SQLSTATE_PREFIXES) or (
            state in _UNAVAILABLE_SQLSTATES
        )

    if isinstance(orig, (ConnectionError, TimeoutError, OSError)):
        return True
    if isinstance(exc, (OperationalError, InterfaceError)):
        return type(orig).__name__ in _NO_SQLSTATE_CONNECTION_ERROR_NAMES
    return False
