from __future__ import annotations

import stat
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from prism_studio.core.config import Settings
from prism_studio.security.secrets import Vault, hash_password, verify_password

KEY = "k" * 40


def build(tmp_path: Path, **values: Any) -> Settings:
    return Settings(data_dir=tmp_path, _env_file=None, **values)


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        ({"host": "0.0.0.0"}, "loopback"),
        ({"environment": "production", "secret_key": KEY}, "not allowed"),
        ({"environment": "production", "auth_mode": "password"}, "PRISM_SECRET_KEY"),
        ({"secret_key": "short"}, "32"),
        ({"auth_mode": "proxy"}, "PRISM_PROXY_SHARED_SECRET"),
        ({"public_url": "prism.example.org"}, "http"),
    ],
)
def test_unsafe_settings_stop_the_server(tmp_path: Path, values: dict[str, Any], expected: str) -> None:
    with pytest.raises(ValidationError, match=expected):
        build(tmp_path, **values)


def test_production_defaults(tmp_path: Path) -> None:
    settings = build(tmp_path, environment="production", auth_mode="password", secret_key=KEY, host="0.0.0.0")
    assert settings.secure_cookies
    assert not settings.allow_private_outbound
    assert build(tmp_path).allow_private_outbound


def test_environment_variables(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PRISM_ALLOWED_HOSTS", "prism.example.org, Other.example.org")
    monkeypatch.setenv("PRISM_PUBLIC_URL", "https://prism.example.org/")
    monkeypatch.setenv("PRISM_DATABASE_URL", "postgres://u:p@db/prism")
    settings = build(tmp_path)
    assert settings.accepted_hosts == {"prism.example.org", "other.example.org"}
    assert settings.effective_database_url == "postgresql+psycopg://u:p@db/prism"
    assert settings.secure_cookies


def test_a_local_key_is_created_once_and_kept_private(tmp_path: Path) -> None:
    first = build(tmp_path).signing_key
    assert build(tmp_path).signing_key == first
    assert stat.S_IMODE((tmp_path / "secret.key").stat().st_mode) == 0o600


def test_passwords_and_vault() -> None:
    stored = hash_password("correct horse battery")
    assert "correct" not in stored
    assert stored != hash_password("correct horse battery")
    assert verify_password("correct horse battery", stored)
    assert not verify_password("wrong", stored)
    assert not verify_password("anything", None)
    vault = Vault(KEY)
    assert vault.open(vault.seal("secret")) == "secret"
    assert vault.seal("secret") != vault.seal("secret")
