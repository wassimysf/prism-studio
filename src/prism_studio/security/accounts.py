"""Users, sign-in sessions, API tokens and roles."""

from __future__ import annotations

import hmac
import re
import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from prism_studio.core.config import Settings
from prism_studio.core.errors import Conflict, Forbidden, Invalid, NotFound, TooManyRequests, Unauthenticated
from prism_studio.db.models import ApiToken, User, UserSession, utcnow
from prism_studio.security.secrets import (
    check_password_strength,
    hash_password,
    new_token,
    token_digest,
    verify_password,
)

ROLES = ("viewer", "analyst", "admin")
EMAIL = re.compile(r"[^@\s]{1,64}@[^@\s]{1,189}")


@dataclass(frozen=True)
class Identity:
    user_id: str
    email: str
    name: str
    role: str
    via: str  # "local", "session", "token" or "proxy"

    def allows(self, role: str) -> bool:
        return ROLES.index(self.role) >= ROLES.index(role)


LOCAL_USER = Identity("local", "local", "Local user", "admin", "local")


class LoginThrottle:
    """Slows password guessing: a limited number of failures per address and account."""

    def __init__(self, limit: int = 8, window_seconds: int = 600) -> None:
        self._limit, self._window = limit, window_seconds
        self._failures: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def _recent(self, key: str) -> deque[float]:
        entries = self._failures[key]
        cutoff = time.monotonic() - self._window
        while entries and entries[0] < cutoff:
            entries.popleft()
        return entries

    def check(self, *keys: str) -> None:
        with self._lock:
            if any(len(self._recent(key)) >= self._limit for key in keys):
                raise TooManyRequests("Too many failed sign-ins. Wait ten minutes and try again.")

    def record_failure(self, *keys: str) -> None:
        with self._lock:
            for key in keys:
                self._recent(key).append(time.monotonic())
            if len(self._failures) > 10_000:  # bound memory under a distributed attack
                for key in [k for k in self._failures if not self._recent(k)]:
                    del self._failures[key]

    def reset(self, *keys: str) -> None:
        with self._lock:
            for key in keys:
                self._failures.pop(key, None)


def normalise_email(email: str) -> str:
    email = email.strip().lower()
    if len(email) > 254 or not EMAIL.fullmatch(email):
        raise Invalid("Enter a valid email address.")
    return email


def create_user(session: Session, email: str, role: str, *, name: str = "", password: str) -> User:
    email = normalise_email(email)
    if role not in ROLES:
        raise Invalid(f"Role must be one of: {', '.join(ROLES)}.")
    check_password_strength(password)
    if session.scalar(select(User).where(User.email == email)):
        raise Conflict("A user with this email already exists.")
    user = User(email=email, name=name.strip(), role=role, password_hash=hash_password(password))
    session.add(user)
    session.flush()
    return user


def set_password(session: Session, user: User, password: str) -> None:
    check_password_strength(password)
    user.password_hash = hash_password(password)
    session.execute(delete(UserSession).where(UserSession.user_id == user.id))  # sign out everywhere


def change_user(session: Session, user_id: str, *, role: str | None, is_active: bool | None, name: str | None) -> User:
    user = session.get(User, user_id)
    if not user:
        raise NotFound("User not found.")
    losing_admin = user.role == "admin" and (role not in (None, "admin") or is_active is False)
    if losing_admin:
        # Lock the admin rows so two simultaneous demotions cannot remove the last administrator.
        admins = session.scalars(
            select(User).where(User.role == "admin", User.is_active.is_(True)).with_for_update()
        ).all()
        if not [a for a in admins if a.id != user.id]:
            raise Conflict("At least one active administrator must remain.")
    if role is not None:
        if role not in ROLES:
            raise Invalid(f"Role must be one of: {', '.join(ROLES)}.")
        user.role = role
    if name is not None:
        user.name = name.strip()
    if is_active is not None:
        user.is_active = is_active
        if not is_active:
            session.execute(delete(UserSession).where(UserSession.user_id == user.id))
    return user


def bootstrap_admin(session: Session, settings: Settings) -> str | None:
    """Create the first administrator from the environment, once, when no user exists."""
    if settings.auth_mode != "password" or session.scalar(select(func.count()).select_from(User)):
        return None
    email = settings.bootstrap_admin_email
    password = settings.bootstrap_admin_password.get_secret_value()
    if not email or not password:
        return None
    try:
        with session.begin_nested():
            return create_user(session, email, "admin", password=password).email
    except (IntegrityError, Conflict):  # another replica started at the same moment and was first
        return None


def sign_in(session: Session, email: str, password: str, hours: int) -> tuple[User, str]:
    user = session.scalar(select(User).where(User.email == email.strip().lower()))
    correct = verify_password(password, user.password_hash if user else None)
    if not user or not correct or not user.is_active:
        raise Unauthenticated("The email or password is not correct.")
    now = utcnow()
    session.execute(delete(UserSession).where(UserSession.expires_at < now))
    token = new_token()
    session.add(UserSession(token_hash=token_digest(token), user_id=user.id, expires_at=now + timedelta(hours=hours)))
    user.last_seen_at = now
    return user, token


def sign_out(session: Session, token: str) -> None:
    session.execute(delete(UserSession).where(UserSession.token_hash == token_digest(token)))


def _identity(user: User, via: str) -> Identity:
    return Identity(user.id, user.email, user.name, user.role, via)


def identity_from_session(session: Session, token: str) -> Identity | None:
    row = session.execute(
        select(User)
        .join(UserSession, UserSession.user_id == User.id)
        .where(
            UserSession.token_hash == token_digest(token),
            UserSession.expires_at > utcnow(),
            User.is_active.is_(True),
        )
    ).scalar_one_or_none()
    return _identity(row, "session") if row else None


def identity_from_token(session: Session, token: str) -> Identity | None:
    row = session.execute(
        select(ApiToken, User)
        .join(User, ApiToken.user_id == User.id)
        .where(ApiToken.token_hash == token_digest(token), User.is_active.is_(True))
    ).one_or_none()
    if not row:
        return None
    record, user = row
    now = utcnow()
    if record.expires_at and record.expires_at <= now:
        return None
    if not record.last_used_at or now - record.last_used_at > timedelta(minutes=5):
        record.last_used_at = now
    return _identity(user, "token")


def identity_from_proxy(session: Session, settings: Settings, email: str, secret: str) -> Identity:
    expected = settings.proxy_shared_secret.get_secret_value()
    if not hmac.compare_digest(secret.encode(), expected.encode()):
        raise Unauthenticated("This server only accepts requests that come through the sign-in proxy.")
    if not email:
        raise Unauthenticated("The sign-in proxy did not send a user.")
    email = normalise_email(email)
    user = session.scalar(select(User).where(User.email == email))
    if not user:
        role = "admin" if email in settings.proxy_admins else settings.proxy_default_role
        try:
            with session.begin_nested():
                user = User(email=email, role=role, origin="proxy")
                session.add(user)
        except IntegrityError:  # a parallel first request created the same user
            user = session.scalars(select(User).where(User.email == email)).one()
    if not user.is_active:
        raise Forbidden("This account is turned off.")
    now = utcnow()
    if not user.last_seen_at or now - user.last_seen_at > timedelta(minutes=5):
        user.last_seen_at = now
    return _identity(user, "proxy")


def issue_token(session: Session, user_id: str, name: str, days: int | None) -> tuple[ApiToken, str]:
    token = new_token()
    record = ApiToken(
        user_id=user_id,
        name=name.strip(),
        hint=token[:10] + "…",
        token_hash=token_digest(token),
        expires_at=utcnow() + timedelta(days=days) if days else None,
    )
    session.add(record)
    session.flush()
    return record, token
