"""The documentation must not drift away from the code."""

from __future__ import annotations

import re
from pathlib import Path

from prism_studio.audit.checks import CHECKS
from prism_studio.core.config import Settings

ROOT = Path(__file__).parents[2]


def test_every_setting_is_documented() -> None:
    text = (ROOT / "docs/CONFIGURATION.md").read_text(encoding="utf-8")
    documented = set(re.findall(r"`(PRISM_[A-Z_]+)`", text.split("## Server", 1)[1]))
    assert documented == {f"PRISM_{name.upper()}" for name in Settings.model_fields}


def test_every_check_is_documented() -> None:
    text = (ROOT / "docs/CHECKS.md").read_text(encoding="utf-8")
    for check in CHECKS:
        assert f"| {check.title} |" in text


def test_links_between_documents_work() -> None:
    for page in [*ROOT.glob("*.md"), *(ROOT / "docs").glob("*.md")]:
        for target in re.findall(r"\]\((?!https?://)([^)#]+)", page.read_text(encoding="utf-8")):
            assert (page.parent / target).exists(), f"{page.name}: {target}"


def test_the_repository_holds_no_data_files() -> None:
    kinds = {".csv", ".tsv", ".jsonl", ".db", ".sqlite3", ".xlsx", ".pptx", ".docx", ".pdf"}
    folders = [ROOT / name for name in ("src", "docs", "tests", "evaluation", "deploy")]
    assert [p for folder in folders for p in folder.rglob("*") if p.suffix in kinds] == []
