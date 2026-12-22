"""Let a configured model explain an audit, without letting it decide or invent anything.

What is sent: claims, excerpts of documents and code, column names and check results.
What is never sent: rows of data, identifiers found in data, or any credential.
"""

from __future__ import annotations

import re
from typing import Any

from prism_studio.audit.checks import CHECKS, CHECKS_BY_ID
from prism_studio.audit.records import Dataset, TextFile
from prism_studio.providers.client import ModelClient

EXCERPT_CHARS = 8_000
TOTAL_CHARS = 60_000

_IDS = {"type": "array", "items": {"type": "string"}}

REVIEW_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "points": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"text": {"type": "string"}, "evidence_ids": _IDS},
                "required": ["text", "evidence_ids"],
                "additionalProperties": False,
            },
        },
        "next_steps": {"type": "array", "items": {"type": "string"}},
        "suggested_claims": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "statement": {"type": "string"},
                    "file": {"type": "string"},
                    "quote": {"type": "string"},
                    "check_ids": _IDS,
                },
                "required": ["statement", "file", "quote", "check_ids"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["summary", "points", "next_steps", "suggested_claims"],
    "additionalProperties": False,
}

CLAIMS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"suggested_claims": REVIEW_SCHEMA["properties"]["suggested_claims"]},
    "required": ["suggested_claims"],
    "additionalProperties": False,
}

REVIEW_TASK = (
    "An automatic audit has finished; its verdict is final and must not be changed or softened. "
    "Write for the person responsible for the study. "
    "summary: two to four plain sentences on what the results mean for the claims. "
    "points: up to six specific observations, each citing the evidence_ids (E1, E2, ...) it rests on. "
    "next_steps: up to five concrete actions, most important first. "
    "suggested_claims: up to five testable claims that the documents make but the claims list lacks, "
    "each with an exact quote from the named file and the check_ids that could test it. "
    "Use an empty list where there is nothing to add."
)
CLAIMS_TASK = (
    "List up to ten testable claims this document makes about how a study or analysis was done or what it found. "
    "Each needs an exact, word-for-word quote from the document and the check_ids that could test it "
    "(an empty list if none can). Do not list background facts or claims about other people's work."
)


def _squash(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().casefold()


def _checked_claims(items: list[dict[str, Any]], texts: list[TextFile]) -> tuple[list[dict[str, Any]], int]:
    """Keep only claims whose quote really appears in the named file."""
    bodies = {t.name: _squash(t.text) for t in texts}
    kept = []
    for item in items:
        quote, statement = _squash(item["quote"]), item["statement"].strip()
        if len(quote) >= 12 and quote in bodies.get(item["file"], "") and 8 <= len(statement) <= 2000:
            checks = [c for c in item["check_ids"] if c in CHECKS_BY_ID]
            kept.append({**item, "statement": statement, "check_ids": checks})
    return kept, len(items) - len(kept)


def _available_checks() -> list[dict[str, str]]:
    return [{"id": c.id, "question": c.question} for c in CHECKS]


class ModelReviewer:
    def __init__(self, client: ModelClient) -> None:
        self._client = client

    @property
    def calls(self) -> list[dict[str, Any]]:
        return self._client.calls

    def review(self, context: dict[str, Any], dataset: Dataset) -> dict[str, Any]:
        answer = self._client.ask(REVIEW_TASK, review_payload(context, dataset), REVIEW_SCHEMA)
        known = {c["evidence_id"] for c in context["checks"]}
        points = [p for p in answer["points"] if p["evidence_ids"] and set(p["evidence_ids"]) <= known]
        claims, unquoted = _checked_claims(answer["suggested_claims"], dataset.prose)
        return {
            "summary": answer["summary"].strip()[:3000],
            "points": points[:6],
            "next_steps": [s.strip()[:600] for s in answer["next_steps"][:5] if s.strip()],
            "suggested_claims": claims[:5],
            "rejected": {"points_without_evidence": len(answer["points"]) - len(points), "unquoted_claims": unquoted},
        }

    def extract_claims(self, file: TextFile) -> dict[str, Any]:
        payload = {"file": file.name, "document": file.text[:TOTAL_CHARS], "checks": _available_checks()}
        answer = self._client.ask(CLAIMS_TASK, payload, CLAIMS_SCHEMA)
        items = [{**item, "file": file.name} for item in answer["suggested_claims"]]
        claims, unquoted = _checked_claims(items, [file])
        return {"claims": claims[:10], "rejected": unquoted, "calls": self.calls}


def review_payload(context: dict[str, Any], dataset: Dataset) -> dict[str, Any]:
    left = TOTAL_CHARS
    excerpts = []
    for text in [*dataset.prose, *dataset.code]:
        part = text.text[: min(EXCERPT_CHARS, left)]
        left -= len(part)
        if part:
            excerpts.append({"file": text.name, "text": part, "shortened": len(part) < len(text.text)})
    return {
        "project": context["project"],
        "verdict": context["verdict"],
        "claims": [{k: c[k] for k in ("statement", "outcome", "checks")} for c in context["claims"]],
        "results": [
            {
                "evidence_id": c["evidence_id"],
                "check": c["id"],
                "question": c["question"],
                "status": c["status"],
                # "examples" can hold patient or customer identifiers, so it stays on this server.
                "findings": [{k: f[k] for k in ("status", "message", "files")} for f in c["findings"][:20]],
            }
            for c in context["checks"]
        ],
        "code_notes": [{k: n[k] for k in ("file", "line", "message")} for n in context["code_notes"][:30]],
        "tables": [{"file": t.name, "columns": t.header} for t in dataset.tables],
        "excerpts": excerpts,
        "checks": _available_checks(),
    }
