from __future__ import annotations

import os
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from prism_studio.app import create_app
from prism_studio.core.config import Settings

HOST = "http://localhost"
ADMIN = {"email": "admin@example.org", "password": "correct horse battery"}
KEY = "test-signing-key-that-is-long-enough-000"


def make_settings(tmp_path: Path, **overrides: Any) -> Settings:
    values: dict[str, Any] = {"data_dir": tmp_path, "secret_key": KEY, **overrides}
    if url := os.environ.get("PRISM_TEST_DATABASE_URL"):  # the same tests also run on PostgreSQL
        values["database_url"] = url
    return Settings(_env_file=None, **values)


@pytest.fixture(autouse=True)
def _clean_shared_database() -> None:
    if url := os.environ.get("PRISM_TEST_DATABASE_URL"):
        engine = create_engine(url.replace("postgresql://", "postgresql+psycopg://"), isolation_level="AUTOCOMMIT")
        with engine.connect() as connection:
            connection.execute(text("DROP SCHEMA public CASCADE"))
            connection.execute(text("CREATE SCHEMA public"))
        engine.dispose()


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    """A local server with sign-in turned off."""
    with TestClient(create_app(make_settings(tmp_path)), base_url=HOST) as running:
        yield running


@pytest.fixture
def secured(tmp_path: Path) -> Iterator[TestClient]:
    """A server with password sign-in, before anyone has signed in."""
    settings = make_settings(
        tmp_path, auth_mode="password", bootstrap_admin_email=ADMIN["email"],
        bootstrap_admin_password=ADMIN["password"],
    )  # fmt: skip
    with TestClient(create_app(settings), base_url=HOST) as running:
        yield running


@pytest.fixture
def admin(secured: TestClient) -> TestClient:
    reply = secured.post("/api/v1/session", json=ADMIN)
    assert reply.status_code == 200, reply.text
    return secured


@pytest.fixture
def project(client: TestClient) -> str:
    return client.post("/api/v1/projects", json={"title": "Validation study"}).json()["id"]


def upload(client: TestClient, project: str, name: str, content: str | bytes) -> Any:
    data = content if isinstance(content, bytes) else content.encode()
    return client.post(f"/api/v1/projects/{project}/files", files={"file": (name, data)})


def finished(client: TestClient, audit_id: str, wait: float = 20) -> dict[str, Any]:
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        audit = client.get(f"/api/v1/audits/{audit_id}").json()
        if audit["status"] not in {"queued", "running"}:
            return audit
        time.sleep(0.03)
    raise AssertionError(f"audit still {audit['status']}")


@pytest.fixture
def run_audit(client: TestClient) -> Callable[..., dict[str, Any]]:
    def run(project: str, **body: Any) -> dict[str, Any]:
        started = client.post(f"/api/v1/projects/{project}/audits", json=body)
        assert started.status_code == 202, started.text
        return finished(client, started.json()["id"])

    return run
