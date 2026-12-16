"""Declarative base and shared ORM validation hook."""

from __future__ import annotations

from typing import Any

from sqlalchemy import MetaData, event
from sqlalchemy.orm import DeclarativeBase, Session

NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    # CHECK constraints are given full names in the models; do not double-prefix them.
    "ck": "%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    """Base class for all six Stage 1 tables."""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)


@event.listens_for(Session, "before_flush")
def _validate_pending_models(
    session: Session,
    flush_context: Any,
    instances: Any,
) -> None:
    """Run model-level validation before SQL is emitted.

    PostgreSQL CHECK constraints remain the final authority. These validators
    provide fast, clear feedback for ORM writes and are covered by unit tests.
    Core SQL statements bypass this hook and are used to test the DB constraints.
    """

    del flush_context, instances
    for obj in tuple(session.new) + tuple(session.dirty):
        validator = getattr(obj, "validate", None)
        if callable(validator):
            validator()
