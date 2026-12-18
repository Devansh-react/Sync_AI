"""Request correlation and safe, controlled error logging helpers."""

from __future__ import annotations

import logging
import uuid

from fastapi import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

REQUEST_ID_HEADER = "X-Request-ID"
_HEADER_BYTES = REQUEST_ID_HEADER.lower().encode("latin-1")


def _safe_log_value(value: object, *, max_length: int = 256) -> str:
    """Keep log fields single-line and bounded without exposing raw error text."""

    rendered = str(value)
    cleaned = "".join(
        character
        if character.isprintable() and not character.isspace()
        else "_"
        for character in rendered
    )
    return cleaned[:max_length] or "-"


class RequestIdMiddleware:
    """Attach a generated correlation ID to each HTTP request and response."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(
        self, scope: Scope, receive: Receive, send: Send
    ) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = uuid.uuid4().hex
        state = scope.setdefault("state", {})
        state["request_id"] = request_id

        async def send_with_request_id(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                headers.append((_HEADER_BYTES, request_id.encode("latin-1")))
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_request_id)


def request_id_for(request: Request) -> str:
    """Return the generated request correlation ID when available."""

    return _safe_log_value(
        getattr(getattr(request, "state", None), "request_id", "-"),
        max_length=64,
    )


def request_log_context(
    request: Request,
    *,
    category: str,
    exc: BaseException,
) -> dict[str, str]:
    """Build structured logging fields without request headers or exception text."""

    method = _safe_log_value(getattr(request, "method", "-"), max_length=16)
    path = _safe_log_value(getattr(getattr(request, "url", None), "path", "-"))
    return {
        "error_category": _safe_log_value(category, max_length=64),
        "error_type": _safe_log_value(type(exc).__name__, max_length=128),
        "http_method": method,
        "http_path": path,
        "request_id": request_id_for(request),
    }


def log_database_failure(
    logger: logging.Logger,
    request: Request,
    exc: BaseException,
    *,
    category: str = "database_unavailable",
) -> None:
    """Log a controlled database failure record without raw exception details."""

    context = request_log_context(request, category=category, exc=exc)
    logger.error(
        "database_failure category=%s exception=%s method=%s path=%s "
        "request_id=%s",
        context["error_category"],
        context["error_type"],
        context["http_method"],
        context["http_path"],
        context["request_id"],
        extra=context,
    )
