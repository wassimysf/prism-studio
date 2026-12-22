"""The command line, run as real processes."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from prism_studio import __version__
from prism_studio.audit.worker import Worker
from prism_studio.core.state import State
from tests.api.conftest import KEY, make_settings


def run(folder: Path, *arguments: str, **env: str) -> subprocess.CompletedProcess[str]:
    environment = os.environ | {"PRISM_DATA_DIR": str(folder), "PRISM_SECRET_KEY": KEY} | env
    if url := os.environ.get("PRISM_TEST_DATABASE_URL"):
        environment["PRISM_DATABASE_URL"] = url
    return subprocess.run(
        [sys.executable, "-m", "prism_studio", *arguments], cwd=folder, env=environment,
        capture_output=True, text=True, timeout=60, check=False,
    )  # fmt: skip


def test_version_and_key(tmp_path: Path) -> None:
    assert run(tmp_path, "--version").stdout.strip() == __version__
    first, second = run(tmp_path, "generate-key").stdout, run(tmp_path, "generate-key").stdout
    assert len(first.strip()) >= 32
    assert first != second


def test_migrate_and_create_admin(tmp_path: Path) -> None:
    assert run(tmp_path, "migrate").returncode == 0
    made = run(tmp_path, "create-admin", "boss@example.org", PRISM_NEW_PASSWORD="a long enough password")
    assert "Created administrator boss@example.org" in made.stdout
    again = run(tmp_path, "create-admin", "boss@example.org", PRISM_NEW_PASSWORD="a long enough password")
    assert again.returncode == 1
    assert "already exists" in again.stderr


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        (
            {"PRISM_ENVIRONMENT": "production", "PRISM_AUTH_MODE": "password", "PRISM_SECRET_KEY": ""},
            "PRISM_SECRET_KEY",
        ),
        ({"PRISM_HOST": "0.0.0.0"}, "PRISM_AUTH_MODE=none only works on a loopback address"),
        ({"PRISM_PORT": "lots"}, "PRISM_PORT"),
    ],
)
def test_a_wrong_configuration_is_explained_without_a_traceback(
    tmp_path: Path, env: dict[str, str], expected: str
) -> None:
    result = run(tmp_path, "serve", **env)
    assert result.returncode == 2
    assert expected in result.stderr
    assert "Traceback" not in result.stderr


def test_a_worker_drains_and_stops_cleanly(tmp_path: Path) -> None:
    state = State.build(make_settings(tmp_path))
    state.db.migrate()
    runner = Worker(state, 2)
    runner.start()
    runner.wake()
    runner.stop(timeout=10)
    assert not any(thread.is_alive() for thread in runner._threads)
    state.close()
