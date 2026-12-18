"""CORS configuration and middleware behavior unit tests."""

from __future__ import annotations

from typing import Any

import app.main as main_module
from app.core.config import Settings
from fastapi.testclient import TestClient


def make_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "database_url": None,
        "postgres_password": "unit-password",
        "credential_hmac_secret": None,
        "platform_admin_api_key": None,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)  # type: ignore[arg-type]


def _build_app(monkeypatch: Any, **settings_overrides: Any) -> Any:
    settings = make_settings(**settings_overrides)
    monkeypatch.setattr(main_module, "get_settings", lambda: settings)
    return main_module.create_app()


def test_cors_origins_parsing_is_trimmed_and_deduplicated() -> None:
    assert make_settings().cors_origins == ()
    assert make_settings(cors_allowed_origins="  ").cors_origins == ()
    assert make_settings(
        cors_allowed_origins=(
            " https://preview.lovable.app , https://synq.example.com/ ,"
            " https://preview.lovable.app ,"
        )
    ).cors_origins == ("https://preview.lovable.app", "https://synq.example.com")
    assert make_settings(cors_allowed_origins="*").cors_origins == ("*",)


def test_cors_is_disabled_when_allowlist_is_empty(monkeypatch: Any) -> None:
    application = _build_app(monkeypatch)
    with TestClient(application) as client:
        response = client.get(
            "/health/live", headers={"Origin": "https://preview.lovable.app"}
        )
    assert response.status_code == 200
    assert "access-control-allow-origin" not in response.headers
    assert "x-request-id" in response.headers


def test_cors_preflight_and_actual_request_for_allowed_origin(
    monkeypatch: Any,
) -> None:
    application = _build_app(
        monkeypatch,
        cors_allowed_origins="https://preview.lovable.app, https://synq.example.com",
    )
    with TestClient(application) as client:
        preflight = client.options(
            "/answers",
            headers={
                "Origin": "https://preview.lovable.app",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "authorization,content-type",
            },
        )
        actual = client.get(
            "/health/live", headers={"Origin": "https://synq.example.com"}
        )
        disallowed = client.options(
            "/answers",
            headers={
                "Origin": "https://evil.example",
                "Access-Control-Request-Method": "POST",
            },
        )
    assert preflight.status_code == 200
    assert (
        preflight.headers["access-control-allow-origin"]
        == "https://preview.lovable.app"
    )
    assert "POST" in preflight.headers["access-control-allow-methods"]
    allowed_headers = preflight.headers["access-control-allow-headers"].lower()
    assert "authorization" in allowed_headers
    assert "content-type" in allowed_headers
    assert "access-control-allow-credentials" not in preflight.headers
    assert "x-request-id" in preflight.headers

    assert actual.status_code == 200
    assert (
        actual.headers["access-control-allow-origin"] == "https://synq.example.com"
    )
    assert actual.headers.get("access-control-expose-headers") == "X-Request-ID"

    assert disallowed.status_code == 400
    assert "access-control-allow-origin" not in disallowed.headers


def test_cors_wildcard_allows_any_origin_without_credentials(
    monkeypatch: Any,
) -> None:
    application = _build_app(monkeypatch, cors_allowed_origins="*")
    with TestClient(application) as client:
        response = client.get(
            "/health/live", headers={"Origin": "https://anything.lovable.app"}
        )
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "*"
    assert "access-control-allow-credentials" not in response.headers
