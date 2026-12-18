"""Docker build/startup/healthcheck verification for Stage 6A."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path
from uuid import uuid4

import pytest

from tests.fixtures.stage5 import http_request

PROJECT_ROOT = Path(__file__).resolve().parents[2]
IMAGE_TAG = "synq-fde-app:stage6a-test"
CONTAINER_PORT = 8123
DOCKER_PASSWORD = "stage6a-docker-db-password-never-log"
DOCKER_USER = "stage6a_docker_user"
DOCKER_DB_NAME = "stage6a_docker_db"
DOCKER_HMAC_SECRET = "stage6a-docker-hmac-secret-0123456789abcdef"
DOCKER_ADMIN_KEY = "stage6a-docker-platform-admin-key-0123456789abcdef"


def _docker(
    *args: str,
    timeout: float = 120,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", *args],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def _free_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _write_env_file() -> str:
    database_url = (
        f"postgresql+psycopg://{DOCKER_USER}:{DOCKER_PASSWORD}"
        f"@127.0.0.1:1/{DOCKER_DB_NAME}"
    )
    values = {
        "APP_ENV": "staging",
        "DATABASE_URL": database_url,
        "CREDENTIAL_HMAC_SECRET": DOCKER_HMAC_SECRET,
        "PLATFORM_ADMIN_API_KEY": DOCKER_ADMIN_KEY,
        "CREDENTIAL_ALLOW_NON_EXPIRING": "false",
        "CREDENTIAL_LAST_USED_UPDATE_INTERVAL_SECONDS": "0",
    }
    handle = tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        suffix=".env",
        prefix="synq_stage6a_",
        delete=False,
    )
    try:
        for key, value in values.items():
            handle.write(f"{key}={value}\n")
    finally:
        handle.close()
    return handle.name


def _redact(text: str) -> str:
    redacted = text
    for secret in (
        DOCKER_PASSWORD,
        DOCKER_HMAC_SECRET,
        DOCKER_ADMIN_KEY,
        f"postgresql+psycopg://{DOCKER_USER}:{DOCKER_PASSWORD}",
        DOCKER_USER,
        DOCKER_DB_NAME,
    ):
        redacted = redacted.replace(secret, "<redacted>")
    return redacted


@pytest.fixture(scope="module")
def built_image() -> Iterator[str]:
    build = _docker("build", "-t", IMAGE_TAG, ".", timeout=600)
    assert build.returncode == 0, (
        "docker build failed:\n" + _redact((build.stdout + build.stderr)[-4000:])
    )
    try:
        yield IMAGE_TAG
    finally:
        _docker("image", "rm", "-f", IMAGE_TAG, timeout=60)


def test_image_default_starts_uvicorn_nonroot_and_serves_http_health(
    built_image: str,
) -> None:
    env_file = _write_env_file()
    container_name = f"synq-stage6a-docker-{uuid4().hex[:8]}"
    host_port = _free_loopback_port()
    base_url = f"http://127.0.0.1:{host_port}"
    api_key = f"synq_{uuid4()}.{'A' * 43}"
    started = False
    try:
        inspect_image = _docker(
            "image",
            "inspect",
            "--format",
            "{{.Config.User}}|{{json .Config.Env}}|{{json .Config.Cmd}}",
            built_image,
            timeout=60,
        )
        assert inspect_image.returncode == 0
        image_user, image_env_json, image_cmd_json = inspect_image.stdout.strip().split(
            "|", 2
        )
        image_env = image_env_json
        image_cmd = " ".join(json.loads(image_cmd_json))
        assert image_user == "synq"
        assert "PORT=8000" in image_env
        assert "uvicorn app.main:app" in image_cmd
        assert "--host 0.0.0.0" in image_cmd
        assert "--port" in image_cmd
        assert "8000" in image_cmd
        assert "scripts.db_healthcheck" not in image_cmd

        start = _docker(
            "run",
            "-d",
            "--name",
            container_name,
            "--env-file",
            env_file,
            "-e",
            f"PORT={CONTAINER_PORT}",
            "-p",
            f"127.0.0.1:{host_port}:{CONTAINER_PORT}",
            built_image,
            timeout=120,
        )
        assert start.returncode == 0, _redact(start.stderr[-2000:])
        started = True

        deadline = time.monotonic() + 40.0
        live = None
        while time.monotonic() < deadline:
            running = _docker(
                "inspect",
                "--format",
                "{{.State.Running}}",
                container_name,
                timeout=30,
            )
            if running.returncode != 0 or running.stdout.strip() != "true":
                logs = _docker("logs", container_name, timeout=30)
                raise AssertionError(
                    "container exited before serving:\n"
                    + _redact((logs.stdout + logs.stderr)[-2000:])
                )
            try:
                live = http_request(
                    base_url,
                    "GET",
                    "/health/live",
                    timeout=2.0,
                )
                if live.status == 200:
                    break
            except OSError:
                time.sleep(0.25)
        assert live is not None and live.status == 200, "liveness did not become ready"
        assert live.json() == {"status": "alive"}
        assert live.headers.get("x-request-id")

        ready = http_request(base_url, "GET", "/health/ready", timeout=15.0)
        answers_infrastructure = http_request(
            base_url,
            "POST",
            "/answers",
            headers={"Authorization": f"Bearer {api_key}"},
            json_body={
                "supplier": "Docker Outage Supplier",
                "question": "What are the payment terms?",
            },
            timeout=15.0,
        )
        answers_auth_failure = http_request(
            base_url,
            "POST",
            "/answers",
            json_body={
                "supplier": "Docker Outage Supplier",
                "question": "What are the payment terms?",
            },
            timeout=15.0,
        )
        events_outage = http_request(
            base_url,
            "POST",
            "/events",
            headers={"Authorization": f"Bearer {api_key}"},
            json_body={
                "event_id": "evt-docker-outage",
                "document_id": "doc-docker-outage",
                "revision": 1,
                "operation": "upsert",
                "supplier": "Docker Outage Supplier",
                "visibility": "operations",
                "excerpt": "Payment terms: net 30 days.",
            },
            timeout=15.0,
        )
        admin_outage = http_request(
            base_url,
            "POST",
            "/admin/companies",
            headers={"X-Platform-Admin-Key": DOCKER_ADMIN_KEY},
            json_body={"name": "Docker Outage Co", "slug": "docker-outage-co"},
            timeout=15.0,
        )

        assert ready.status == 503
        assert ready.json() == {
            "status": "not_ready",
            "database": "unavailable",
        }
        for response in (answers_infrastructure, events_outage, admin_outage):
            assert response.status == 503
            assert response.json() == {
                "detail": "Service temporarily unavailable."
            }
            assert response.headers.get("x-request-id")
            assert "Traceback" not in response.text
            assert "OperationalError" not in response.text
        assert answers_auth_failure.status == 401
        assert answers_auth_failure.json() == {
            "detail": "Authentication failed."
        }

        combined_responses = (
            ready.text
            + answers_infrastructure.text
            + answers_auth_failure.text
            + events_outage.text
            + admin_outage.text
        )
        for forbidden in (
            DOCKER_PASSWORD,
            DOCKER_HMAC_SECRET,
            DOCKER_ADMIN_KEY,
            api_key,
            DOCKER_USER,
            DOCKER_DB_NAME,
            "postgresql+psycopg://",
            "127.0.0.1:1",
            "Docker Outage Supplier",
            "Traceback",
        ):
            assert forbidden not in combined_responses

        identity = _docker(
            "exec", container_name, "id", "-u", timeout=30
        )
        assert identity.returncode == 0
        assert identity.stdout.strip() == "10001"
        user_name = _docker(
            "exec", container_name, "id", "-un", timeout=30
        )
        assert user_name.returncode == 0
        assert user_name.stdout.strip() == "synq"

        logs = _docker("logs", container_name, timeout=30)
        log_text = logs.stdout + logs.stderr
        assert "Uvicorn running on http://0.0.0.0:8123" in log_text
        assert "Application startup complete." in log_text
        assert "database_failure category=database_unavailable" in log_text
        assert "category=readiness_database_unavailable" in log_text
        for forbidden in (
            DOCKER_PASSWORD,
            DOCKER_HMAC_SECRET,
            DOCKER_ADMIN_KEY,
            api_key,
            DOCKER_USER,
            DOCKER_DB_NAME,
            "postgresql+psycopg://",
            "127.0.0.1:1",
            "Docker Outage Supplier",
            "Authorization",
            "Bearer",
            "Traceback",
        ):
            assert forbidden not in log_text
    finally:
        if started:
            _docker("rm", "-f", container_name, timeout=60)
        try:
            os.unlink(env_file)
        except FileNotFoundError:
            pass


def test_database_healthcheck_runs_separately_and_stays_sanitized(
    built_image: str,
) -> None:
    env_file = _write_env_file()
    try:
        result = _docker(
            "run",
            "--rm",
            "--env-file",
            env_file,
            "--entrypoint",
            "python",
            built_image,
            "-m",
            "scripts.db_healthcheck",
            "--wait",
            "0",
            timeout=60,
        )
        help_result = _docker(
            "run",
            "--rm",
            "--entrypoint",
            "python",
            built_image,
            "-m",
            "scripts.db_healthcheck",
            "--help",
            timeout=60,
        )
    finally:
        try:
            os.unlink(env_file)
        except FileNotFoundError:
            pass

    assert result.returncode == 1
    output = result.stdout + result.stderr
    assert "Database not ready: OperationalError." in output
    assert "Run `alembic upgrade head`" not in output
    for forbidden in (
        DOCKER_PASSWORD,
        DOCKER_USER,
        DOCKER_DB_NAME,
        "postgresql+psycopg://",
        "127.0.0.1:1",
    ):
        assert forbidden not in output

    assert help_result.returncode == 0
    assert "--require-schema" in help_result.stdout
