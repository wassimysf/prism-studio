"""Every provider format, against a server that answers the way the real API documents it."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from prism_studio.core.config import Settings
from prism_studio.core.errors import UpstreamError
from prism_studio.net.outbound import OutboundClient
from prism_studio.providers.adapters import ADAPTERS, PRESETS, ProviderSpec
from prism_studio.providers.client import ModelClient
from tests.upstream import Call, model_reply, upstream

SCHEMA = {
    "type": "object",
    "properties": {"ready": {"type": "boolean"}},
    "required": ["ready"],
    "additionalProperties": False,
}
OPTIONS: dict[str, dict[str, Any]] = {
    "http": {
        "body_template": {"m": "{{model}}", "in": [{"sys": "{{system}}", "text": "{{prompt}}"}], "shape": "{{schema}}"},
        "response_path": "result.answers.0",
        "usage_path": "tokens",
        "headers": {"X-Key": "Token {{api_key}}"},
    }
}
EXPECTED = {
    "openai": ("/v1/chat/completions", "authorization", "Bearer k-1"),
    "openai_responses": ("/v1/responses", "authorization", "Bearer k-1"),
    "anthropic": ("/v1/messages", "x-api-key", "k-1"),
    "gemini": ("/v1/models/some-model:generateContent", "x-goog-api-key", "k-1"),
    "http": ("/v1", "x-key", "Token k-1"),
}


def connect(tmp_path: Path, url: str, kind: str, **options: Any) -> ModelClient:
    outbound = OutboundClient(Settings(data_dir=tmp_path, _env_file=None))
    spec = ProviderSpec(kind, f"{url}/v1", "some-model", "k-1", {**OPTIONS.get(kind, {}), **options})
    return ModelClient(outbound, spec, sleep=lambda seconds: None)


@pytest.mark.parametrize("kind", list(ADAPTERS))
def test_request_and_reply(tmp_path: Path, kind: str) -> None:
    with upstream(lambda call: (200, model_reply(kind, {"ready": True}))) as server:
        client = connect(tmp_path, server.url, kind)
        assert client.ask("Task", {"note": "é"}, SCHEMA) == {"ready": True}
        call = server.calls[0]
        path, header, value = EXPECTED[kind]
        assert call.path == path
        assert call.headers[header] == value
        assert "k-1" not in str(call.body)
        assert client.calls[0]["input_tokens"] == 11
        assert client.calls[0]["output_tokens"] == 7


def test_wire_formats(tmp_path: Path) -> None:
    """The exact fields each API documents for schema-constrained output."""
    seen: dict[str, Any] = {}
    for kind in ADAPTERS:
        with upstream(lambda call, k=kind: (200, model_reply(k, {"ready": True}))) as server:
            connect(tmp_path, server.url, kind).ask("Task", {}, SCHEMA)
            seen[kind] = server.calls[0]
    assert seen["openai"].body["response_format"]["json_schema"]["schema"] == SCHEMA
    assert seen["openai"].body["max_tokens"] == 4096
    assert seen["openai_responses"].body["text"]["format"]["schema"] == SCHEMA
    assert seen["openai_responses"].body["store"] is False
    assert seen["anthropic"].body["output_config"]["format"] == {"type": "json_schema", "schema": SCHEMA}
    assert seen["anthropic"].headers["anthropic-version"]
    assert "temperature" not in seen["anthropic"].body
    assert seen["gemini"].body["generationConfig"]["responseFormat"]["text"]["schema"] == SCHEMA
    assert seen["http"].body["shape"] == SCHEMA
    assert seen["http"].body["m"] == "some-model"


def test_options_change_the_request(tmp_path: Path) -> None:
    with upstream(lambda call: (200, model_reply("openai", {"ready": True}))) as server:
        connect(
            tmp_path, server.url, "openai", token_limit_field="max_completion_tokens", max_output_tokens=900,
            auth_header="api-key", auth_scheme="", headers={"X-Team": "risk"}, query={"api-version": "v1"},
            extra_body={"reasoning_effort": "low"},
        ).ask("Task", {}, SCHEMA)  # fmt: skip
        call = server.calls[0]
        assert call.body["max_completion_tokens"] == 900
        assert "max_tokens" not in call.body
        assert call.body["reasoning_effort"] == "low"
        assert (call.headers["api-key"], call.headers["x-team"]) == ("k-1", "risk")
        assert "authorization" not in call.headers
        assert call.query == {"api-version": "v1"}


def test_servers_without_schema_support_get_a_simpler_request(tmp_path: Path) -> None:
    def old_server(call: Call) -> tuple[int, Any]:
        if call.body.get("response_format"):
            return 400, {"error": {"message": "unknown field response_format"}}
        return 200, model_reply("openai", 'Here you go:\n```json\n{"ready": true}\n```')

    with upstream(old_server) as server:
        client = connect(tmp_path, server.url, "openai")
        assert client.ask("Task", {}, SCHEMA) == {"ready": True}
        assert [c.body.get("response_format", {}).get("type") for c in server.calls] == [
            "json_schema",
            "json_object",
            None,
        ]
        assert client.calls[0]["structured_output"] == "prompt"
        assert '"additionalProperties": false' in server.calls[2].body["messages"][1]["content"]


def test_a_wrong_answer_is_corrected_once(tmp_path: Path) -> None:
    answers = [{"ready": "soon"}, {"ready": True}]
    with upstream(lambda call: (200, model_reply("openai", answers.pop(0)))) as server:
        assert connect(tmp_path, server.url, "openai").ask("Task", {}, SCHEMA) == {"ready": True}
        assert "rejected" in server.calls[1].body["messages"][1]["content"]


def test_a_persistently_wrong_answer_is_an_error_not_a_guess(tmp_path: Path) -> None:
    with (
        upstream(lambda call: (200, model_reply("openai", "I think so"))) as server,
        pytest.raises(UpstreamError) as caught,
    ):
        connect(tmp_path, server.url, "openai").ask("Task", {}, SCHEMA)
    assert caught.value.code == "model_invalid"


def test_temporary_failures_are_retried(tmp_path: Path) -> None:
    statuses = [503, 429]

    def flaky(call: Call) -> Any:
        if statuses:
            return statuses.pop(0), {}, {"Retry-After": "1"}
        return 200, model_reply("openai", {"ready": True})

    with upstream(flaky) as server:
        waits: list[float] = []
        client = connect(tmp_path, server.url, "openai")
        client._sleep = waits.append
        assert client.ask("Task", {}, SCHEMA) == {"ready": True}
        assert waits == [1.0, 1.0]


@pytest.mark.parametrize(
    ("status", "expected"), [(401, "rejected the API key"), (404, "model name"), (429, "quota"), (500, "HTTP 500")]
)
def test_refusals_are_explained_without_leaking_the_key(tmp_path: Path, status: int, expected: str) -> None:
    body = {"error": {"message": "Incorrect API key provided: sk-abcdefghijklmnopqrstuvwx. See the docs."}}
    with upstream(lambda call: (status, body)) as server, pytest.raises(UpstreamError) as caught:
        connect(tmp_path, server.url, "openai").ask("Task", {}, SCHEMA)
    assert expected in caught.value.message
    assert "sk-abc" not in caught.value.message
    assert "[removed]" in caught.value.message


@pytest.mark.parametrize(
    ("kind", "reply", "code"),
    [
        ("openai", {"choices": [{"finish_reason": "length", "message": {"content": "{"}}]}, "model_truncated"),
        ("openai", {"choices": [{"message": {"refusal": "No"}}]}, "model_refused"),
        ("openai", {"choices": []}, "upstream_error"),
        ("openai_responses", {"status": "incomplete", "output": []}, "model_truncated"),
        ("openai_responses", {"output": [{"content": [{"type": "refusal"}]}]}, "model_refused"),
        ("anthropic", {"stop_reason": "refusal", "content": []}, "model_refused"),
        ("anthropic", {"stop_reason": "max_tokens", "content": []}, "model_truncated"),
        ("gemini", {"promptFeedback": {"blockReason": "SAFETY"}}, "model_refused"),
        ("gemini", {"candidates": [{"finishReason": "MAX_TOKENS"}]}, "model_truncated"),
        ("gemini", {"candidates": []}, "upstream_error"),
    ],
)
def test_incomplete_answers(tmp_path: Path, kind: str, reply: Any, code: str) -> None:
    with upstream(lambda call: (200, reply)) as server, pytest.raises(UpstreamError) as caught:
        connect(tmp_path, server.url, kind).ask("Task", {}, SCHEMA)
    assert caught.value.code == code


def test_model_lists(tmp_path: Path) -> None:
    replies = {
        "openai": ({"data": [{"id": "b"}, {"id": "a"}]}, ["a", "b"]),
        "anthropic": ({"data": [{"id": "claude"}]}, ["claude"]),
        "gemini": (
            {
                "models": [
                    {"name": "models/pro", "supportedGenerationMethods": ["generateContent"]},
                    {"name": "models/embed", "supportedGenerationMethods": ["embedContent"]},
                ]
            },
            ["pro"],
        ),
    }
    for kind, (body, names) in replies.items():
        with upstream(lambda call, b=body: (200, b)) as server:
            assert connect(tmp_path, server.url, kind).list_models() == names
            assert server.calls[0].path == "/v1/models"


def test_presets_are_complete() -> None:
    assert len({p["id"] for p in PRESETS}) == len(PRESETS)
    for preset in PRESETS:
        assert preset["kind"] in ADAPTERS
        assert preset["base_url"] == "" or preset["base_url"].startswith(("https://", "http://localhost"))
