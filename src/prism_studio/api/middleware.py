"""Host check, request size limit, security headers, request IDs and the access log."""

from __future__ import annotations

import json
import logging
import re
import time
import uuid

from starlette.datastructures import Headers, MutableHeaders
from starlette.exceptions import HTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from prism_studio.core.logs import request_id
from prism_studio.core.state import State

log = logging.getLogger("prism_studio.access")

API_PREFIX = "/api/v1"
PROBES = {"/healthz", "/readyz"}
CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; font-src 'self'; "
    "connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
)
HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}
JSON_LIMIT = 1024 * 1024
MULTIPART_OVERHEAD = 64 * 1024


class _BodyTooLarge(HTTPException):
    """An HTTPException, because FastAPI turns any other error raised while reading a body into a 400."""

    def __init__(self, limit: int) -> None:
        super().__init__(413, _too_large(limit))


def _too_large(limit: int) -> str:
    return f"The request is larger than {limit // (1024 * 1024)} MB."


def _route_label(scope: Scope, path: str) -> str:
    """The route pattern, not the address, so metrics do not grow with every project."""
    route = getattr(scope.get("route"), "path", "") or ("static" if path.startswith("/static/") else "other")
    # Newer FastAPI versions leave the router prefix out of the matched route.
    return (
        API_PREFIX + route
        if path.startswith(API_PREFIX) and route.startswith("/") and API_PREFIX not in route
        else route
    )


class Guard:
    def __init__(self, app: ASGIApp, state: State) -> None:
        self.app, self.state = app, state

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers, path = Headers(scope=scope), scope["path"]
        supplied = headers.get("x-request-id", "")
        rid = supplied if re.fullmatch(r"[\w.\-]{8,64}", supplied) else uuid.uuid4().hex
        token = request_id.set(rid)
        started, status = time.perf_counter(), 500

        async def reply(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                out = MutableHeaders(scope=message)
                for name, value in HEADERS.items():
                    out[name] = value
                out["X-Request-ID"] = rid
                if self.state.settings.secure_cookies:
                    out["Strict-Transport-Security"] = "max-age=31536000"
                if path.startswith("/api/") or "cache-control" not in out:
                    out["Cache-Control"] = "no-store"
            await send(message)

        async def refuse(code: int, kind: str, text: str) -> None:
            body = json.dumps({"error": text, "code": kind, "request_id": rid}).encode()
            head = [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]
            await reply({"type": "http.response.start", "status": code, "headers": head})
            await reply({"type": "http.response.body", "body": body})

        upload = headers.get("content-type", "").startswith("multipart/form-data")
        limit = self.state.settings.max_upload_bytes + MULTIPART_OVERHEAD if upload else JSON_LIMIT
        seen = 0

        async def limited() -> Message:
            nonlocal seen
            message = await receive()
            if message["type"] == "http.request":
                seen += len(message.get("body", b""))
                if seen > limit:
                    raise _BodyTooLarge(limit)
            return message

        host = re.sub(r":\d+$", "", headers.get("host", "")).strip("[]").lower()
        declared = headers.get("content-length", "")
        try:
            if host not in self.state.settings.accepted_hosts and path not in PROBES:
                # Stops DNS rebinding: another site cannot reach this server under its own name.
                await refuse(421, "unknown_host", f"This server does not answer for “{host}”. See PRISM_ALLOWED_HOSTS.")
            elif declared.isdigit() and int(declared) > limit:
                await refuse(413, "payload_too_large", _too_large(limit))
            else:
                await self.app(scope, limited, reply)
        finally:
            elapsed = time.perf_counter() - started
            route = _route_label(scope, path)
            self.state.telemetry.requests.labels(scope["method"], route, str(status)).inc()
            self.state.telemetry.latency.labels(scope["method"], route).observe(elapsed)
            if path not in PROBES and not (path.startswith("/static/") and status < 400):
                actor = scope.get("state", {}).get("actor", "")
                details = {"method": scope["method"], "path": path, "status": status, "ms": round(elapsed * 1000, 1)}
                log.info("request", extra={**details, **({"user": actor} if actor else {})})
            request_id.reset(token)
