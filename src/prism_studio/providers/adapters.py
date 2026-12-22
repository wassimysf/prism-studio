"""Translate one structured-output request into each provider's wire format.

Adding a provider that speaks an existing format needs no code: choose the format and change the
base URL. A provider with its own format can be described with the ``http`` kind's templates.
"""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Any
from urllib.parse import quote

from prism_studio.core.errors import Invalid, UpstreamError
from prism_studio.net.outbound import OutboundRequest
from prism_studio.net.templates import fill, fill_text, fill_url, placeholders, read_path

# How the JSON shape is requested, from strictest to most widely supported.
STRUCTURED_MODES = ("json_schema", "json_object", "prompt")


@dataclass(frozen=True)
class ProviderSpec:
    kind: str
    base_url: str
    model: str
    secret: str = ""
    options: Mapping[str, Any] = field(default_factory=dict)

    @property
    def max_output_tokens(self) -> int:
        return int(self.options.get("max_output_tokens") or 4096)


@dataclass(frozen=True)
class Completion:
    text: str
    usage: dict[str, int | None]
    request_id: str = ""


def _join(base: str, path: str) -> str:
    return base.rstrip("/") + path


def _usage(source: Any, input_key: str, output_key: str) -> dict[str, int | None]:
    source = source if isinstance(source, Mapping) else {}

    def number(key: str) -> int | None:
        value = source.get(key)
        return int(value) if isinstance(value, int | float) else None

    return {"input_tokens": number(input_key), "output_tokens": number(output_key)}


class Adapter(ABC):
    modes: tuple[str, ...] = STRUCTURED_MODES
    default_auth: tuple[str, str] = ("Authorization", "Bearer")

    def headers(self, spec: ProviderSpec) -> dict[str, str]:
        headers = {str(k): str(v) for k, v in (spec.options.get("headers") or {}).items()}
        if spec.secret:
            name = str(spec.options.get("auth_header") or self.default_auth[0])
            scheme = spec.options.get("auth_scheme")
            prefix = self.default_auth[1] if scheme is None else str(scheme)
            headers[name] = f"{prefix} {spec.secret}".strip()
        return headers

    def _request(self, spec: ProviderSpec, path: str, body: Any = None) -> OutboundRequest:
        if body is not None:
            body = {**body, **(spec.options.get("extra_body") or {})}
        return OutboundRequest(
            "POST" if body is not None else "GET",
            _join(spec.base_url, path),
            headers=self.headers(spec),
            params={str(k): str(v) for k, v in (spec.options.get("query") or {}).items()},
            json_body=body,
            carries_secret=bool(spec.secret),
        )

    @abstractmethod
    def completion_request(
        self, spec: ProviderSpec, system: str, prompt: str, schema: dict[str, Any], mode: str
    ) -> OutboundRequest: ...

    @abstractmethod
    def read_completion(self, spec: ProviderSpec, reply: Any) -> Completion: ...

    def models_request(self, spec: ProviderSpec) -> OutboundRequest:
        return self._request(spec, "/models")

    def read_models(self, reply: Any) -> list[str]:
        entries = reply.get("data") or reply.get("models") or [] if isinstance(reply, Mapping) else reply
        names = [str(e.get("id") or e.get("name") or "") for e in entries if isinstance(e, Mapping)]
        return sorted({n for n in names if n})


class OpenAIChat(Adapter):
    """Chat Completions: OpenAI, Azure OpenAI, Mistral, Groq, OpenRouter, vLLM, Ollama and many more."""

    def completion_request(
        self, spec: ProviderSpec, system: str, prompt: str, schema: dict[str, Any], mode: str
    ) -> OutboundRequest:
        limit_field = str(spec.options.get("token_limit_field") or "max_tokens")
        body: dict[str, Any] = {
            "model": spec.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
            limit_field: spec.max_output_tokens,
        }
        if mode == "json_schema":
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "prism_result", "strict": True, "schema": schema},
            }
        elif mode == "json_object":
            body["response_format"] = {"type": "json_object"}
        return self._request(spec, "/chat/completions", body)

    def read_completion(self, spec: ProviderSpec, reply: Any) -> Completion:
        choice = read_path(reply, "choices.0", None)
        if not isinstance(choice, Mapping):
            raise UpstreamError("The model returned no answer.")
        message = choice.get("message") or {}
        if message.get("refusal"):
            raise UpstreamError("The model declined this request.", code="model_refused")
        if choice.get("finish_reason") == "length":
            raise UpstreamError(_TRUNCATED, code="model_truncated")
        content = message.get("content")
        if isinstance(content, list):  # some servers return content parts
            content = "".join(str(p.get("text", "")) for p in content if isinstance(p, Mapping))
        return Completion(
            str(content or ""),
            _usage(reply.get("usage"), "prompt_tokens", "completion_tokens"),
            str(reply.get("id") or ""),
        )


class OpenAIResponses(Adapter):
    """OpenAI's Responses API."""

    def completion_request(
        self, spec: ProviderSpec, system: str, prompt: str, schema: dict[str, Any], mode: str
    ) -> OutboundRequest:
        body: dict[str, Any] = {
            "model": spec.model,
            "instructions": system,
            "input": prompt,
            "max_output_tokens": spec.max_output_tokens,
            "store": False,
        }
        if mode == "json_schema":
            body["text"] = {"format": {"type": "json_schema", "name": "prism_result", "strict": True, "schema": schema}}
        elif mode == "json_object":
            body["text"] = {"format": {"type": "json_object"}}
        return self._request(spec, "/responses", body)

    def read_completion(self, spec: ProviderSpec, reply: Any) -> Completion:
        if not isinstance(reply, Mapping):
            raise UpstreamError("The model returned no answer.")
        if reply.get("status") == "incomplete":
            raise UpstreamError(_TRUNCATED, code="model_truncated")
        parts: list[str] = []
        for item in reply.get("output") or []:
            for content in (item.get("content") or []) if isinstance(item, Mapping) else []:
                if content.get("type") == "refusal":
                    raise UpstreamError("The model declined this request.", code="model_refused")
                if content.get("type") == "output_text":
                    parts.append(str(content.get("text", "")))
        return Completion(
            "".join(parts),
            _usage(reply.get("usage"), "input_tokens", "output_tokens"),
            str(reply.get("id") or ""),
        )


class Anthropic(Adapter):
    """Anthropic's Messages API."""

    modes = ("json_schema", "prompt")
    default_auth = ("x-api-key", "")

    def headers(self, spec: ProviderSpec) -> dict[str, str]:
        version = str(spec.options.get("api_version") or "2023-06-01")
        return {"anthropic-version": version, **super().headers(spec)}

    def completion_request(
        self, spec: ProviderSpec, system: str, prompt: str, schema: dict[str, Any], mode: str
    ) -> OutboundRequest:
        body: dict[str, Any] = {
            "model": spec.model,
            "max_tokens": spec.max_output_tokens,
            "system": system,
            "messages": [{"role": "user", "content": prompt}],
        }
        if mode == "json_schema":
            body["output_config"] = {"format": {"type": "json_schema", "schema": schema}}
        return self._request(spec, "/messages", body)

    def read_completion(self, spec: ProviderSpec, reply: Any) -> Completion:
        if not isinstance(reply, Mapping):
            raise UpstreamError("The model returned no answer.")
        if reply.get("stop_reason") == "refusal":
            raise UpstreamError("The model declined this request.", code="model_refused")
        if reply.get("stop_reason") == "max_tokens":
            raise UpstreamError(_TRUNCATED, code="model_truncated")
        blocks = reply.get("content") or []
        text = "".join(str(b.get("text", "")) for b in blocks if b.get("type") == "text")
        return Completion(text, _usage(reply.get("usage"), "input_tokens", "output_tokens"), str(reply.get("id") or ""))


class Gemini(Adapter):
    """Google's Gemini generateContent API."""

    default_auth = ("x-goog-api-key", "")

    def completion_request(
        self, spec: ProviderSpec, system: str, prompt: str, schema: dict[str, Any], mode: str
    ) -> OutboundRequest:
        config: dict[str, Any] = {"maxOutputTokens": spec.max_output_tokens}
        if mode == "json_schema":
            config["responseFormat"] = {"text": {"mimeType": "APPLICATION_JSON", "schema": schema}}
        elif mode == "json_object":
            config["responseMimeType"] = "application/json"
        body = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": config,
        }
        model = quote(spec.model.removeprefix("models/"), safe="")
        return self._request(spec, f"/models/{model}:generateContent", body)

    def read_completion(self, spec: ProviderSpec, reply: Any) -> Completion:
        if read_path(reply, "promptFeedback.blockReason", None):
            raise UpstreamError("The model declined this request.", code="model_refused")
        candidate = read_path(reply, "candidates.0", None)
        if not isinstance(candidate, Mapping):
            raise UpstreamError("The model returned no answer.")
        if candidate.get("finishReason") == "MAX_TOKENS":
            raise UpstreamError(_TRUNCATED, code="model_truncated")
        parts = read_path(candidate, "content.parts", None) or []
        text = "".join(str(p.get("text", "")) for p in parts if not p.get("thought"))
        return Completion(
            text,
            _usage(reply.get("usageMetadata"), "promptTokenCount", "candidatesTokenCount"),
            str(reply.get("responseId") or ""),
        )

    def models_request(self, spec: ProviderSpec) -> OutboundRequest:
        request = self._request(spec, "/models")
        return replace(request, params={**request.params, "pageSize": "1000"})

    def read_models(self, reply: Any) -> list[str]:
        return sorted(
            str(m.get("name", "")).removeprefix("models/")
            for m in (reply.get("models") or [])
            if "generateContent" in (m.get("supportedGenerationMethods") or ["generateContent"])
        )


class CustomHTTP(Adapter):
    """Any other JSON API, described by a body template and the path to the answer in the reply."""

    modes = ("prompt",)

    def headers(self, spec: ProviderSpec) -> dict[str, str]:
        custom = {str(k): str(v) for k, v in (spec.options.get("headers") or {}).items()}
        if any("api_key" in placeholders(v) for v in custom.values()):
            return {k: fill_text(v, {"api_key": spec.secret, "model": spec.model}) for k, v in custom.items()}
        return super().headers(spec)

    def completion_request(
        self, spec: ProviderSpec, system: str, prompt: str, schema: dict[str, Any], mode: str
    ) -> OutboundRequest:
        template = spec.options.get("body_template")
        if not isinstance(template, Mapping):
            raise Invalid("A custom API needs a JSON body template.")
        values = {
            "model": spec.model,
            "system": system,
            "prompt": prompt,
            "schema": schema,
            "max_output_tokens": spec.max_output_tokens,
        }
        return OutboundRequest(
            str(spec.options.get("method") or "POST"),
            fill_url(spec.base_url, {"model": spec.model}),
            headers=self.headers(spec),
            params={str(k): str(v) for k, v in (spec.options.get("query") or {}).items()},
            json_body=fill(template, values),
            carries_secret=bool(spec.secret),
        )

    def read_completion(self, spec: ProviderSpec, reply: Any) -> Completion:
        answer = read_path(reply, str(spec.options.get("response_path") or ""))
        if not isinstance(answer, str):
            answer = json.dumps(answer)
        usage_path = str(spec.options.get("usage_path") or "")
        usage = read_path(reply, usage_path, None) if usage_path else None
        return Completion(answer, _usage(usage, "input_tokens", "output_tokens"))

    def models_request(self, spec: ProviderSpec) -> OutboundRequest:
        raise Invalid("A custom API has no model list. Type the model name.")


_TRUNCATED = "The model ran out of output tokens. Raise “Max output tokens” for this connection."

ADAPTERS: dict[str, Adapter] = {
    "openai": OpenAIChat(),
    "openai_responses": OpenAIResponses(),
    "anthropic": Anthropic(),
    "gemini": Gemini(),
    "http": CustomHTTP(),
}

KIND_LABELS = {
    "openai": "OpenAI-compatible (Chat Completions)",
    "openai_responses": "OpenAI Responses",
    "anthropic": "Anthropic Messages",
    "gemini": "Google Gemini",
    "http": "Custom JSON API",
}

# Starting points for the connection form. Every field stays editable.
PRESETS: list[dict[str, Any]] = [
    {
        "id": "openai",
        "label": "OpenAI",
        "kind": "openai",
        "base_url": "https://api.openai.com/v1",
        "options": {"token_limit_field": "max_completion_tokens"},
    },
    {
        "id": "azure",
        "label": "Azure OpenAI",
        "kind": "openai",
        "base_url": "https://YOUR-RESOURCE.openai.azure.com/openai/v1",
        "options": {
            "token_limit_field": "max_completion_tokens",
            "auth_header": "api-key",
            "auth_scheme": "",
        },
        "hint": "Replace YOUR-RESOURCE. The model name is your deployment name.",
    },
    {
        "id": "anthropic",
        "label": "Anthropic",
        "kind": "anthropic",
        "base_url": "https://api.anthropic.com/v1",
        "options": {},
    },
    {
        "id": "gemini",
        "label": "Google Gemini",
        "kind": "gemini",
        "base_url": "https://generativelanguage.googleapis.com/v1beta",
        "options": {},
    },
    {
        "id": "mistral",
        "label": "Mistral",
        "kind": "openai",
        "base_url": "https://api.mistral.ai/v1",
        "options": {},
    },
    {
        "id": "groq",
        "label": "Groq",
        "kind": "openai",
        "base_url": "https://api.groq.com/openai/v1",
        "options": {},
    },
    {
        "id": "openrouter",
        "label": "OpenRouter",
        "kind": "openai",
        "base_url": "https://openrouter.ai/api/v1",
        "options": {},
    },
    {
        "id": "ollama",
        "label": "Ollama (on your own machine)",
        "kind": "openai",
        "base_url": "http://localhost:11434/v1",
        "options": {},
        "key_optional": True,
        "hint": "Runs locally, so no key is needed and nothing leaves your network.",
    },
    {
        "id": "compatible",
        "label": "Other OpenAI-compatible server",
        "kind": "openai",
        "base_url": "",
        "options": {},
        "key_optional": True,
        "hint": "vLLM, LM Studio, LiteLLM, a company gateway, or any server with /chat/completions.",
    },
    {
        "id": "custom",
        "label": "Custom JSON API",
        "kind": "http",
        "base_url": "",
        "key_optional": True,
        "options": {
            "body_template": {"model": "{{model}}", "input": "{{system}}\n\n{{prompt}}"},
            "response_path": "output.text",
        },
        "hint": "Describe the request body and where the answer sits in the reply.",
    },
]
