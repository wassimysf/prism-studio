"""A real local HTTP server that behaves like the APIs PRISM connects to."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qsl, urlsplit


@dataclass
class Call:
    method: str
    path: str
    query: dict[str, str]
    headers: dict[str, str]
    body: Any


Answer = tuple[int, Any] | tuple[int, Any, dict[str, str]]


@dataclass
class Upstream:
    url: str = ""
    calls: list[Call] = field(default_factory=list)
    handler: Callable[[Call], Answer] = lambda call: (200, {})


@contextmanager
def upstream(handler: Callable[[Call], Answer]) -> Iterator[Upstream]:
    state = Upstream(handler=handler)

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _serve(self) -> None:
            length = int(self.headers.get("content-length") or 0)
            raw = self.rfile.read(length)
            parts = urlsplit(self.path)
            call = Call(
                self.command, parts.path, dict(parse_qsl(parts.query, keep_blank_values=True)),
                {k.lower(): v for k, v in self.headers.items()}, json.loads(raw) if raw else None,
            )  # fmt: skip
            state.calls.append(call)
            status, body, *extra = state.handler(call)
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            headers = {"Content-Type": "application/json", **(extra[0] if extra else {})}
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = _serve

        def log_message(self, *args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
    thread.start()
    state.url = f"http://127.0.0.1:{server.server_port}"
    try:
        yield state
    finally:
        server.shutdown()
        server.server_close()


def model_reply(kind: str, answer: Any) -> dict[str, Any]:
    """The answer wrapped the way each provider wraps it."""
    text = answer if isinstance(answer, str) else json.dumps(answer)
    return {
        "openai": {
            "id": "chat_1",
            "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": text}}],
            "usage": {"prompt_tokens": 11, "completion_tokens": 7},
        },
        "openai_responses": {
            "id": "resp_1",
            "status": "completed",
            "output": [
                {"type": "reasoning", "summary": []},
                {"type": "message", "content": [{"type": "output_text", "text": text}]},
            ],
            "usage": {"input_tokens": 11, "output_tokens": 7},
        },
        "anthropic": {
            "id": "msg_1",
            "stop_reason": "end_turn",
            "content": [{"type": "thinking", "thinking": "..."}, {"type": "text", "text": text}],
            "usage": {"input_tokens": 11, "output_tokens": 7},
        },
        "gemini": {
            "responseId": "gem_1",
            "candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": text}]}}],
            "usageMetadata": {"promptTokenCount": 11, "candidatesTokenCount": 7},
        },
        "http": {"result": {"answers": [text]}, "tokens": {"input_tokens": 11, "output_tokens": 7}},
    }[kind]
