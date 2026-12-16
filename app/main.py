"""Synq AI application entrypoint placeholder.

Stage 1 intentionally ships no HTTP endpoints, authentication middleware, or
business logic. Later stages will expose ``POST /events`` and ``POST /answers``
using the database foundation in ``app.db``.
"""

from app.core.config import get_settings


def main() -> str:
    """Return the configured application name without opening any connections."""

    return get_settings().app_name


if __name__ == "__main__":
    print(main())
