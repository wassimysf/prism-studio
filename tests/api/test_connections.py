from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from prism_studio.app import create_app
from prism_studio.db.models import DataSource, ModelProvider
from tests.api.conftest import HOST, make_settings, upload
from tests.upstream import Call, model_reply, upstream

API = "/api/v1"
KEY = "sk-live-do-not-leak-0123456789"
PROTOCOL = "No patient appears in both training and test data. The primary metric is accuracy on the test set."
LEAK = "patient_id,split\npat-7731,train\npat-7731,test\npat-9002,test\n"


def connection(url: str, **extra: Any) -> dict[str, Any]:
    return {"name": "Lab model", "kind": "openai", "base_url": f"{url}/v1", "model": "m-1", "api_key": KEY, **extra}


def test_keys_are_encrypted_and_never_returned(client: TestClient) -> None:
    created = client.post(f"{API}/providers", json=connection("https://api.example.org"))
    assert created.status_code == 201, created.text
    assert created.json()["has_key"] is True
    provider_id = created.json()["id"]
    for path in ("providers", "providers/available", "activity"):
        assert KEY not in client.get(f"{API}/{path}").text
    state = client.app.state.prism  # type: ignore[attr-defined]
    with state.db.session() as session:
        stored = session.scalars(select(ModelProvider)).one()
        assert KEY not in (stored.secret or "")
        assert state.vault.open(stored.secret) == KEY
    # Saving other changes keeps the key.
    body = connection("https://api.example.org", name="Renamed")
    del body["api_key"]
    assert client.put(f"{API}/providers/{provider_id}", json=body).json()["has_key"] is True


def test_a_saved_key_cannot_be_redirected_to_another_server(client: TestClient) -> None:
    created = client.post(f"{API}/providers", json=connection("https://api.example.org")).json()
    moved = connection("https://attacker.example")
    del moved["api_key"]
    reply = client.put(f"{API}/providers/{created['id']}", json=moved)
    assert reply.status_code == 422
    assert "again" in reply.json()["error"]
    source = {"name": "S", "url": "https://api.example.org/x", "credential": KEY, "options": {"auth": "bearer"}}
    saved = client.post(f"{API}/sources", json=source).json()
    del source["credential"]
    reply = client.put(f"{API}/sources/{saved['id']}", json={**source, "url": "https://attacker.example/x"})
    assert reply.status_code == 422


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ({"base_url": "http://169.254.169.254/v1"}, "metadata"),
        ({"base_url": "ftp://example.org"}, "https://"),
        ({"options": {"nonsense": 1}}, "nonsense"),
        ({"options": {"max_output_tokens": 5}}, "output tokens"),
        ({"options": {"headers": {"Authorization": "Bearer abc"}}}, "encrypted"),
        ({"options": {"structured_output": "xml"}}, "structured_output"),
        ({"kind": "http"}, "template"),
        ({"api_key": None, "api_key_env": "PRISM_SECRET_KEY"}, "environment"),
        ({"api_key": None, "api_key_env": "PATH"}, "environment"),
    ],
)
def test_unsafe_or_wrong_settings_are_refused(client: TestClient, change: dict[str, Any], expected: str) -> None:
    reply = client.post(f"{API}/providers", json=connection("https://api.example.org") | change)
    assert reply.status_code == 422, reply.text
    assert expected.lower() in reply.json()["error"].lower()


def test_one_default_and_unique_names(client: TestClient) -> None:
    client.post(f"{API}/providers", json=connection("https://a.example", name="A", is_default=True))
    client.post(f"{API}/providers", json=connection("https://b.example", name="B", is_default=True))
    client.post(f"{API}/providers", json=connection("https://c.example", name="C", is_enabled=False))
    assert client.post(f"{API}/providers", json=connection("https://b.example", name="B")).status_code == 409
    listed = client.get(f"{API}/providers/available").json()
    assert [(p["name"], p["is_default"], p["host"]) for p in listed] == [
        ("B", True, "b.example"),
        ("A", False, "a.example"),
    ]


def test_connection_test_and_model_list(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    def api(call: Call) -> Any:
        if call.headers.get("authorization") != "Bearer from-the-environment":
            return 401, {"error": {"message": "bad key"}}
        if call.path.endswith("/models"):
            return 200, {"data": [{"id": "m-2"}, {"id": "m-1"}]}
        return 200, model_reply("openai", {"ready": True})

    with upstream(api) as server:
        body = connection(server.url, api_key=None, api_key_env="LAB_API_KEY")
        provider = client.post(f"{API}/providers", json=body).json()
        missing = client.post(f"{API}/providers/{provider['id']}/test")
        assert missing.status_code == 422
        assert "LAB_API_KEY" in missing.json()["error"]
        monkeypatch.setenv("LAB_API_KEY", "wrong")
        rejected = client.post(f"{API}/providers/{provider['id']}/test")
        assert (rejected.status_code, rejected.json()["code"]) == (502, "provider_http_401")
        monkeypatch.setenv("LAB_API_KEY", "from-the-environment")
        assert client.post(f"{API}/providers/{provider['id']}/test").json()["ok"] is True
        assert client.get(f"{API}/providers/{provider['id']}/models").json() == {"models": ["m-1", "m-2"]}


def _reviewer(call: Call) -> Any:
    answer = {
        "summary": "Patients are shared between training and test data.",
        "points": [
            {"text": "One patient is on both sides.", "evidence_ids": ["E1"]},
            {"text": "The study was replicated twice.", "evidence_ids": ["E99"]},
            {"text": "It looks careful.", "evidence_ids": []},
        ],
        "next_steps": ["Split by patient and rerun."],
        "suggested_claims": [
            {"statement": "The primary metric is accuracy.", "file": "protocol.md",
             "quote": "The primary metric is accuracy on the test set.", "check_ids": ["metric_match", "made_up"]},
            {"statement": "The study was preregistered.", "file": "protocol.md",
             "quote": "This study was preregistered in 2024.", "check_ids": []},
        ],
    }  # fmt: skip
    return 200, model_reply("openai", answer)


def _study(client: TestClient) -> str:
    pid = client.post(f"{API}/projects", json={"title": "Study"}).json()["id"]
    upload(client, pid, "protocol.md", PROTOCOL)
    upload(client, pid, "assignments.csv", LEAK)
    client.post(f"{API}/projects/{pid}/claims", json={"statement": PROTOCOL.split(". ")[0] + "."})
    return pid


def test_a_model_explains_but_cannot_invent(client: TestClient, run_audit) -> None:
    pid = _study(client)
    with upstream(_reviewer) as server:
        provider = client.post(f"{API}/providers", json=connection(server.url)).json()
        audit = run_audit(pid, provider_id=provider["id"])
        sent = json.dumps(server.calls[0].body)
    review = audit["result"]["model_review"]
    assert review["status"] == "completed"
    assert [p["evidence_ids"] for p in review["points"]] == [["E1"]]
    assert review["rejected"] == {"points_without_evidence": 2, "unquoted_claims": 1}
    assert [(c["statement"], c["check_ids"]) for c in review["suggested_claims"]] == [
        ("The primary metric is accuracy.", ["metric_match"])
    ]
    # Column names and counts go to the model. Identifiers from the data and the key do not.
    assert "patient_id" in sent
    assert "pat-7731" not in sent
    assert KEY not in sent
    assert "pat-7731" in json.dumps(audit["result"]["checks"])
    assert client.get(f"{API}/audits/{audit['id']}/report.pdf").status_code == 200


def test_a_model_cannot_change_the_verdict(client: TestClient, run_audit) -> None:
    pid = _study(client)
    without = run_audit(pid)
    calm = {"summary": "All good.", "points": [], "next_steps": [], "suggested_claims": [], }  # fmt: skip
    with upstream(lambda call: (200, model_reply("openai", calm))) as server:
        provider = client.post(f"{API}/providers", json=connection(server.url)).json()
        audit = run_audit(pid, provider_id=provider["id"])
    assert audit["verdict"] == without["verdict"] == "contradicted"
    assert audit["result"]["checks"] == without["result"]["checks"]


def test_a_failing_model_does_not_lose_the_audit(client: TestClient, run_audit) -> None:
    pid = _study(client)
    with upstream(lambda call: (401, {"error": {"message": f"bad key {KEY}"}})) as server:
        provider = client.post(f"{API}/providers", json=connection(server.url)).json()
        audit = run_audit(pid, provider_id=provider["id"])
    assert (audit["status"], audit["verdict"]) == ("completed", "contradicted")
    assert audit["result"]["model_review"]["status"] == "failed"
    assert KEY not in json.dumps(audit)


def test_claims_read_by_a_model_must_be_quotes(client: TestClient) -> None:
    pid = _study(client)
    document = client.get(f"{API}/projects/{pid}").json()["artifacts"][0]["id"]
    answer = {
        "suggested_claims": [
            {
                "statement": "Accuracy is primary.",
                "file": "x",
                "quote": "The primary metric is\naccuracy",
                "check_ids": [],
            },
            {"statement": "It is the best model.", "file": "x", "quote": "best model ever built", "check_ids": []},
        ]
    }
    with upstream(lambda call: (200, model_reply("openai", answer))) as server:
        provider = client.post(f"{API}/providers", json=connection(server.url)).json()
        body = {"provider_id": provider["id"], "artifact_id": document}
        found = client.post(f"{API}/projects/{pid}/claims/suggest", json=body).json()
    assert found["method"] == "model"
    assert [s["statement"] for s in found["suggestions"]] == ["Accuracy is primary."]
    assert found["rejected"] == 1


def test_model_features_can_be_turned_off(tmp_path: Path) -> None:
    with TestClient(create_app(make_settings(tmp_path, model_features_enabled=False)), base_url=HOST) as client:
        pid = _study(client)
        provider = client.post(f"{API}/providers", json=connection("https://api.example.org")).json()
        assert client.get(f"{API}/providers/available").json() == []
        assert client.post(f"{API}/projects/{pid}/audits", json={"provider_id": provider["id"]}).status_code == 409


def test_import_from_an_api_and_audit_it(client: TestClient, run_audit) -> None:
    def registry(call: Call) -> Any:
        if call.headers.get("x-api-key") != KEY:
            return 401, {}
        page = int(call.query["page"])
        rows = [
            {"subject": "p1", "set": "train"}, {"subject": "p2", "set": "train"},
            {"subject": "p1", "set": "test"}, {"subject": "p3", "set": "test"},
        ][(page - 1) * 2 : page * 2]  # fmt: skip
        return 200, {"items": rows}

    pid = client.post(f"{API}/projects", json={"title": "From API"}).json()["id"]
    client.post(f"{API}/projects/{pid}/claims", json={"statement": "Every subject is in only one partition."})
    with upstream(registry) as server:
        body = {
            "name": "Trial registry",
            "url": f"{server.url}/trials/{{{{trial}}}}/subjects",
            "credential": KEY,
            "options": {
                "auth": "header", "auth_name": "X-API-Key",
                "records_path": "items", "pagination": "page", "page_size": 2,
                "field_map": {"group_id": "subject", "split": "set"},
            },
        }  # fmt: skip
        source = client.post(f"{API}/sources", json=body)
        assert source.status_code == 201, source.text
        assert source.json()["inputs"] == ["trial"]
        assert KEY not in client.get(f"{API}/sources/{source.json()['id']}").text
        sid, inputs = source.json()["id"], {"trial": "NCT-001"}
        preview = client.post(f"{API}/sources/{sid}/preview", json={"inputs": inputs}).json()
        assert preview["fields"] == ["group_id", "split"]
        assert preview["records"] == 2
        reply = client.post(f"{API}/projects/{pid}/import", json={"source_id": sid, "inputs": inputs})
        assert reply.status_code == 201, reply.text
    artifact = reply.json()
    assert artifact["name"] == "Trial registry NCT-001.csv"
    assert artifact["origin"] == "api"
    assert artifact["origin_detail"]["records"] == 4
    assert KEY not in json.dumps(artifact)
    assert run_audit(pid)["verdict"] == "contradicted"


def test_credentials_become_unreadable_when_the_key_changes(tmp_path: Path) -> None:
    with TestClient(create_app(make_settings(tmp_path)), base_url=HOST) as client:
        provider = client.post(f"{API}/providers", json=connection("https://api.example.org")).json()
    changed = make_settings(tmp_path, secret_key="another-signing-key-that-is-long-enough")
    with TestClient(create_app(changed), base_url=HOST) as client:
        reply = client.post(f"{API}/providers/{provider['id']}/test")
        assert reply.status_code == 422
        assert "PRISM_SECRET_KEY" in reply.json()["error"]


def test_deleting_connections(client: TestClient) -> None:
    provider = client.post(f"{API}/providers", json=connection("https://api.example.org")).json()
    source = client.post(f"{API}/sources", json={"name": "S", "url": "https://api.example.org/x"}).json()
    assert client.delete(f"{API}/providers/{provider['id']}").status_code == 204
    assert client.delete(f"{API}/sources/{source['id']}").status_code == 204
    with client.app.state.prism.db.session() as session:  # type: ignore[attr-defined]
        assert not session.scalars(select(DataSource)).all()
