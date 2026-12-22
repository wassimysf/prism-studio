"""Read records from any HTTP API and turn them into a file the audit engine understands."""

from __future__ import annotations

import base64
import csv
import io
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin, urlsplit

from prism_studio.core.errors import Invalid, UpstreamError
from prism_studio.net.outbound import OutboundClient, OutboundRequest, Reply
from prism_studio.net.templates import fill, fill_url, placeholders, read_path

AUTH_KINDS = ("none", "bearer", "header", "query", "basic")
PAGE_KINDS = ("none", "page", "offset", "cursor", "next_url", "link_header")
FORMATS = ("auto", "json", "csv", "text")
MAX_PAGES = 1000


@dataclass(frozen=True)
class SourceSpec:
    url: str
    secret: str = ""
    options: Mapping[str, Any] = field(default_factory=dict)

    def option(self, name: str, default: Any = "") -> Any:
        value = self.options.get(name)
        return default if value in (None, "") else value

    @property
    def inputs(self) -> list[str]:
        """Names the person fills in each time, such as ``{{run_id}}`` in the URL."""
        found = placeholders(self.url) | placeholders(self.option("query", {}))
        return sorted(found | placeholders(self.option("body", {})))


@dataclass
class Fetched:
    extension: str
    content: bytes
    record_count: int | None
    pages: int
    complete: bool
    fields: list[str]


def fetch(
    outbound: OutboundClient, spec: SourceSpec, inputs: Mapping[str, str], *, max_bytes: int, preview: bool = False
) -> Fetched:
    missing = [name for name in spec.inputs if not str(inputs.get(name, "")).strip()]
    if missing:
        raise Invalid(f"Enter a value for: {', '.join(missing)}.")
    reader = _Reader(outbound, spec, inputs, max_bytes)
    first = reader.get(reader.first_request())
    kind = _format(spec, first)
    if kind == "csv":
        text = _decode(first)
        header = next(csv.reader(io.StringIO(text)), [])
        rows = max(sum(1 for _ in csv.reader(io.StringIO(text))) - 1, 0)
        return Fetched(".csv", text.encode(), rows, 1, True, header)
    if kind == "text":
        return Fetched(".txt", _decode(first).encode(), None, 1, True, [])

    document = first.json()
    records = _records(document, str(spec.option("records_path")))
    if records is None:  # a single object, such as a model card or run summary
        chosen = read_path(document, str(spec.option("records_path")))
        body = json.dumps(chosen, indent=2, ensure_ascii=False)
        return Fetched(".json", body.encode(), None, 1, True, sorted(chosen) if isinstance(chosen, dict) else [])

    if not records:
        raise Invalid("The API returned no records.")
    pages, complete, reply = 1, True, first
    limit = 1 if preview else min(int(spec.option("max_pages", 100)), MAX_PAGES)
    while following := reader.next_request(reply, document, len(records), pages):
        if pages >= limit:
            complete = False
            break
        previous, reply = reply, reader.get(following)
        if reply.body == previous.body:  # the API ignores the page setting; do not import duplicates
            break
        document = reply.json()
        batch = _records(document, str(spec.option("records_path"))) or []
        if not batch:
            break
        records.extend(batch)
        pages += 1
    table, names = _table(records, spec.option("field_map", {}))
    return Fetched(".csv", table.encode(), len(records), pages, complete, names)


class _Reader:
    def __init__(self, outbound: OutboundClient, spec: SourceSpec, inputs: Mapping[str, str], max_bytes: int) -> None:
        self._outbound, self._spec, self._inputs = outbound, spec, inputs
        self._left = max_bytes
        self._origin = urlsplit(spec.url)[:2]
        self._size = int(spec.option("page_size", 0) or 0)
        self._kind = str(spec.option("pagination", "none"))

    def _build(self, url: str, params: dict[str, str]) -> OutboundRequest:
        spec = self._spec
        headers = {str(k): str(v) for k, v in spec.option("headers", {}).items()}
        auth, name = str(spec.option("auth", "none")), str(spec.option("auth_name"))
        if auth != "none" and not spec.secret:
            raise Invalid("This data source needs a credential.")
        if auth == "bearer":
            headers["Authorization"] = f"Bearer {spec.secret}"
        elif auth == "basic":
            headers["Authorization"] = "Basic " + base64.b64encode(spec.secret.encode()).decode()
        elif auth == "header":
            headers[name or "X-API-Key"] = spec.secret
        elif auth == "query":
            params = {**params, name or "api_key": spec.secret}
        method = str(spec.option("method", "GET"))
        body = fill(spec.option("body", {}), self._inputs) if method == "POST" else None
        return OutboundRequest(method, url, headers, params, body, carries_secret=auth != "none")

    def _base(self) -> tuple[str, dict[str, str]]:
        params = {str(k): str(fill(v, self._inputs)) for k, v in self._spec.option("query", {}).items()}
        if self._size and self._kind != "none":
            params[str(self._spec.option("size_param", "limit"))] = str(self._size)
        return fill_url(self._spec.url, self._inputs), params

    def first_request(self) -> OutboundRequest:
        url, params = self._base()
        if self._kind == "page":
            params[str(self._spec.option("page_param", "page"))] = str(self._spec.option("first_page", 1))
        elif self._kind == "offset":
            params[str(self._spec.option("page_param", "offset"))] = "0"
        return self._build(url, params)

    def next_request(self, reply: Reply, document: Any, seen: int, pages: int) -> OutboundRequest | None:
        spec, kind = self._spec, self._kind
        if kind in {"next_url", "link_header"}:
            if kind == "next_url":
                target = read_path(document, str(spec.option("cursor_path", "next")), None)
            else:
                match = re.search(r'<([^>]+)>\s*;[^,]*rel="?next"?', reply.headers.get("link", ""))
                target = match.group(1) if match else None
            if not target:
                return None
            url = urljoin(self._base()[0], str(target))
            if urlsplit(url)[:2] != self._origin:  # never carry the credential to another server
                raise UpstreamError("The next page is on a different server, so PRISM stopped.")
            return self._build(url, {})
        url, params = self._base()
        if kind == "cursor":
            cursor = read_path(document, str(spec.option("cursor_path", "next_cursor")), None)
            if cursor in (None, "", False):
                return None
            params[str(spec.option("page_param", "cursor"))] = str(cursor)
        elif kind == "page":
            params[str(spec.option("page_param", "page"))] = str(int(spec.option("first_page", 1)) + pages)
        elif kind == "offset":
            params[str(spec.option("page_param", "offset"))] = str(seen)
        else:
            return None
        return self._build(url, params)

    def get(self, request: OutboundRequest) -> Reply:
        if self._left <= 0:
            raise UpstreamError("The API returned more data than the upload limit allows.")
        reply = self._outbound.send(request, max_bytes=self._left)
        self._left -= len(reply.body)
        if not reply.ok:
            hint = {401: " Check the credential.", 403: " Check the credential.", 404: " Check the URL."}
            raise UpstreamError(f"The API answered with HTTP {reply.status}.{hint.get(reply.status, '')}")
        return reply


def _format(spec: SourceSpec, reply: Reply) -> str:
    chosen = str(spec.option("format", "auto"))
    if chosen != "auto":
        return chosen
    content_type = reply.headers.get("content-type", "").lower()
    if "json" in content_type:
        return "json"
    if "csv" in content_type:
        return "csv"
    return "json" if reply.body.lstrip()[:1] in (b"{", b"[") else "text"


def _decode(reply: Reply) -> str:
    try:
        return reply.body.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise UpstreamError("The API returned a file that is not UTF-8 text.") from exc


def _records(document: Any, path: str) -> list[dict[str, Any]] | None:
    """The list of records at ``path``, or ``None`` when the document is one object."""
    chosen = read_path(document, path)
    if isinstance(chosen, dict) and not path:
        lists = [k for k, v in chosen.items() if isinstance(v, list) and v and all(isinstance(r, dict) for r in v)]
        if len(lists) == 1 and set(chosen) & {"count", "total", "next", "next_cursor", "page", "has_more", "links"}:
            chosen = chosen[lists[0]]  # the usual {"results": [...], "next": ...} envelope
    if not isinstance(chosen, list):
        return None
    if not all(isinstance(record, dict) for record in chosen):
        return None
    return list(chosen)


def _flatten(record: Mapping[str, Any], prefix: str = "") -> dict[str, Any]:
    flat: dict[str, Any] = {}
    for key, value in record.items():
        if isinstance(value, Mapping):
            flat.update(_flatten(value, f"{prefix}{key}."))
        else:
            flat[f"{prefix}{key}"] = json.dumps(value) if isinstance(value, list) else value
    return flat


def _table(records: list[dict[str, Any]], field_map: Mapping[str, str]) -> tuple[str, list[str]]:
    if field_map:
        names = [str(name) for name in field_map]
        rows = [[_cell(read_path(r, str(path), None)) for path in field_map.values()] for r in records]
        for name, path, column in zip(names, field_map.values(), zip(*rows, strict=True), strict=True):
            if not any(column):
                raise Invalid(f"No record has a value at “{path}” for the column “{name}”.")
    else:
        flat = [_flatten(record) for record in records]
        names = list(dict.fromkeys(key for record in flat for key in record))
        rows = [[_cell(record.get(name)) for name in names] for record in flat]
    stream = io.StringIO()
    writer = csv.writer(stream, lineterminator="\n")
    writer.writerow(names)
    writer.writerows(rows)
    return stream.getvalue(), names


def _cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, dict | list):
        return json.dumps(value)
    return str(value)


def validate_options(url: str, options: Mapping[str, Any]) -> None:
    """Report configuration mistakes when the source is saved, not when it is first used."""
    if placeholders(urlsplit(url).netloc):
        raise Invalid("Placeholders can be used in the path and query, not in the host name.")
    for name, allowed in {"auth": AUTH_KINDS, "pagination": PAGE_KINDS, "format": FORMATS}.items():
        if options.get(name) and options[name] not in allowed:
            raise Invalid(f"{name} must be one of: {', '.join(allowed)}.")
    if str(options.get("method") or "GET") not in {"GET", "POST"}:
        raise Invalid("method must be GET or POST.")
    for name, most in {"page_size": 10_000, "max_pages": MAX_PAGES, "first_page": 1_000_000}.items():
        value = options.get(name)
        if value is not None and (type(value) is not int or not 0 <= value <= most):
            raise Invalid(f"{name} must be a whole number up to {most:,}.")
    for name in ("headers", "query", "field_map"):
        if options.get(name) and not isinstance(options[name], Mapping):
            raise Invalid(f"{name} must be a set of name and value pairs.")
