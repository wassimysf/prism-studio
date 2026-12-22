"""Sign-in, users, API tokens and the activity log."""

from __future__ import annotations

from fastapi import APIRouter, Request, Response
from sqlalchemy import delete, select

from prism_studio import __version__
from prism_studio.api import schemas
from prism_studio.api.deps import (
    SESSION_COOKIE,
    Admin,
    StateDep,
    Viewer,
    client_ip,
    identify,
    record,
    same_origin,
)
from prism_studio.core.errors import AppError, Conflict, Forbidden, NotFound, Unauthenticated
from prism_studio.core.state import State
from prism_studio.db.models import ActivityEntry, ApiToken, User
from prism_studio.security import accounts
from prism_studio.security.secrets import verify_password

router = APIRouter()


def _me(state: State, identity: accounts.Identity | None) -> schemas.Me:
    base = schemas.Me(signed_in=identity is not None, auth_mode=state.settings.auth_mode, version=__version__)
    if identity:
        base.email, base.name, base.role = identity.email, identity.name, identity.role
        base.can_edit, base.is_admin = identity.allows("analyst"), identity.allows("admin")
        base.model_features = state.settings.model_features_enabled
        base.max_upload_mb = state.settings.max_upload_mb
    return base


@router.get("/session", tags=["Session"], summary="Who is signed in")
def get_session(request: Request, state: StateDep) -> schemas.Me:
    return _me(state, identify(request, state))


@router.post("/session", tags=["Session"], summary="Sign in with email and password")
def sign_in(body: schemas.SignIn, request: Request, response: Response, state: StateDep) -> schemas.Me:
    if state.settings.auth_mode != "password":
        raise AppError("Password sign-in is turned off on this server.")
    if not same_origin(request, state):
        raise Forbidden("This request came from another website and was blocked.", code="cross_origin")
    address = client_ip(request)
    account = f"{address}|{body.email.strip().lower()}"
    state.login_by_account.check(account)
    state.login_by_address.check(address)
    try:
        with state.db.session() as session:
            user, token = accounts.sign_in(session, body.email, body.password, state.settings.session_hours)
            record(session, request, user.email, "session.sign_in")
    except Unauthenticated:
        state.login_by_account.record_failure(account)
        state.login_by_address.record_failure(address)
        typed = body.email.strip().lower()
        with state.db.session() as session:  # people sometimes type a password into the email field
            record(session, request, "", "session.failed", email=typed if accounts.EMAIL.fullmatch(typed) else "")
        raise
    state.login_by_account.reset(account)
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=state.settings.session_hours * 3600,
        httponly=True,
        secure=state.settings.secure_cookies,
        samesite="strict",
    )
    return _me(state, accounts.Identity(user.id, user.email, user.name, user.role, "session"))


@router.delete("/session", status_code=204, tags=["Session"], summary="Sign out")
def sign_out(request: Request, response: Response, state: StateDep, _me: Viewer) -> None:
    if token := request.cookies.get(SESSION_COOKIE):
        with state.db.session() as session:
            accounts.sign_out(session, token)
    response.delete_cookie(SESSION_COOKIE)


@router.post("/session/password", status_code=204, tags=["Session"], summary="Change your password")
def change_password(
    body: schemas.PasswordChange, request: Request, response: Response, state: StateDep, me: Viewer
) -> None:
    if me.via != "session":
        raise Forbidden("Sign in with your current password to change it.")
    with state.db.session() as session:
        user = session.get_one(User, me.user_id)
        if not verify_password(body.current_password, user.password_hash):
            raise Forbidden("The current password is not correct.")
        accounts.set_password(session, user, body.new_password)
        record(session, request, me.email, "user.password_changed", user.id)
    response.delete_cookie(SESSION_COOKIE)


@router.get("/users", tags=["Users"], summary="List users")
def list_users(state: StateDep, _me: Admin) -> list[schemas.UserOut]:
    with state.db.session() as session:
        return [schemas.UserOut.model_validate(u) for u in session.scalars(select(User).order_by(User.email))]


@router.post("/users", status_code=201, tags=["Users"], summary="Add a user")
def create_user(body: schemas.UserCreate, request: Request, state: StateDep, me: Admin) -> schemas.UserOut:
    if state.settings.auth_mode != "password":
        raise Conflict("Users are managed by your sign-in system. They appear here after their first visit.")
    with state.db.session() as session:
        user = accounts.create_user(session, body.email, body.role, name=body.name, password=body.password)
        record(session, request, me.email, "user.created", user.id, email=user.email, role=user.role)
        return schemas.UserOut.model_validate(user)


@router.patch("/users/{user_id}", tags=["Users"], summary="Change a user's role, name, access or password")
def update_user(
    user_id: str, body: schemas.UserUpdate, request: Request, state: StateDep, me: Admin
) -> schemas.UserOut:
    with state.db.session() as session:
        user = accounts.change_user(session, user_id, role=body.role, is_active=body.is_active, name=body.name)
        if body.new_password:
            if state.settings.auth_mode != "password":
                raise Conflict("Passwords are managed by your sign-in system.")
            accounts.set_password(session, user, body.new_password)
        changes = body.model_dump(exclude_none=True, exclude={"new_password"})
        record(session, request, me.email, "user.updated", user.id, **changes, password_reset=bool(body.new_password))
        return schemas.UserOut.model_validate(user)


@router.get("/tokens", tags=["API tokens"], summary="List your API tokens")
def list_tokens(state: StateDep, me: Viewer) -> list[schemas.TokenOut]:
    with state.db.session() as session:
        found = session.scalars(select(ApiToken).where(ApiToken.user_id == me.user_id).order_by(ApiToken.created_at))
        return [schemas.TokenOut.model_validate(t) for t in found]


@router.post("/tokens", status_code=201, tags=["API tokens"], summary="Create an API token")
def create_token(body: schemas.TokenCreate, request: Request, state: StateDep, me: Viewer) -> schemas.TokenCreated:
    """The token has your role and is shown only in this reply."""
    if me.via == "local":
        raise Conflict("API tokens are not needed while sign-in is off.")
    if me.via == "token":
        raise Forbidden("Sign in to create a token; a token cannot create another one.")
    with state.db.session() as session:
        entry, token = accounts.issue_token(session, me.user_id, body.name, body.expires_in_days)
        record(session, request, me.email, "token.created", entry.id, name=entry.name)
        return schemas.TokenCreated(**schemas.TokenOut.model_validate(entry).model_dump(), token=token)


@router.delete("/tokens/{token_id}", status_code=204, tags=["API tokens"], summary="Revoke an API token")
def revoke_token(token_id: str, request: Request, state: StateDep, me: Viewer) -> None:
    with state.db.session() as session:
        gone = session.execute(delete(ApiToken).where(ApiToken.id == token_id, ApiToken.user_id == me.user_id))
        if not gone.rowcount:  # type: ignore[attr-defined]
            raise NotFound("Token not found.")
        record(session, request, me.email, "token.revoked", token_id)


@router.get("/activity", tags=["Activity"], summary="Who changed what, newest first")
def list_activity(
    state: StateDep, _me: Admin, before: int | None = None, limit: int = 100
) -> list[schemas.ActivityOut]:
    query = select(ActivityEntry).order_by(ActivityEntry.id.desc()).limit(max(1, min(limit, 500)))
    if before:
        query = query.where(ActivityEntry.id < before)
    with state.db.session() as session:
        return [schemas.ActivityOut.model_validate(e) for e in session.scalars(query)]
