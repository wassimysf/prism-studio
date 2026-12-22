"""Who is calling, what they may do, and the activity log."""

from __future__ import annotations

from typing import Annotated, Any
from urllib.parse import urlsplit

from fastapi import Depends, Request
from sqlalchemy.orm import Session

from prism_studio.core.errors import Forbidden, NotFound, Unauthenticated
from prism_studio.core.state import State
from prism_studio.db.models import ActivityEntry, Project
from prism_studio.security import accounts
from prism_studio.security.accounts import Identity

SESSION_COOKIE = "prism_session"
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def get_state(request: Request) -> State:
    state: State = request.app.state.prism
    return state


StateDep = Annotated[State, Depends(get_state)]


def client_ip(request: Request) -> str:
    return request.client.host[:64] if request.client else ""


def same_origin(request: Request, state: State) -> bool:
    """Browsers send Origin on every cross-site write, so a mismatch means another site is calling."""
    origin = request.headers.get("origin")
    if origin is None:
        return request.headers.get("sec-fetch-site", "same-origin") in {"same-origin", "none"}
    netloc = urlsplit(origin).netloc.lower()
    allowed = {request.headers.get("host", "").lower()}
    if state.settings.public_url:
        allowed.add(urlsplit(state.settings.public_url).netloc.lower())
    return bool(netloc) and netloc in allowed


def identify(request: Request, state: State) -> Identity | None:
    settings = state.settings
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() == "bearer" and settings.auth_mode != "none":
        with state.db.session() as session:
            identity = accounts.identity_from_token(session, token.strip())
        if not identity:
            raise Unauthenticated("This API token is not valid, has expired or was revoked.")
        return identity
    if settings.auth_mode == "none":
        identity = accounts.LOCAL_USER
    elif settings.auth_mode == "proxy":
        email = request.headers.get(settings.proxy_user_header, "")
        secret = request.headers.get(settings.proxy_secret_header, "")
        with state.db.session() as session:
            identity = accounts.identity_from_proxy(session, settings, email, secret)
    else:
        cookie = request.cookies.get(SESSION_COOKIE)
        if not cookie:
            return None
        with state.db.session() as session:
            identity = accounts.identity_from_session(session, cookie)
        if not identity:
            return None
    # The browser attaches these credentials by itself, so check that our own page made the request.
    if request.method not in SAFE_METHODS and not same_origin(request, state):
        raise Forbidden("This request came from another website and was blocked.", code="cross_origin")
    return identity


def _require(role: str) -> Any:
    def dependency(request: Request, state: StateDep) -> Identity:
        identity = identify(request, state)
        if identity is None:
            raise Unauthenticated("Sign in to continue.")
        if not identity.allows(role):
            raise Forbidden(f"This needs the {role} role. Your role is {identity.role}.")
        request.state.actor = identity.email
        return identity

    return Depends(dependency)


Viewer = Annotated[Identity, _require("viewer")]
Analyst = Annotated[Identity, _require("analyst")]
Admin = Annotated[Identity, _require("admin")]


def record(session: Session, request: Request, actor: str, action: str, target: str = "", **detail: Any) -> None:
    session.add(ActivityEntry(actor=actor, action=action, target=target, ip=client_ip(request), detail=detail))


def find_project(session: Session, project_id: str) -> Project:
    project = session.get(Project, project_id)
    if not project:
        raise NotFound("Project not found.")
    return project
