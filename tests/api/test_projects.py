from __future__ import annotations

import io
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader

from prism_studio.app import create_app
from tests.api.conftest import HOST, finished, make_settings, upload

LEAK = "group_id,split\na,train\nb,train\na,test\nc,test\n"
CLAIM = "No patient appears in both training and test data."


def test_a_new_server_is_empty(client: TestClient) -> None:
    """There is no sample content of any kind."""
    assert client.get("/api/v1/projects").json() == []
    assert client.get("/api/v1/sources").json() == []
    assert client.get("/api/v1/providers").json() == []


def test_project_life_cycle(client: TestClient) -> None:
    created = client.post("/api/v1/projects", json={"title": " Study ", "objective": "Check it"})
    assert created.status_code == 201
    pid = created.json()["id"]
    assert created.json()["title"] == "Study"
    client.put(f"/api/v1/projects/{pid}", json={"title": "Renamed", "objective": ""})
    assert client.get(f"/api/v1/projects/{pid}").json()["title"] == "Renamed"
    upload(client, pid, "s.csv", LEAK)
    claim = client.post(f"/api/v1/projects/{pid}/claims", json={"statement": CLAIM}).json()
    listed = client.get("/api/v1/projects").json()[0]
    assert (listed["files"], listed["claims"], listed["latest_audit"]) == (1, 1, None)
    assert claim["detected_checks"] == ["group_overlap"]
    assert client.delete(f"/api/v1/projects/{pid}").status_code == 204
    assert client.get(f"/api/v1/projects/{pid}").status_code == 404


def test_audit_from_upload_to_report(client: TestClient, project: str, run_audit) -> None:
    assert upload(client, project, "assignments.csv", LEAK).status_code == 201
    client.post(f"/api/v1/projects/{project}/claims", json={"statement": CLAIM})
    audit = run_audit(project)
    assert audit["status"] == "completed", audit["error"]
    assert audit["verdict"] == "contradicted"
    assert audit["strip"][0] == "contradiction"
    assert audit["result"]["claims"][0]["outcome"] == "contradicted"
    assert audit["result"]["model_review"] is None

    pdf = client.get(f"/api/v1/audits/{audit['id']}/report.pdf")
    assert pdf.headers["content-type"] == "application/pdf"
    text = "\n".join(page.extract_text() for page in PdfReader(io.BytesIO(pdf.content)).pages)
    assert "Contradicted by the records" in text
    assert "assignments.csv" in text
    assert audit["result"]["digest"][:20] in text.replace("\n", "")
    exported = client.get(f"/api/v1/audits/{audit['id']}/report.json").json()
    assert exported["result"] == audit["result"]
    assert client.get("/api/v1/projects").json()[0]["latest_audit"]["verdict"] == "contradicted"


def test_a_finished_audit_does_not_change_when_files_do(client: TestClient, project: str, run_audit) -> None:
    file_id = upload(client, project, "assignments.csv", LEAK).json()["id"]
    audit = run_audit(project)
    client.delete(f"/api/v1/projects/{project}/files/{file_id}")
    again = client.get(f"/api/v1/audits/{audit['id']}").json()
    assert again["result"] == audit["result"]
    assert again["result"]["inputs"][0]["name"] == "assignments.csv"


@pytest.mark.parametrize(
    "title", ["Étude clinique à Beyrouth", "Исследование", "دراسة سريرية", "臨床研究", "<b>&amp;</b>"]
)
def test_reports_in_other_scripts(client: TestClient, run_audit, title: str) -> None:
    pid = client.post("/api/v1/projects", json={"title": title}).json()["id"]
    upload(client, pid, "s.csv", LEAK)
    audit = run_audit(pid)
    assert client.get(f"/api/v1/audits/{audit['id']}/report.pdf").content.startswith(b"%PDF")


def test_uploaded_code_is_never_run(client: TestClient, project: str, run_audit, tmp_path: Path) -> None:
    marker = tmp_path / "executed"
    code = f"open({str(marker)!r}, 'w').write('x')\nX = scaler.fit_transform(X)\na, b = train_test_split(X)\n"
    assert upload(client, project, "model.py", code).status_code == 201
    audit = run_audit(project)
    assert not marker.exists()
    notes = audit["result"]["code_notes"]
    assert [(n["line"], n["check"]) for n in notes] == [(2, "protocol_settings")]
    assert audit["verdict"] == "insufficient_evidence"


@pytest.mark.parametrize(
    ("name", "content", "status", "expected"),
    [
        ("run.sh", b"echo", 422, "Use a CSV"),
        ("empty.csv", b"", 422, "empty"),
        ("bad.json", b"{", 422, "not valid JSON"),
        ("nan.json", b'{"a": NaN}', 422, "not valid JSON"),
        ("twice.csv", b"a,a\n1,2\n", 422, "same name"),
        ("broken.pdf", b"%PDF-1.4 nothing", 422, "could not be read"),
        ("binary.txt", b"\x00\x01\x02", 422, "not text"),
    ],
)
def test_unusable_uploads_say_why(
    client: TestClient, project: str, name: str, content: bytes, status: int, expected: str
) -> None:
    reply = upload(client, project, name, content)
    assert reply.status_code == status
    assert expected in reply.json()["error"]


def test_path_parts_are_removed_from_names(client: TestClient, project: str) -> None:
    assert upload(client, project, "../../etc/s.csv", LEAK).json()["name"] == "s.csv"
    assert upload(client, project, "C:\\data\\t.csv", LEAK).json()["name"] == "t.csv"
    duplicate = upload(client, project, "s.csv", LEAK)
    assert duplicate.status_code == 409


def test_upload_size_limit(tmp_path: Path) -> None:
    with TestClient(create_app(make_settings(tmp_path, max_upload_mb=1)), base_url=HOST) as client:
        pid = client.post("/api/v1/projects", json={"title": "Big"}).json()["id"]
        assert upload(client, pid, "fits.txt", b"x" * (1024 * 1024)).status_code == 201
        assert upload(client, pid, "over.txt", b"x" * (1024 * 1024 + 1)).status_code == 413
        assert upload(client, pid, "far_over.txt", b"x" * (3 * 1024 * 1024)).status_code == 413

        def endless():
            for _ in range(5):
                yield b"x" * 1024 * 1024

        chunked = client.post("/api/v1/projects", content=endless(), headers={"Content-Type": "application/json"})
        assert chunked.status_code == 413


def test_original_file_comes_back_unchanged(client: TestClient, project: str) -> None:
    content = "group_id,split\r\nå,train\r\n".encode("cp1252")
    file_id = upload(client, project, "legacy é.csv", content).json()["id"]
    reply = client.get(f"/api/v1/projects/{project}/files/{file_id}/content")
    assert reply.content == content
    assert "attachment" in reply.headers["content-disposition"]
    preview = client.get(f"/api/v1/projects/{project}/files/{file_id}/text", params={"limit": 8}).json()
    assert preview == {"text": "group_id", "shortened": True}


def test_choosing_columns(client: TestClient, project: str, run_audit) -> None:
    client.post(f"/api/v1/projects/{project}/claims", json={"statement": CLAIM})
    artifact = upload(client, project, "s.csv", "patient_id,ward,split\na,w1,train\nb,w1,test\n").json()
    assert artifact["recognised"]["group_id"] == "patient_id"
    assert run_audit(project)["verdict"] == "no_contradiction_found"
    path = f"/api/v1/projects/{project}/files/{artifact['id']}"
    changed = client.patch(path, json={"column_map": {"group_id": "ward"}}).json()
    assert changed["recognised"]["group_id"] == "ward"
    assert run_audit(project)["verdict"] == "contradicted"
    assert client.patch(path, json={"column_map": {"group_id": "nope"}}).status_code == 422
    assert client.patch(path, json={"column_map": {"nope": "ward"}}).status_code == 422


def test_claims(client: TestClient, project: str) -> None:
    text = (
        "# Methods\n\nWe enrolled 40 people. No patient appears in both training and test folds. "
        "Accuracy was 0.91.\n\n- All registered runs are reported.\n"
    )
    document = upload(client, project, "protocol.md", text).json()
    base = f"/api/v1/projects/{project}/claims"
    found = client.post(f"{base}/suggest", json={}).json()
    assert found["method"] == "wording"
    assert [s["statement"] for s in found["suggestions"]] == [
        "No patient appears in both training and test folds.",
        "All registered runs are reported.",
    ]
    first = found["suggestions"][0]
    body = {"statement": first["statement"], "source_artifact_id": first["artifact_id"]}
    claim = client.post(base, json=body).json()
    assert claim["origin"] == "document"
    assert claim["source_artifact_id"] == document["id"]
    assert len(client.post(f"{base}/suggest", json={}).json()["suggestions"]) == 1
    edited = client.put(
        f"{base}/{claim['id']}", json={"statement": "Patients are kept apart.", "check_ids": ["metric_match"]}
    )
    assert edited.json()["check_ids"] == ["metric_match"]
    assert (
        client.put(f"{base}/{claim['id']}", json={"statement": "Patients kept", "check_ids": ["x"]}).status_code == 422
    )
    assert client.post(base, json={"statement": "short"}).status_code == 422
    assert client.delete(f"{base}/{claim['id']}").status_code == 204


def test_items_are_only_reachable_through_their_own_project(client: TestClient, project: str) -> None:
    other = client.post("/api/v1/projects", json={"title": "Other"}).json()["id"]
    file_id = upload(client, project, "s.csv", LEAK).json()["id"]
    claim_id = client.post(f"/api/v1/projects/{project}/claims", json={"statement": CLAIM}).json()["id"]
    assert client.get(f"/api/v1/projects/{other}/files/{file_id}/text").status_code == 404
    assert client.delete(f"/api/v1/projects/{other}/claims/{claim_id}").status_code == 404


def test_audit_needs_files(client: TestClient, project: str) -> None:
    assert client.post(f"/api/v1/projects/{project}/audits", json={}).status_code == 422


def test_cancel_and_delete(tmp_path: Path) -> None:
    with TestClient(create_app(make_settings(tmp_path, worker_threads=0)), base_url=HOST) as client:
        pid = client.post("/api/v1/projects", json={"title": "Queue"}).json()["id"]
        upload(client, pid, "s.csv", LEAK)
        audit = client.post(f"/api/v1/projects/{pid}/audits", json={}).json()
        assert client.delete(f"/api/v1/audits/{audit['id']}").status_code == 409
        assert client.get(f"/api/v1/audits/{audit['id']}/report.pdf").status_code == 409
        assert client.post(f"/api/v1/audits/{audit['id']}/cancel").json()["status"] == "cancelled"
        assert client.post(f"/api/v1/audits/{audit['id']}/cancel").status_code == 409
        assert client.delete(f"/api/v1/audits/{audit['id']}").status_code == 204


def test_many_audits_at_once(client: TestClient, project: str) -> None:
    upload(client, project, "s.csv", LEAK)
    ids = [client.post(f"/api/v1/projects/{project}/audits", json={}).json()["id"] for _ in range(12)]
    assert {finished(client, i)["status"] for i in ids} == {"completed"}


def test_reference_and_templates(client: TestClient) -> None:
    reference = client.get("/api/v1/checks").json()
    names = [name for check in reference["checks"] for name in check["templates"]]
    assert len(names) == len(set(names))
    for name in names:
        body = client.get(f"/api/v1/checks/templates/{name}").text
        # Headings only: a template never contains invented records.
        if name.endswith(".csv"):
            assert body.count("\n") == 1, name
    assert client.get("/api/v1/checks/templates/other.csv").status_code == 404


def test_errors_have_one_shape(client: TestClient) -> None:
    for reply in (
        client.get("/api/v1/nothing"),
        client.get("/api/v1/projects/x"),
        client.post("/api/v1/projects", json={}),
    ):
        assert set(reply.json()) == {"error", "code", "request_id"}
        assert reply.headers["x-request-id"] == reply.json()["request_id"]
    assert client.post("/api/v1/projects", json={"title": "ok ok", "extra": 1}).json()["error"].startswith("extra")
