"""Build the web application."""

from __future__ import annotations

import hmac
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from starlette.exceptions import HTTPException

from prism_studio import __version__
from prism_studio.api import account_routes, connection_routes, project_routes
from prism_studio.api.middleware import API_PREFIX, Guard
from prism_studio.audit.worker import Worker
from prism_studio.core.config import Settings
from prism_studio.core.errors import AppError
from prism_studio.core.logs import configure_logging, request_id
from prism_studio.core.state import State
from prism_studio.security.accounts import bootstrap_admin

log = logging.getLogger(__name__)
WEB = Path(__file__).parent / "web"


def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"error": message, "code": code, "request_id": request_id.get()}, status)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    configure_logging(settings.log_level, settings.log_format)
    state = State.build(settings)
    worker = Worker(state, settings.worker_threads)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        if settings.auto_migrate:
            await run_in_threadpool(state.db.migrate)
        with state.db.session() as session:
            created = bootstrap_admin(session, settings)
        if created:
            log.info("created the first administrator", extra={"user": created})
        worker.start()
        log.info("PRISM Studio is ready", extra={"version": __version__, "sign_in": settings.auth_mode})
        yield
        await run_in_threadpool(worker.stop)
        state.close()

    app = FastAPI(
        title="PRISM Studio",
        version=__version__,
        summary="Audit claims against the records that are supposed to support them.",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=f"{API_PREFIX}/openapi.json" if settings.api_docs_enabled else None,
    )
    app.state.prism, app.state.worker = state, worker
    app.add_middleware(Guard, state=state)
    for module in (account_routes, project_routes, connection_routes):
        app.include_router(module.router, prefix=API_PREFIX)

    @app.exception_handler(AppError)
    async def expected(_request: Request, exc: AppError) -> JSONResponse:
        return _error(exc.status, exc.code, exc.message)

    @app.exception_handler(RequestValidationError)
    async def invalid(_request: Request, exc: RequestValidationError) -> JSONResponse:
        first = exc.errors()[0]
        field = ".".join(str(p) for p in first["loc"] if p != "body")
        message = first["msg"].removeprefix("Value error, ")
        return _error(422, "invalid", f"{field}: {message}" if field else message)

    @app.exception_handler(HTTPException)
    async def http_error(_request: Request, exc: HTTPException) -> JSONResponse:
        return _error(exc.status_code, "http_error", str(exc.detail))

    @app.exception_handler(IntegrityError)
    async def collision(_request: Request, _exc: IntegrityError) -> JSONResponse:
        return _error(409, "conflict", "Someone else changed this at the same moment. Reload and try again.")

    @app.exception_handler(Exception)
    async def unexpected(_request: Request, exc: Exception) -> JSONResponse:
        log.error("unhandled error", exc_info=exc)
        return _error(
            500, "internal_error", "Something went wrong on the server. Quote the request ID when reporting it."
        )

    @app.get("/healthz", include_in_schema=False)
    async def alive() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz", include_in_schema=False)
    def ready() -> Response:
        try:
            state.db.ping()
        except SQLAlchemyError:
            log.exception("database is not reachable")
            return JSONResponse({"status": "database unavailable"}, 503)
        return JSONResponse({"status": "ready"})

    @app.get("/metrics", include_in_schema=False)
    def metrics(request: Request) -> Response:
        expected_token = settings.metrics_token.get_secret_value()
        if not expected_token:
            return _error(404, "http_error", "Not Found")
        supplied = request.headers.get("authorization", "").removeprefix("Bearer ")
        if not hmac.compare_digest(supplied.encode(), expected_token.encode()):
            return _error(401, "unauthenticated", "A metrics token is required.")
        return PlainTextResponse(state.telemetry.render(), media_type="text/plain; version=0.0.4")

    app.mount("/static", StaticFiles(directory=WEB), name="static")

    @app.get("/", include_in_schema=False)
    async def home() -> FileResponse:
        return FileResponse(WEB / "index.html", media_type="text/html")

    return app
