"""Command line: run the server, a separate worker, migrations and first-time setup."""

from __future__ import annotations

import argparse
import getpass
import os
import secrets
import signal
import socket
import sys
import threading
import webbrowser

from pydantic import ValidationError

from prism_studio import __version__
from prism_studio.core.config import Settings
from prism_studio.core.errors import AppError
from prism_studio.core.logs import configure_logging


def _settings() -> Settings:
    try:
        return Settings()
    except ValidationError as exc:
        for error in exc.errors():
            field = "PRISM_" + str(error["loc"][0]).upper() + ": " if error["loc"] else ""
            print(f"Configuration problem. {field}{error['msg'].removeprefix('Value error, ')}", file=sys.stderr)
        raise SystemExit(2) from None


def _free_port(host: str, wanted: int) -> int:
    for port in range(wanted, wanted + 20):
        with socket.socket() as probe:
            try:
                probe.bind((host, port))
            except OSError:
                continue
            return port
    raise SystemExit(f"No free port between {wanted} and {wanted + 19}.")


def serve(arguments: argparse.Namespace) -> None:
    import uvicorn

    from prism_studio.app import create_app

    if arguments.host:
        os.environ["PRISM_HOST"] = arguments.host
    if arguments.port:
        os.environ["PRISM_PORT"] = str(arguments.port)
    settings = _settings()
    port = _free_port(settings.host, settings.port) if arguments.find_port else settings.port
    url = settings.public_url or f"http://{'localhost' if settings.host == '127.0.0.1' else settings.host}:{port}"
    print(f"PRISM Studio {__version__} on {url}  (press Control+C to stop)", flush=True)
    if arguments.open:
        threading.Timer(1.5, webbrowser.open, [url]).start()
    uvicorn.run(
        create_app(settings),
        host=settings.host,
        port=port,
        log_config=None,
        access_log=False,
        server_header=False,
        proxy_headers=True,
        forwarded_allow_ips=settings.forwarded_allow_ips,
        timeout_graceful_shutdown=20,
    )


def worker(_arguments: argparse.Namespace) -> None:
    from prism_studio.audit.worker import Worker
    from prism_studio.core.state import State

    settings = _settings()
    configure_logging(settings.log_level, settings.log_format)
    state = State.build(settings)
    runner = Worker(state, max(settings.worker_threads, 1))
    stopping = threading.Event()
    for name in (signal.SIGTERM, signal.SIGINT):
        signal.signal(name, lambda *_: stopping.set())
    runner.start()
    print(f"PRISM Studio {__version__} audit worker is running", flush=True)
    stopping.wait()
    runner.stop()
    state.close()


def migrate(_arguments: argparse.Namespace) -> None:
    from prism_studio.db.engine import Database

    database = Database(_settings())
    database.migrate()
    database.dispose()
    print("The database is up to date.")


def create_admin(arguments: argparse.Namespace) -> None:
    from prism_studio.db.engine import Database
    from prism_studio.security.accounts import create_user

    password = os.environ.get("PRISM_NEW_PASSWORD") or getpass.getpass("Password (12+ characters): ")
    database = Database(_settings())
    database.migrate()
    try:
        with database.session() as session:
            user = create_user(session, arguments.email, "admin", password=password)
        print(f"Created administrator {user.email}.")
    except AppError as exc:
        raise SystemExit(exc.message) from None
    finally:
        database.dispose()


def generate_key(_arguments: argparse.Namespace) -> None:
    print(secrets.token_urlsafe(48))


def main() -> None:
    parser = argparse.ArgumentParser(prog="prism-studio", description="Audit claims against their records.")
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("serve", help="run the web server")
    command.add_argument("--host")
    command.add_argument("--port", type=int)
    command.add_argument("--open", action="store_true", help="open the browser when ready")
    command.add_argument("--find-port", action="store_true", help="use the next free port when the port is taken")
    command.set_defaults(run=serve)
    commands.add_parser("worker", help="run audits without a web server").set_defaults(run=worker)
    commands.add_parser("migrate", help="create or update the database tables").set_defaults(run=migrate)
    command = commands.add_parser("create-admin", help="add an administrator")
    command.add_argument("email")
    command.set_defaults(run=create_admin)
    commands.add_parser("generate-key", help="print a value for PRISM_SECRET_KEY").set_defaults(run=generate_key)
    arguments = parser.parse_args()
    arguments.run(arguments)


if __name__ == "__main__":
    main()
