"""Reading records from APIs of different shapes."""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Any

import pytest

from prism_studio.core.config import Settings
from prism_studio.core.errors import AppError, Invalid, UpstreamError
from prism_studio.net.outbound import OutboundClient
from prism_studio.net.templates import fill, fill_url, read_path
from prism_studio.sources.fetch import SourceSpec, fetch, validate_options
from tests.upstream import Call, upstream

ROWS = [{"id": i, "actual": i % 2, "meta": {"pred": 1, "tags": ["a"]}} for i in range(7)]


def get(tmp_path: Path, url: str, secret: str = "", inputs: dict[str, str] | None = None, **options: Any):
    outbound = OutboundClient(Settings(data_dir=tmp_path, _env_file=None))
    return fetch(outbound, SourceSpec(url, secret, options), inputs or {}, max_bytes=1_000_000)


def test_a_list_becomes_a_table(tmp_path: Path) -> None:
    with upstream(lambda call: (200, ROWS)) as server:
        found = get(tmp_path, server.url)
        assert found.extension == ".csv"
        assert found.record_count == 7
        assert found.content.decode().splitlines()[:2] == ["id,actual,meta.pred,meta.tags", '0,0,1,"[""a""]"']


def test_fields_can_be_renamed(tmp_path: Path) -> None:
    mapping = {"y_true": "actual", "y_pred": "meta.pred"}
    with upstream(lambda call: (200, {"data": {"items": ROWS}})) as server:
        found = get(tmp_path, server.url, records_path="data.items", field_map=mapping)
        assert found.content.decode().splitlines()[:3] == ["y_true,y_pred", "0,1", "1,1"]
        with pytest.raises(Invalid, match=r"meta\.nope"):
            get(tmp_path, server.url, records_path="data.items", field_map={"y_true": "meta.nope"})


def test_one_object_stays_json(tmp_path: Path) -> None:
    with upstream(lambda call: (200, {"run": {"registered_runs": ["a"], "reported_runs": []}})) as server:
        found = get(tmp_path, server.url, records_path="run")
        assert found.extension == ".json"
        assert found.fields == ["registered_runs", "reported_runs"]


def test_csv_and_text_replies(tmp_path: Path) -> None:
    with upstream(lambda call: (200, b"a,b\n1,2\n", {"Content-Type": "text/csv; charset=utf-8"})) as server:
        found = get(tmp_path, server.url)
        assert (found.extension, found.record_count, found.fields) == (".csv", 1, ["a", "b"])
    with upstream(lambda call: (200, b"Methods.", {"Content-Type": "text/plain"})) as server:
        assert get(tmp_path, server.url).extension == ".txt"


def _paged(kind: str):
    def answer(call: Call) -> Any:
        size = int(call.query.get("limit", 3))
        if kind == "page":
            start = (int(call.query["page"]) - 1) * size
        elif kind == "cursor":
            start = int(call.query.get("cursor", 0))
        else:
            start = int(call.query.get("offset", 0))
        body: dict[str, Any] = {"results": ROWS[start : start + size]}
        more = start + size < len(ROWS)
        if kind == "cursor":
            body["next_cursor"] = str(start + size) if more else None
        if kind == "next_url":
            body["next"] = f"/items?limit={size}&offset={start + size}" if more else None
        link = f'</items?limit={size}&offset={start + size}>; rel="next"' if more and kind == "link_header" else ""
        return 200, body, {"Link": link}

    return answer


@pytest.mark.parametrize("kind", ["page", "offset", "cursor", "next_url", "link_header"])
def test_every_kind_of_paging(tmp_path: Path, kind: str) -> None:
    with upstream(_paged(kind)) as server:
        found = get(tmp_path, f"{server.url}/items", pagination=kind, page_size=3, records_path="results")
        assert found.record_count == 7
        assert found.complete
        ids = [line.split(",")[0] for line in found.content.decode().splitlines()[1:]]
        assert ids == [str(i) for i in range(7)]


def test_a_page_limit_is_reported(tmp_path: Path) -> None:
    with upstream(_paged("offset")) as server:
        found = get(tmp_path, server.url, pagination="offset", page_size=2, max_pages=2, records_path="results")
        assert (found.record_count, found.complete) == (4, False)


def test_an_api_that_ignores_paging_does_not_create_duplicates(tmp_path: Path) -> None:
    with upstream(lambda call: (200, ROWS)) as server:
        assert get(tmp_path, server.url, pagination="page").record_count == 7


def test_credentials(tmp_path: Path) -> None:
    with upstream(lambda call: (200, ROWS)) as server:
        get(tmp_path, server.url, "s3cret", auth="bearer")
        get(tmp_path, server.url, "s3cret", auth="header", auth_name="X-Lab-Key")
        get(tmp_path, server.url, "s3cret", auth="query", auth_name="key")
        get(tmp_path, server.url, "me:pw", auth="basic")
        first, second, third, fourth = server.calls
        assert first.headers["authorization"] == "Bearer s3cret"
        assert second.headers["x-lab-key"] == "s3cret"
        assert third.query == {"key": "s3cret"}
        assert fourth.headers["authorization"] == "Basic " + base64.b64encode(b"me:pw").decode()
        with pytest.raises(Invalid, match="credential"):
            get(tmp_path, server.url, auth="bearer")


def test_the_credential_never_follows_a_link_to_another_server(tmp_path: Path) -> None:
    with (
        upstream(lambda call: (200, ROWS)) as other,
        upstream(lambda call: (200, {"results": ROWS, "next": f"{other.url}/steal"})) as server,
    ):
        with pytest.raises(UpstreamError, match="different server"):
            get(tmp_path, server.url, "s3cret", auth="bearer", pagination="next_url", records_path="results")
        assert other.calls == []


def test_inputs_fill_the_url_safely(tmp_path: Path) -> None:
    with upstream(lambda call: (200, ROWS)) as server:
        get(tmp_path, f"{server.url}/runs/{{{{run_id}}}}/rows", inputs={"run_id": "../../admin?x=1#"})
        assert server.calls[0].path == "/runs/..%2F..%2Fadmin%3Fx%3D1%23/rows"
        get(
            tmp_path, server.url, inputs={"day": "2026-01-01"}, method="POST",
            body={"filter": {"day": "{{day}}"}, "n": 5},
        )  # fmt: skip
        assert server.calls[1].body == {"filter": {"day": "2026-01-01"}, "n": 5}
        with pytest.raises(Invalid, match="run_id"):
            get(tmp_path, f"{server.url}/{{{{run_id}}}}")


@pytest.mark.parametrize(("status", "expected"), [(401, "credential"), (404, "URL"), (500, "HTTP 500")])
def test_api_errors(tmp_path: Path, status: int, expected: str) -> None:
    with upstream(lambda call: (status, {})) as server, pytest.raises(UpstreamError, match=expected):
        get(tmp_path, server.url)


def test_empty_and_wrong_replies(tmp_path: Path) -> None:
    with upstream(lambda call: (200, [])) as server, pytest.raises(Invalid, match="no records"):
        get(tmp_path, server.url)
    page = (200, b"<html>", {"Content-Type": "application/json"})
    with upstream(lambda call: page) as server, pytest.raises(UpstreamError, match="not JSON"):
        get(tmp_path, server.url)
    with upstream(lambda call: (200, {"a": 1})) as server, pytest.raises(Invalid, match="nothing at"):
        get(tmp_path, server.url, records_path="b.c")


def test_configuration_mistakes() -> None:
    for url, options in [
        ("https://{{host}}/x", {}),
        ("https://a.example/", {"auth": "magic"}),
        ("https://a.example/", {"pagination": "infinite"}),
        ("https://a.example/", {"method": "DELETE"}),
        ("https://a.example/", {"headers": "X: 1"}),
        ("https://a.example/", {"page_size": "many"}),
        ("https://a.example/", {"max_pages": 10**9}),
    ]:
        with pytest.raises(AppError):
            validate_options(url, options)


def test_templates() -> None:
    assert fill({"a": "{{n}}", "b": "x{{n}}"}, {"n": 5}) == {"a": 5, "b": "x5"}
    assert fill_url("https://x/{{a}}", {"a": "é/"}) == "https://x/%C3%A9%2F"
    assert read_path({"a": [{"b": 1}, {"b": 2}]}, "a[-1].b") == 2
    assert read_path({"a": 1}, "") == {"a": 1}
    assert read_path({}, "a.b", None) is None
