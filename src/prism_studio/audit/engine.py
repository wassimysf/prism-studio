"""Run every check over a snapshot of a project and work out what that means for each claim."""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Protocol

from prism_studio import __version__
from prism_studio.audit import code_notes
from prism_studio.audit.checks import (
    CHECKS,
    CHECKS_BY_ID,
    CONSISTENT,
    CONTRADICTION,
    FAILED,
    NOT_RUN,
    REVIEW,
    Check,
    checks_for,
    worst,
)
from prism_studio.audit.records import Dataset, TextFile
from prism_studio.core.errors import UpstreamError

VERDICTS = {
    CONTRADICTION: "contradicted",
    REVIEW: "needs_review",
    CONSISTENT: "no_contradiction_found",
    FAILED: "insufficient_evidence",
    NOT_RUN: "insufficient_evidence",
}

LIMITS = [
    "The audit covers only the checks listed here. It does not certify the study as a whole.",
    "Results describe the imported records. PRISM cannot tell whether those records are complete or genuine.",
    "Imported code is read as text and never run.",
]


@dataclass(frozen=True)
class ClaimInput:
    id: str
    statement: str
    check_ids: tuple[str, ...] = ()  # chosen by a person; empty means "judge from the wording"


@dataclass(frozen=True)
class FileInput:
    name: str
    extension: str
    sha256: str
    size_bytes: int
    origin: str
    text: str
    column_map: dict[str, str] = field(default_factory=dict)


class Cancelled(Exception):
    """Someone asked for this audit to stop."""


class Reviewer(Protocol):
    """An optional model that explains results. It never decides the verdict."""

    def review(self, context: dict[str, Any], dataset: Dataset) -> dict[str, Any]: ...

    @property
    def calls(self) -> list[dict[str, Any]]: ...


def build_dataset(files: list[FileInput], max_rows: int) -> Dataset:
    dataset = Dataset()
    for file in files:
        dataset.add(file.name, file.extension, file.sha256, file.text, file.column_map, max_rows)
    return dataset


def run_check(check: Check, dataset: Dataset, claimed: bool) -> dict[str, Any]:
    findings = check.run(dataset)
    if check.needs_claim and not claimed:
        for finding in findings:
            if finding.status == CONTRADICTION:
                finding.status = REVIEW
                finding.message += " No claim in this project says otherwise."
    ran = [f for f in findings if f.status != NOT_RUN]
    status = worst(f.status for f in ran) if ran else NOT_RUN
    findings.sort(key=lambda f: (CONTRADICTION, REVIEW, FAILED, CONSISTENT, NOT_RUN).index(f.status))
    return {
        "id": check.id,
        "title": check.title,
        "question": check.question,
        "status": status,
        "claimed": claimed,
        "findings": [_plain(asdict(f)) for f in findings[:200]],
        "records": check.records,
        "remedy": check.remedy if status in {CONTRADICTION, REVIEW} else "",
    }


def _plain(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_plain(v) for v in value]
    if isinstance(value, Decimal):
        return float(value)
    return value


_CLAIM_OUTCOMES = {
    CONTRADICTION: "contradicted",
    REVIEW: "needs_review",
    FAILED: "untested",
    CONSISTENT: "not_contradicted",
    NOT_RUN: "untested",
}


def _assess_claim(claim: ClaimInput, linked: list[str], results: dict[str, dict[str, Any]]) -> dict[str, Any]:
    if not linked:
        outcome, note = "no_check", "No built-in check covers this claim. Review it by hand."
    else:
        outcome = _CLAIM_OUTCOMES[worst(results[c]["status"] for c in linked)]
        untested = [c for c in linked if results[c]["status"] == NOT_RUN]
        note = ""
        if untested:
            note = "To test this, import: " + " ".join(CHECKS_BY_ID[c].records for c in untested)
    return {
        "id": claim.id,
        "statement": claim.statement,
        "outcome": outcome,
        "checks": linked,
        "linked_by": "person" if claim.check_ids else "wording",
        "note": note,
    }


def _headline(verdict: str, counts: Counter[str]) -> str:
    if verdict == "contradicted":
        n = counts[CONTRADICTION]
        return f"{n} {'check' if n == 1 else 'checks'} found records that contradict the study."
    if verdict == "needs_review":
        n = counts[REVIEW]
        return f"No contradiction, but {n} {'check needs' if n == 1 else 'checks need'} a person to look."
    if verdict == "no_contradiction_found":
        n = counts[CONSISTENT]
        return f"The records agree with {'the one check' if n == 1 else f'all {n} checks'} that could run."
    return "There were no usable records to check."


def run_audit(
    title: str,
    objective: str,
    files: list[FileInput],
    claims: list[ClaimInput],
    *,
    max_rows: int,
    reviewer: Reviewer | None = None,
    on_stage: Callable[[str], None] = lambda stage: None,
) -> dict[str, Any]:
    started, clock = datetime.now(UTC), time.perf_counter()
    on_stage("reading")
    dataset = build_dataset(files, max_rows)
    links = {c.id: [i for i in c.check_ids if i in CHECKS_BY_ID] or checks_for(c.statement) for c in claims}
    covered = {check for linked in links.values() for check in linked}

    results = []
    for check in CHECKS:
        on_stage(f"check:{check.id}")
        results.append(run_check(check, dataset, check.id in covered))
    for number, result in enumerate(results, 1):
        result["evidence_id"] = f"E{number}"
    by_id = {r["id"]: r for r in results}

    on_stage("code")
    notes = [asdict(n) for file in dataset.code for n in code_notes.review(file)]
    counts = Counter(r["status"] for r in results)
    ran = [r["status"] for r in results if r["status"] != NOT_RUN]
    # A file that could not be read must not hide behind checks that passed.
    decisive = CONSISTENT if ran and all(s in {CONSISTENT, FAILED} for s in ran) and counts[CONSISTENT] else worst(ran)
    verdict = VERDICTS[decisive]
    output: dict[str, Any] = {
        "schema": 1,
        "project": {"title": title, "objective": objective},
        "verdict": verdict,
        "headline": _headline(verdict, counts),
        "claims": [_assess_claim(c, links[c.id], by_id) for c in claims],
        "checks": results,
        "code_notes": notes,
        "unreadable_files": dataset.unreadable,
        "model_review": None,
        "limits": LIMITS,
        "inputs": [{"name": f.name, "sha256": f.sha256, "size_bytes": f.size_bytes, "origin": f.origin} for f in files],
        "engine": {"name": "prism-studio", "version": __version__},
        "started_at": started.isoformat(timespec="seconds"),
    }
    if counts[FAILED] or dataset.unreadable:
        blocked = counts[FAILED] + len(dataset.unreadable)
        noun = "item" if blocked == 1 else "items"
        output["headline"] += f" {blocked} {noun} could not be checked."
    if reviewer:
        on_stage("model")
        output["model_review"] = _model_review(reviewer, output, dataset)
    output["duration_seconds"] = round(time.perf_counter() - clock, 3)
    output["digest"] = digest(output)
    return output


def _model_review(reviewer: Reviewer, output: dict[str, Any], dataset: Dataset) -> dict[str, Any]:
    """A failed model call is reported as failed. The checks above stand on their own."""
    try:
        return {"status": "completed", **reviewer.review(output, dataset), "calls": reviewer.calls}
    except UpstreamError as exc:
        return {"status": "failed", "error": exc.message, "code": exc.code, "calls": reviewer.calls}


def digest(result: dict[str, Any]) -> str:
    """Fingerprint of the evidence, printed on reports so a copy can be compared with the original."""
    body = {k: v for k, v in result.items() if k != "digest"}
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode()).hexdigest()


# --- finding claims in documents ---------------------------------------------------------------

_SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9“\"(])|\n\s*\n|\n(?=\s*(?:[-*•]|\d+[.)])\s)")


def suggest_claims(texts: list[TextFile], limit: int = 30) -> list[dict[str, Any]]:
    """Sentences, quoted as written, that one of the checks could test."""
    found: list[dict[str, Any]] = []
    seen: set[str] = set()
    for file in texts:
        for raw in _SENTENCE.split(file.text):
            sentence = re.sub(r"^\s*(?:[-*•]|\d+[.)]|#+)\s*", "", re.sub(r"\s+", " ", raw)).strip()
            plain = re.sub(r"\*\*|__|`", "", sentence)
            if not 20 <= len(plain) <= 600 or plain.casefold() in seen:
                continue
            if raw.lstrip().startswith("#") or "|" in plain:  # headings and table rows
                continue
            checks = checks_for(plain)
            if checks:
                seen.add(plain.casefold())
                found.append({"statement": plain, "file": file.name, "check_ids": checks})
            if len(found) >= limit:
                return found
    return found
