from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from prism_studio.app import create_app
from tests.api.conftest import ADMIN, HOST, make_settings

API = "/api/v1"


def add_user(client: TestClient, email: str, role: str) -> dict[str, Any]:
    body = {"email": email, "role": role, "password": "a long enough password"}
    reply = client.post(f"{API}/users", json=body)
    assert reply.status_code == 201, reply.text
    return reply.json()


def as_user(client: TestClient, email: str) -> None:
    client.cookies.clear()
    assert client.post(f"{API}/session", json={"email": email, "password": "a long enough password"}).status_code == 200


def test_every_api_route_needs_sign_in(secured: TestClient) -> None:
    """Walks the real route table, so a new route without access control fails here."""
    open_routes = {("GET", f"{API}/session"), ("POST", f"{API}/session")}
    schema = secured.get(f"{API}/openapi.json").json()
    seen = 0
    for path, operations in schema["paths"].items():
        for method in operations:
            if (method.upper(), path) in open_routes:
                continue
            url = path.replace("{", "").replace("}", "")
            files = {"file": ("a.csv", b"a\n1\n")} if path.endswith("/files") else None
            reply = secured.request(method.upper(), url, files=files)
            assert reply.status_code == 401, (method, path, reply.status_code)
            seen += 1
    assert seen > 35


def test_sign_in_and_out(secured: TestClient) -> None:
    assert secured.get(f"{API}/session").json()["signed_in"] is False
    reply = secured.post(f"{API}/session", json={**ADMIN, "email": "ADMIN@example.org "})
    cookie = reply.headers["set-cookie"].lower()
    assert "httponly" in cookie
    assert "samesite=strict" in cookie
    me = secured.get(f"{API}/session").json()
    assert (me["email"], me["role"], me["is_admin"]) == (ADMIN["email"], "admin", True)
    stolen = secured.cookies.get("prism_session")
    assert secured.delete(f"{API}/session").status_code == 204
    secured.cookies.set("prism_session", stolen or "")
    assert secured.get(f"{API}/projects").status_code == 401  # the old cookie is dead on the server too


def test_wrong_passwords_look_the_same_and_are_limited(secured: TestClient) -> None:
    wrong = secured.post(f"{API}/session", json={**ADMIN, "password": "wrong"})
    unknown = secured.post(f"{API}/session", json={"email": "nobody@example.org", "password": "wrong"})
    assert (wrong.status_code, unknown.status_code) == (401, 401)
    assert wrong.json()["error"] == unknown.json()["error"]
    for _ in range(7):
        secured.post(f"{API}/session", json={**ADMIN, "password": "wrong"})
    assert secured.post(f"{API}/session", json=ADMIN).status_code == 429


def test_roles(admin: TestClient) -> None:
    add_user(admin, "viewer@example.org", "viewer")
    add_user(admin, "analyst@example.org", "analyst")
    pid = admin.post(f"{API}/projects", json={"title": "Shared"}).json()["id"]

    as_user(admin, "viewer@example.org")
    assert admin.get(f"{API}/projects/{pid}").status_code == 200
    assert admin.post(f"{API}/projects", json={"title": "Mine"}).status_code == 403
    assert admin.delete(f"{API}/projects/{pid}").status_code == 403
    assert admin.get(f"{API}/users").status_code == 403

    as_user(admin, "analyst@example.org")
    assert admin.post(f"{API}/projects", json={"title": "Mine"}).status_code == 201
    for path in ("users", "providers", "activity", "providers/presets"):
        assert admin.get(f"{API}/{path}").status_code == 403, path
    denied = admin.post(f"{API}/sources", json={"name": "x", "url": "https://example.org/x"})
    assert denied.status_code == 403


def test_user_management(admin: TestClient) -> None:
    user = add_user(admin, "Ada@Example.org", "analyst")
    assert user["email"] == "ada@example.org"
    assert "password" not in str(user)
    assert admin.post(f"{API}/users", json={**ADMIN}).status_code == 409
    weak = admin.post(f"{API}/users", json={"email": "b@example.org", "password": "short"})
    assert weak.status_code == 422

    other = TestClient(admin.app, base_url=HOST)  # a second browser on the same server
    as_user(other, "ada@example.org")
    assert other.get(f"{API}/projects").status_code == 200
    admin.patch(f"{API}/users/{user['id']}", json={"is_active": False})
    assert other.get(f"{API}/projects").status_code == 401  # signed out at once
    again = {"email": user["email"], "password": "a long enough password"}
    assert other.post(f"{API}/session", json=again).status_code == 401


def test_the_last_administrator_is_protected(admin: TestClient) -> None:
    me = next(u for u in admin.get(f"{API}/users").json() if u["email"] == ADMIN["email"])
    assert admin.patch(f"{API}/users/{me['id']}", json={"role": "viewer"}).status_code == 409
    assert admin.patch(f"{API}/users/{me['id']}", json={"is_active": False}).status_code == 409
    add_user(admin, "second@example.org", "admin")
    assert admin.patch(f"{API}/users/{me['id']}", json={"role": "viewer"}).status_code == 200


def test_changing_a_password_signs_out_everywhere(admin: TestClient) -> None:
    change = {"current_password": "nope", "new_password": "another long password"}
    assert admin.post(f"{API}/session/password", json=change).status_code == 403
    change["current_password"] = ADMIN["password"]
    assert admin.post(f"{API}/session/password", json=change).status_code == 204
    assert admin.get(f"{API}/projects").status_code == 401
    assert admin.post(f"{API}/session", json={**ADMIN, "password": "another long password"}).status_code == 200


def test_api_tokens(admin: TestClient) -> None:
    created = admin.post(f"{API}/tokens", json={"name": "CI", "expires_in_days": 30}).json()
    token = created["token"]
    assert token.startswith("prism_")
    assert token not in admin.get(f"{API}/tokens").text
    admin.cookies.clear()
    bearer = {"Authorization": f"Bearer {token}"}
    assert admin.get(f"{API}/projects", headers=bearer).status_code == 200
    # Tokens are for programs, so a missing or foreign Origin does not matter for them.
    foreign = {**bearer, "Origin": "https://elsewhere.example"}
    assert admin.post(f"{API}/projects", json={"title": "By token"}, headers=foreign).status_code == 201
    assert admin.post(f"{API}/tokens", json={"name": "child"}, headers=bearer).status_code == 403
    assert admin.get(f"{API}/projects", headers={"Authorization": "Bearer prism_wrong"}).status_code == 401
    admin.post(f"{API}/session", json=ADMIN)
    assert admin.delete(f"{API}/tokens/{created['id']}").status_code == 204
    admin.cookies.clear()
    assert admin.get(f"{API}/projects", headers=bearer).status_code == 401


def test_other_websites_cannot_write(admin: TestClient, client: TestClient) -> None:
    for browser in (admin, client):  # with sign-in and without
        body = {"title": "Forged"}
        for origin in ("https://evil.example", "null", "http://localhost:9999"):
            reply = browser.post(f"{API}/projects", json=body, headers={"Origin": origin})
            assert reply.status_code == 403, origin
        assert browser.post(f"{API}/projects", json=body, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
        assert browser.post(f"{API}/projects", json=body, headers={"Origin": HOST}).status_code == 201


def test_unknown_host_names_are_refused(client: TestClient) -> None:
    assert client.get("/", headers={"Host": "evil.example"}).status_code == 421
    assert client.get("/healthz", headers={"Host": "10.0.0.7:8765"}).status_code == 200  # health probes


def test_activity_log(admin: TestClient) -> None:
    admin.post(f"{API}/projects", json={"title": "Logged"})
    admin.post(f"{API}/session", json={**ADMIN, "password": "wrong"})
    entries = admin.get(f"{API}/activity").json()
    assert [e["action"] for e in entries] == ["session.failed", "project.created", "session.sign_in"]
    assert entries[1]["actor"] == ADMIN["email"]
    older = admin.get(f"{API}/activity", params={"before": entries[1]["id"]}).json()
    assert [e["action"] for e in older] == ["session.sign_in"]


def test_sign_in_through_a_proxy(tmp_path: Path) -> None:
    secret = "a-shared-secret-between-proxy-and-app"
    settings = make_settings(
        tmp_path, auth_mode="proxy", proxy_shared_secret=secret, proxy_admins="boss@corp.example"
    )  # fmt: skip
    with TestClient(create_app(settings), base_url=HOST) as client:
        assert client.get(f"{API}/projects").status_code == 401
        spoofed = {"X-Forwarded-Email": "boss@corp.example"}
        assert client.get(f"{API}/projects", headers=spoofed).status_code == 401
        boss = {**spoofed, "X-Prism-Proxy-Secret": secret}
        assert client.get(f"{API}/session", headers=boss).json()["role"] == "admin"
        staff = {**boss, "X-Forwarded-Email": "staff@corp.example"}
        assert client.get(f"{API}/session", headers=staff).json()["role"] == "viewer"
        assert client.post(f"{API}/session", json=ADMIN).status_code == 400
        assert [u["origin"] for u in client.get(f"{API}/users", headers=boss).json()] == ["proxy", "proxy"]


def test_security_headers(client: TestClient) -> None:
    reply = client.get("/")
    policy = reply.headers["content-security-policy"]
    assert "unsafe" not in policy
    assert "frame-ancestors 'none'" in policy
    assert reply.headers["x-content-type-options"] == "nosniff"
    assert client.get(f"{API}/projects").headers["cache-control"] == "no-store"


def test_metrics_need_their_own_token(tmp_path: Path, client: TestClient) -> None:
    assert client.get("/metrics").status_code == 404
    with TestClient(create_app(make_settings(tmp_path, metrics_token="m-token")), base_url=HOST) as running:
        assert running.get("/metrics").status_code == 401
        running.get(f"{API}/projects")
        text = running.get("/metrics", headers={"Authorization": "Bearer m-token"}).text
        assert 'route="/api/v1/projects"' in text


def test_health(client: TestClient) -> None:
    assert client.get("/readyz").json() == {"status": "ready"}


@pytest.mark.parametrize("enabled", [True, False])
def test_api_description_can_be_hidden(tmp_path: Path, enabled: bool) -> None:
    with TestClient(create_app(make_settings(tmp_path, api_docs_enabled=enabled)), base_url=HOST) as running:
        assert running.get(f"{API}/openapi.json").status_code == (200 if enabled else 404)
