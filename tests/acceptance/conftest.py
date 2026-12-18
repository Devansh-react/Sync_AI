"""Session-scoped real Uvicorn + disposable PostgreSQL fixture."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker

from tests.fixtures.database import (
    create_disposable_database,
    drop_disposable_database,
    upgrade_database,
)
from tests.fixtures.stage5 import (
    ACCEPTANCE_ADMIN_KEY,
    ACCEPTANCE_HMAC_SECRET,
    LiveServer,
    get_openapi,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _free_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.fixture(scope="session")
def acceptance_live_server(
    base_database_url: str,
) -> Iterator[LiveServer]:
    """Start the actual FastAPI app in Uvicorn against a disposable database."""

    database = create_disposable_database(base_database_url)
    engine = None
    log_handle = None
    process: subprocess.Popen[bytes] | None = None
    tempdir = tempfile.TemporaryDirectory(prefix="synq_stage5_accept_")
    try:
        upgrade_database(database.url, "head")
        engine = create_engine(
            database.url,
            pool_pre_ping=True,
            isolation_level="READ COMMITTED",
            hide_parameters=True,
        )
        session_factory = sessionmaker(
            bind=engine,
            autoflush=False,
            expire_on_commit=False,
            class_=Session,
        )
        port = _free_loopback_port()
        base_url = f"http://127.0.0.1:{port}"
        log_path = os.path.join(tempdir.name, "uvicorn.log")
        log_handle = open(log_path, "wb")
        env = os.environ.copy()
        env.update(
            {
                "APP_ENV": "staging",
                "DATABASE_URL": database.url,
                "CREDENTIAL_HMAC_SECRET": ACCEPTANCE_HMAC_SECRET,
                "PLATFORM_ADMIN_API_KEY": ACCEPTANCE_ADMIN_KEY,
                "CREDENTIAL_ALLOW_NON_EXPIRING": "false",
                "CREDENTIAL_DEFAULT_TTL_DAYS": "365",
                "CREDENTIAL_LAST_USED_UPDATE_INTERVAL_SECONDS": "0",
                "CREDENTIAL_ROTATION_GRACE_MINUTES": "15",
                "PYTHONUNBUFFERED": "1",
            }
        )
        process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "app.main:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--log-level",
                "warning",
            ],
            cwd=str(PROJECT_ROOT),
            env=env,
            stdout=log_handle,
            stderr=subprocess.STDOUT,
        )
        server = LiveServer(
            base_url=base_url,
            database=database,
            engine=engine,
            session_factory=session_factory,
            process=process,
            log_path=log_path,
            admin_key=ACCEPTANCE_ADMIN_KEY,
            hmac_secret=ACCEPTANCE_HMAC_SECRET,
        )
        deadline = time.monotonic() + 30.0
        last_error: Exception | None = None
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise RuntimeError(
                    f"Uvicorn exited during startup with code {process.returncode}"
                )
            try:
                response = get_openapi(server)
                if response.status == 200:
                    break
            except OSError as exc:
                last_error = exc
            time.sleep(0.1)
        else:
            raise RuntimeError(
                f"Uvicorn did not become ready; last error: {type(last_error).__name__}"
            )
        yield server
    finally:
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=10)
        if log_handle is not None:
            log_handle.close()
        if engine is not None:
            engine.dispose()
        drop_disposable_database(base_database_url, database)
        tempdir.cleanup()


@pytest.fixture(autouse=True)
def _reset_acceptance_database(
    acceptance_live_server: LiveServer,
) -> Iterator[None]:
    """Start every acceptance test with empty domain tables."""

    truncate = (
        "TRUNCATE TABLE ingestion_events, document_revisions, documents, "
        "api_credentials, identities, companies RESTART IDENTITY CASCADE"
    )
    with acceptance_live_server.engine.begin() as connection:
        connection.execute(text(truncate))
    yield
    with acceptance_live_server.engine.begin() as connection:
        connection.execute(text(truncate))
