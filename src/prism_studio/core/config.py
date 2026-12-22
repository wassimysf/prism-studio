"""Application settings. Every value can be set with a ``PRISM_`` environment variable."""

from __future__ import annotations

import ipaddress
import os
import secrets
from functools import cached_property
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

AuthMode = Literal["none", "password", "proxy"]
Role = Literal["viewer", "analyst", "admin"]
CommaList = Annotated[list[str], NoDecode]

LOOPBACK_NAMES = {"localhost", "127.0.0.1", "::1"}


class ConfigurationError(RuntimeError):
    """The settings are unsafe or contradictory; the server refuses to start."""


def is_loopback_host(host: str) -> bool:
    if host.lower() in LOOPBACK_NAMES:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PRISM_", env_file=".env", extra="ignore")

    environment: Literal["development", "production"] = "development"

    # Web server
    host: str = "127.0.0.1"
    port: int = Field(default=8765, ge=1, le=65535)
    public_url: str = ""
    allowed_hosts: CommaList = Field(default_factory=lambda: ["localhost", "127.0.0.1"])
    forwarded_allow_ips: str = "127.0.0.1"
    api_docs_enabled: bool = True

    # Storage
    data_dir: Path = Path("data")
    database_url: str = ""
    auto_migrate: bool = True

    # Secrets and sign-in
    secret_key: SecretStr = SecretStr("")
    auth_mode: AuthMode = "none"
    session_hours: int = Field(default=12, ge=1, le=720)
    bootstrap_admin_email: str = ""
    bootstrap_admin_password: SecretStr = SecretStr("")
    proxy_user_header: str = "X-Forwarded-Email"
    proxy_secret_header: str = "X-Prism-Proxy-Secret"  # noqa: S105 - header name, not a secret
    proxy_shared_secret: SecretStr = SecretStr("")
    proxy_default_role: Role = "viewer"
    proxy_admins: CommaList = Field(default_factory=list)

    # Limits
    max_upload_mb: int = Field(default=25, ge=1, le=500)
    max_project_files: int = Field(default=200, ge=1, le=5000)
    max_table_rows: int = Field(default=1_000_000, ge=1000)

    # Audit workers
    worker_threads: int = Field(default=2, ge=0, le=32)
    max_queued_audits: int = Field(default=100, ge=1)
    job_lease_seconds: int = Field(default=60, ge=10)

    # Outbound requests (model providers and data sources)
    outbound_allow_private: bool | None = None
    outbound_allowed_hosts: CommaList = Field(default_factory=list)
    outbound_proxy: str = ""
    outbound_ca_bundle: str = ""
    outbound_timeout_seconds: float = Field(default=90, gt=0, le=900)
    model_features_enabled: bool = True

    # Operations
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    log_format: Literal["text", "json"] = "text"
    metrics_token: SecretStr = SecretStr("")

    @field_validator("allowed_hosts", "proxy_admins", "outbound_allowed_hosts", mode="before")
    @classmethod
    def _split_commas(cls, value: object) -> object:
        if isinstance(value, str):
            return [part.strip().lower() for part in value.split(",") if part.strip()]
        return value

    @field_validator("data_dir")
    @classmethod
    def _absolute(cls, value: Path) -> Path:
        return value.expanduser().resolve()

    @field_validator("public_url")
    @classmethod
    def _public_url(cls, value: str) -> str:
        value = value.strip().rstrip("/")
        if value and urlsplit(value).scheme not in {"http", "https"}:
            raise ValueError("PRISM_PUBLIC_URL must start with http:// or https://")
        return value

    @model_validator(mode="after")
    def _check_combinations(self) -> Settings:
        if self.auth_mode == "none":
            if self.is_production:
                raise ValueError("PRISM_AUTH_MODE=none is not allowed when PRISM_ENVIRONMENT=production")
            if not is_loopback_host(self.host):
                raise ValueError(
                    "PRISM_AUTH_MODE=none only works on a loopback address. "
                    "Set PRISM_AUTH_MODE=password (or proxy) before listening on the network."
                )
        if self.auth_mode == "proxy" and len(self.proxy_shared_secret.get_secret_value()) < 24:
            raise ValueError("PRISM_AUTH_MODE=proxy needs PRISM_PROXY_SHARED_SECRET (24+ characters)")
        key = self.secret_key.get_secret_value()
        if self.is_production and len(key) < 32:
            raise ValueError("PRISM_SECRET_KEY (32+ characters) is required in production")
        if key and len(key) < 32:
            raise ValueError("PRISM_SECRET_KEY must have at least 32 characters")
        return self

    @property
    def is_production(self) -> bool:
        return self.environment == "production"

    @cached_property
    def effective_database_url(self) -> str:
        if not self.database_url:
            return f"sqlite:///{self.data_dir / 'prism.db'}"
        url = self.database_url
        for scheme in ("postgres://", "postgresql://"):  # accept the forms hosting platforms hand out
            if url.startswith(scheme):
                return "postgresql+psycopg://" + url[len(scheme) :]
        return url

    @property
    def is_sqlite(self) -> bool:
        return self.effective_database_url.startswith("sqlite")

    @property
    def allow_private_outbound(self) -> bool:
        """Private-network targets are allowed by default only for local development."""
        if self.outbound_allow_private is None:
            return not self.is_production
        return self.outbound_allow_private

    @property
    def secure_cookies(self) -> bool:
        return self.public_url.startswith("https://") or (self.is_production and not self.public_url)

    @property
    def accepted_hosts(self) -> set[str]:
        hosts = set(self.allowed_hosts)
        if self.public_url:
            hosts.add((urlsplit(self.public_url).hostname or "").lower())
        return hosts

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024

    @cached_property
    def signing_key(self) -> str:
        """The configured key, or in development a random one kept in the data folder."""
        configured = self.secret_key.get_secret_value()
        if configured:
            return configured
        path = self.data_dir / "secret.key"
        if path.is_file():
            return path.read_text(encoding="ascii").strip()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        key = secrets.token_urlsafe(48)
        try:
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:  # another process created it first
            return path.read_text(encoding="ascii").strip()
        with os.fdopen(descriptor, "w", encoding="ascii") as handle:
            handle.write(key)
        return key
