"""Real-HTTP acceptance tests for Stage 6A health endpoints."""

from __future__ import annotations

from tests.fixtures.stage5 import (
    ACCEPTANCE_ADMIN_KEY,
    ACCEPTANCE_HMAC_SECRET,
    LiveServer,
    get_openapi,
    http_request,
)


def test_health_endpoints_over_real_http(acceptance_live_server: LiveServer) -> None:
    server = acceptance_live_server

    live = http_request(server.base_url, "GET", "/health/live")
    ready = http_request(server.base_url, "GET", "/health/ready")

    assert live.status == 200
    assert live.json() == {"status": "alive"}
    assert live.headers.get("x-request-id")
    assert ready.status == 200
    assert ready.json() == {"status": "ready", "database": "available"}
    assert ready.headers.get("x-request-id")
    assert ACCEPTANCE_HMAC_SECRET not in ready.text
    assert ACCEPTANCE_ADMIN_KEY not in ready.text

    schema = get_openapi(server).json()
    assert {"/health/live", "/health/ready"} <= set(schema["paths"])
    assert "get" in schema["paths"]["/health/live"]
    assert "get" in schema["paths"]["/health/ready"]
