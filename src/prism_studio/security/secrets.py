"""Password hashing, random tokens and encryption of stored credentials."""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import secrets

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from prism_studio.core.errors import Invalid

# OWASP-recommended scrypt cost (about 32 MB and 0.2 s per hash).
_N, _R, _P = 2**15, 8, 3
_MAXMEM = 128 * _N * _R * 2

TOKEN_PREFIX = "prism_"  # noqa: S105 - public prefix that lets secret scanners recognise leaked tokens
ENV_REFERENCE = re.compile(r"[A-Z][A-Z0-9_]{0,100}_(?:API_KEY|TOKEN|SECRET)")


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P, maxmem=_MAXMEM, dklen=32)
    return f"scrypt${_N}${_R}${_P}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str | None) -> bool:
    # Hash even when there is no such user, so response time does not reveal which emails exist.
    scheme, n, r, p, salt, expected = (stored or _DUMMY).split("$")
    if scheme != "scrypt":
        return False
    digest = hashlib.scrypt(
        password.encode(), salt=bytes.fromhex(salt), n=int(n), r=int(r), p=int(p), maxmem=_MAXMEM, dklen=32
    )
    return hmac.compare_digest(digest.hex(), expected) and stored is not None


_DUMMY = f"scrypt${_N}${_R}${_P}${'00' * 16}${'00' * 32}"


def check_password_strength(password: str) -> None:
    if len(password) < 12:
        raise Invalid("Use a password with at least 12 characters.")
    if len(password) > 256:
        raise Invalid("Use a password with at most 256 characters.")
    if len(set(password)) < 5:
        raise Invalid("Use a less repetitive password.")


def new_token() -> str:
    return TOKEN_PREFIX + secrets.token_urlsafe(32)


def token_digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class Vault:
    """Encrypts provider and data-source credentials before they reach the database."""

    def __init__(self, key: str) -> None:
        derived = HKDF(algorithm=SHA256(), length=32, salt=None, info=b"prism-studio/credentials/v1").derive(
            key.encode()
        )
        self._fernet = Fernet(base64.urlsafe_b64encode(derived))

    def seal(self, plaintext: str) -> str:
        return self._fernet.encrypt(plaintext.encode()).decode()

    def open(self, sealed: str) -> str:
        try:
            return self._fernet.decrypt(sealed.encode()).decode()
        except InvalidToken as exc:
            raise Invalid(
                "A stored credential cannot be decrypted. PRISM_SECRET_KEY has changed; enter the credential again."
            ) from exc

    def resolve(self, sealed: str | None, env_name: str) -> str:
        """Return the credential, from the environment when a variable is named."""
        if env_name:
            check_env_reference(env_name)
            value = os.environ.get(env_name, "")
            if not value:
                raise Invalid(f"The environment variable {env_name} is not set on the server.")
            return value
        return self.open(sealed) if sealed else ""


def check_env_reference(name: str) -> None:
    """Only names that look like third-party credentials; never PRISM's own secrets."""
    if not ENV_REFERENCE.fullmatch(name) or name.startswith("PRISM_"):
        raise Invalid("Environment references must end in _API_KEY, _TOKEN or _SECRET and must not start with PRISM_.")
