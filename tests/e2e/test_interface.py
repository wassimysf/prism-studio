"""Use the web interface the way a person does: a real server process and a real browser."""

from __future__ import annotations

import os
import re
import shutil
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from tests.upstream import Call, model_reply, upstream

playwright = pytest.importorskip("playwright.sync_api")
pytestmark = pytest.mark.e2e
expect = playwright.expect

EMAIL, PASSWORD = "lead@example.org", "a long enough password"
PROTOCOL = (
    "# Protocol\n\nNo patient appears in both training and test data. The reported accuracy is 0.75 on the test set.\n"
)
ASSIGNMENTS = "patient_id,split\npt-01,train\npt-02,train\npt-01,test\npt-03,test\n"
PREDICTIONS = "row_id,y_true,y_pred\n1,1,1\n2,0,0\n3,1,0\n4,0,0\n"
REPORT = '{"reported_metrics": [{"name": "accuracy", "value": 0.75, "predictions_file": "predictions.csv"}]}'


@pytest.fixture(scope="module")
def server(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    folder = tmp_path_factory.mktemp("prism")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    env = {k: v for k, v in os.environ.items() if not k.startswith("PRISM_")} | {
        "PRISM_DATA_DIR": str(folder), "PRISM_PORT": str(port), "PRISM_AUTH_MODE": "password",
        "PRISM_BOOTSTRAP_ADMIN_EMAIL": EMAIL, "PRISM_BOOTSTRAP_ADMIN_PASSWORD": PASSWORD,
    }  # fmt: skip
    log = (folder / "server.log").open("w")
    process = subprocess.Popen(
        [sys.executable, "-m", "prism_studio", "serve"], cwd=folder, env=env, stdout=log, stderr=log
    )
    url = f"http://localhost:{port}"
    try:
        for _ in range(150):
            try:
                if httpx.get(f"{url}/readyz").status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.1)
        else:
            raise AssertionError((folder / "server.log").read_text())
        yield url
    finally:
        process.terminate()
        assert process.wait(25) in (0, -15), (folder / "server.log").read_text()
        log.close()


@pytest.fixture(scope="module")
def browser() -> Iterator[Any]:
    with playwright.sync_playwright() as driver:
        system = shutil.which("google-chrome") or shutil.which("chromium")
        options: dict[str, Any] = {"args": ["--no-sandbox"]} if os.geteuid() == 0 else {}
        try:
            running = driver.chromium.launch(**options)
        except playwright.Error:
            if not system:
                pytest.skip("Chromium is not installed (run: playwright install chromium)")
            running = driver.chromium.launch(executable_path=system, **options)
        yield running
        running.close()


@pytest.fixture
def page(browser: Any, server: str) -> Iterator[Any]:
    context = browser.new_context(base_url=server, viewport={"width": 1280, "height": 900}, locale="en-GB")
    tab = context.new_page()
    problems: list[str] = []
    tab.on("pageerror", lambda error: problems.append(str(error)))
    # A failed request is logged by the browser itself; the tests that expect one check the message shown.
    tab.on("console", lambda m: problems.append(m.text) if m.type == "error" and "status of 4" not in m.text else None)
    yield tab
    context.close()
    assert problems == []


def sign_in(page: Any) -> None:
    page.goto("/")
    page.get_by_label("Email").fill(EMAIL)
    page.get_by_label("Password").fill(PASSWORD)
    page.get_by_role("button", name="Sign in").click()
    expect(page.get_by_role("heading", name="Projects")).to_be_visible()


def new_project(page: Any, title: str) -> None:
    page.goto("/#/")
    page.get_by_role("button", name=re.compile("New project|Create your first project")).first.click()
    page.get_by_label("Title").fill(title)
    page.get_by_role("button", name="Create project").click()
    expect(page.get_by_role("heading", name=title)).to_be_visible()


def import_files(page: Any, files: dict[str, str]) -> None:
    payload = [{"name": n, "mimeType": "text/plain", "buffer": c.encode()} for n, c in files.items()]
    page.locator("input[type=file]").set_input_files(payload)
    for name in files:
        expect(page.get_by_role("heading", name=name)).to_be_visible()


def fits(page: Any) -> bool:
    return bool(page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"))


def test_wrong_password_then_empty_workspace(page: Any) -> None:
    page.goto("/")
    page.get_by_label("Email").fill(EMAIL)
    page.get_by_label("Password").fill("not the password")
    page.get_by_role("button", name="Sign in").click()
    expect(page.get_by_role("alert")).to_contain_text("not correct")
    page.get_by_label("Password").fill(PASSWORD)
    page.get_by_role("button", name="Sign in").click()
    expect(page.get_by_text("No projects yet")).to_be_visible()


def test_from_files_to_report(page: Any) -> None:
    sign_in(page)
    new_project(page, "Sepsis model validation")
    expect(page.get_by_role("button", name="Run audit")).to_be_disabled()
    import_files(
        page,
        {
            "protocol.md": PROTOCOL,
            "assignments.csv": ASSIGNMENTS,
            "predictions.csv": PREDICTIONS,
            "report.json": REPORT,
        },
    )
    expect(page.get_by_text("patient_id as group")).to_be_visible()

    page.get_by_role("button", name="Find in documents").click()
    expect(page.get_by_text("From protocol.md.").first).to_be_visible()
    page.get_by_role("button", name="Add selected claims").click()
    expect(page.get_by_text("Tested by: groups kept apart")).to_be_visible()

    page.get_by_role("button", name="Run audit").click()
    expect(page.get_by_role("heading", name="Contradicted by the records")).to_be_visible(timeout=15_000)
    expect(page.get_by_text("is in both training and held-out data").first).to_be_visible()
    expect(page.get_by_text("Reported accuracy 0.75 matches the predictions")).to_be_visible()
    assert fits(page)
    with page.expect_download() as download:
        page.get_by_role("link", name="Download PDF").click()
    assert Path(download.value.path()).read_bytes().startswith(b"%PDF")

    page.set_viewport_size({"width": 390, "height": 800})
    assert fits(page)
    page.get_by_role("link", name="Sepsis model validation").click()
    expect(page.get_by_role("heading", name="Audits")).to_be_visible()
    assert fits(page)


def test_imported_text_is_never_treated_as_markup(page: Any) -> None:
    sign_in(page)
    new_project(page, "<img src=x onerror=alert(1)>")
    import_files(page, {"<b>notes.txt": "No <script>alert(1)</script> patient appears in both training and test data."})
    page.get_by_role("button", name="Find in documents").click()
    expect(page.get_by_text("<script>alert(1)</script>")).to_be_visible()
    assert page.locator("img[src=x]").count() == 0


def test_columns_can_be_reassigned(page: Any) -> None:
    sign_in(page)
    new_project(page, "Column meanings")
    import_files(page, {"split.csv": "patient_id,ward,split\na,w1,train\nb,w1,test\n"})
    page.get_by_role("button", name="Columns").click()
    page.get_by_label("patient_id").select_option("")
    page.get_by_label("ward").select_option("group_id")
    page.get_by_role("button", name="Save columns").click()
    expect(page.get_by_text("ward as group")).to_be_visible()


def _answer(call: Call) -> Any:
    review = {
        "summary": "One patient is in both parts of the data.",
        "points": [{"text": "The split is not by patient.", "evidence_ids": ["E1"]}],
        "next_steps": ["Split by patient."],
        "suggested_claims": [],
    }
    asks_for_review = "summary" in str(call.body.get("response_format"))
    return 200, model_reply("openai", review if asks_for_review else {"ready": True})


def test_connecting_a_model(page: Any) -> None:
    with upstream(_answer) as api:
        sign_in(page)
        page.goto("/#/settings/models")
        page.get_by_role("button", name="Connect a model").click()
        page.get_by_label("Service").select_option(label="Other OpenAI-compatible server")
        page.get_by_label("Name", exact=True).fill("Lab gateway")
        page.get_by_label("Model", exact=True).fill("local-model")
        page.get_by_label("Base URL").fill(f"{api.url}/v1")
        page.get_by_label("API key", exact=True).fill("key-for-the-test")
        page.get_by_role("button", name="Connect", exact=True).click()
        expect(page.get_by_role("heading", name="Lab gateway")).to_be_visible()
        page.get_by_role("button", name="Test", exact=True).click()
        expect(page.get_by_text("answered correctly")).to_be_visible()

        new_project(page, "Explained")
        import_files(page, {"assignments.csv": ASSIGNMENTS})
        page.get_by_role("button", name="Run audit").click()
        page.get_by_label("Should a model explain the result?").select_option(
            label="Yes, with Lab gateway (local-model)"
        )
        expect(page.get_by_text("Rows of data and identifiers stay on this server")).to_be_visible()
        page.locator("dialog").get_by_role("button", name="Run audit").click()
        expect(page.get_by_text("The split is not by patient.")).to_be_visible(timeout=15_000)
        page.goto("/#/settings/models")
        page.get_by_role("button", name="Delete").click()
        page.get_by_role("button", name="Delete connection").click()
        expect(page.get_by_text("No model connected")).to_be_visible()


def test_connecting_an_api_and_importing(page: Any) -> None:
    rows = [{"subject": {"id": "s1"}, "part": "train"}, {"subject": {"id": "s2"}, "part": "test"}]
    with upstream(lambda call: (200, {"items": rows})) as api:
        sign_in(page)
        page.goto("/#/settings/sources")
        page.get_by_role("button", name="Connect an API").click()
        page.get_by_label("Name", exact=True).fill("Registry")
        page.get_by_label("URL", exact=True).fill(f"{api.url}/trials/{{{{trial_id}}}}")
        page.get_by_label("Where the list of records is").fill("items")
        for column, source in (("group_id", "subject.id"), ("split", "part")):
            page.get_by_role("button", name="Add a column").click()
            page.get_by_label("Column in PRISM").last.fill(column)
            page.get_by_label("Field in the API").last.fill(source)
        page.get_by_role("button", name="Connect", exact=True).click()
        expect(page.get_by_role("heading", name="Registry")).to_be_visible()

        new_project(page, "Imported study")
        page.get_by_role("button", name="Import from an API").click()
        page.get_by_label("trial id").fill("T-9")
        page.get_by_role("button", name="Preview").click()
        expect(page.get_by_text("s1,train")).to_be_visible()
        page.get_by_role("button", name="Import records").click()
        expect(page.get_by_role("heading", name="Registry T-9.csv")).to_be_visible()


def test_people_tokens_and_reference(page: Any) -> None:
    sign_in(page)
    page.goto("/#/settings/people")
    page.get_by_role("button", name="Add a person").click()
    page.get_by_label("Email").fill("reader@example.org")
    page.get_by_label("Role").select_option("viewer")
    page.get_by_label("First password").fill(PASSWORD)
    page.locator("dialog").get_by_role("button", name="Add person").click()
    expect(page.get_by_text("reader@example.org")).to_be_visible()
    page.goto("/#/settings/account")
    page.get_by_role("button", name="New token").click()
    page.get_by_label("What is it for?").fill("Nightly job")
    page.get_by_role("button", name="Create token").click()
    expect(page.locator(".secret")).to_contain_text("prism_")
    page.get_by_role("button", name="Done").click()
    for path, heading in {
        "/#/checks": "Checks", "/#/api": "API reference", "/#/settings/activity": "Activity",
    }.items():  # fmt: skip
        page.goto(path)
        expect(page.get_by_role("heading", name=heading, exact=True)).to_be_visible()
        assert fits(page), path

    page.get_by_role("button", name="Sign out").click()
    page.get_by_label("Email").fill("reader@example.org")
    page.get_by_label("Password").fill(PASSWORD)
    page.get_by_role("button", name="Sign in").click()
    expect(page.get_by_role("heading", name="Projects")).to_be_visible()
    assert page.get_by_role("button", name="New project").count() == 0
    page.goto("/#/settings/people")
    expect(page.get_by_role("heading", name="Your account")).to_be_visible()
