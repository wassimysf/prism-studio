"""The printable audit report."""

from __future__ import annotations

import io
from typing import Any

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import Flowable, KeepTogether, SimpleDocTemplate, Spacer, Table, TableStyle

from prism_studio.audit.checks import CHECKS_BY_ID, SEVERITY
from prism_studio.db.models import Audit
from prism_studio.reports.text import paragraph

INK, MUTED, RULE = colors.HexColor("#16243A"), colors.HexColor("#56657A"), colors.HexColor("#D5DCE4")
STATUS_COLORS = {
    "contradiction": colors.HexColor("#B3261E"),
    "needs_review": colors.HexColor("#8A5A00"),
    "could_not_run": colors.HexColor("#56657A"),
    "consistent": colors.HexColor("#1B6E53"),
    "not_applicable": colors.HexColor("#C3CCD6"),
}
STATUS_WORDS = {
    "contradiction": "Contradiction",
    "needs_review": "Needs review",
    "could_not_run": "Could not run",
    "consistent": "Records agree",
    "not_applicable": "No records",
}
OUTCOME_WORDS = {
    "contradicted": ("Contradicted", "contradiction"),
    "needs_review": ("Needs review", "needs_review"),
    "not_contradicted": ("Records agree", "consistent"),
    "untested": ("Not tested", "could_not_run"),
    "no_check": ("No check covers this", "could_not_run"),
}
VERDICT_WORDS = {
    "contradicted": ("Contradicted by the records", "contradiction"),
    "needs_review": ("Needs review", "needs_review"),
    "no_contradiction_found": ("No contradiction found", "consistent"),
    "insufficient_evidence": ("Not enough evidence", "could_not_run"),
}


def _style(size: float, leading: float, *, bold: bool = False, color: Any = INK, after: float = 0) -> ParagraphStyle:
    return ParagraphStyle(
        "s",
        fontName="Helvetica-Bold" if bold else "Helvetica",
        fontSize=size,
        leading=leading,
        textColor=color,
        spaceAfter=after,
    )


TITLE = _style(20, 25, bold=True, after=4)
HEADING = _style(13, 17, bold=True, after=6)
STRONG = _style(9.5, 13.5, bold=True)
BODY = _style(9.5, 13.5)
SMALL = _style(8, 11, color=MUTED)


def _text(value: object, style: ParagraphStyle = BODY, color: Any = None) -> Flowable:
    return paragraph(value, style, color)


def _rows(rows: list[list[Any]], widths: list[float]) -> Table:
    table = Table(rows, colWidths=widths, hAlign="LEFT")
    table.setStyle(
        TableStyle(
            [
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LINEBELOW", (0, 0), (-1, -1), 0.5, RULE),
                ("LEFTPADDING", (0, 0), (0, -1), 0),
                ("RIGHTPADDING", (-1, 0), (-1, -1), 0),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    return table


def _spectrum(checks: list[dict[str, Any]], width: float) -> Table:
    """One block per check, coloured by outcome: the audit at a glance."""
    strip = Table(
        [[""] * len(checks)], colWidths=[width / len(checks)] * len(checks), rowHeights=[5 * mm], hAlign="LEFT"
    )
    commands: list[Any] = [("LINEAFTER", (0, 0), (-2, 0), 2, colors.white)]
    commands += [("BACKGROUND", (i, 0), (i, 0), STATUS_COLORS[c["status"]]) for i, c in enumerate(checks)]
    strip.setStyle(TableStyle(commands))
    return strip


def audit_pdf(audit: Audit, result: dict[str, Any]) -> bytes:
    buffer = io.BytesIO()
    title = result["project"]["title"]
    document = SimpleDocTemplate(
        buffer, pagesize=A4, leftMargin=20 * mm, rightMargin=20 * mm, topMargin=20 * mm, bottomMargin=20 * mm,
        title=f"Evidence audit: {title}", author="PRISM Studio",
    )  # fmt: skip
    width = document.width - 12  # the page frame keeps 6 points of padding on each side
    word, tone = VERDICT_WORDS[result["verdict"]]
    story: list[Any] = [
        _text("Evidence audit", SMALL),
        _text(title, TITLE),
        _text(result["project"]["objective"], _style(9.5, 13.5, color=MUTED, after=4)),
        Spacer(1, 4 * mm),
        _spectrum(result["checks"], width),
        Spacer(1, 4 * mm),
        _text(word, _style(15, 19, bold=True, after=3), STATUS_COLORS[tone]),
        _text(result["headline"]),
        Spacer(1, 7 * mm),
    ]

    if result["claims"]:
        rows = []
        for claim in result["claims"]:
            label, shade = OUTCOME_WORDS[claim["outcome"]]
            names = ", ".join(CHECKS_BY_ID[c].title.lower() for c in claim["checks"] if c in CHECKS_BY_ID)
            detail = [_text(claim["statement"])]
            if claim["note"] or names:
                detail.append(_text(claim["note"] or f"Tested by: {names}", SMALL))
            rows.append([_text(label, STRONG, STATUS_COLORS[shade]), detail])
        story += [_text("Claims", HEADING), _rows(rows, [38 * mm, width - 38 * mm]), Spacer(1, 7 * mm)]

    story.append(_text("Checks", HEADING))
    active = [c for c in result["checks"] if c["status"] != "not_applicable"]
    for check in sorted(active, key=lambda c: SEVERITY.index(c["status"])):
        shade = STATUS_COLORS[check["status"]]
        block: list[Any] = [
            _rows(
                [
                    [
                        _text(f"{check['evidence_id']}  {check['title']}", STRONG),
                        _text(STATUS_WORDS[check["status"]], STRONG, shade),
                    ]
                ],
                [width - 38 * mm, 38 * mm],
            ),
            Spacer(1, 1.5 * mm),
        ]
        for finding in check["findings"][:20]:
            block.append(_text(finding["message"]))
            examples = f"  For example: {', '.join(finding['examples'])}." if finding["examples"] else ""
            block.append(_text(f"From {', '.join(finding['files'])}.{examples}", SMALL))
            block.append(Spacer(1, 1.5 * mm))
        if len(check["findings"]) > 20:
            block.append(_text(f"{len(check['findings']) - 20} more in the JSON report.", SMALL))
        if check["remedy"]:
            block.append(_text(f"What to do: {check['remedy']}"))
        block.append(Spacer(1, 5 * mm))
        story += [KeepTogether(block[:4]), *block[4:]]
    idle = [c for c in result["checks"] if c["status"] == "not_applicable"]
    if idle:
        names = ", ".join(c["title"].lower() for c in idle)
        story += [_text(f"No records were imported for: {names}.", SMALL), Spacer(1, 7 * mm)]

    if result["code_notes"]:
        rows = [
            [_text(f"{n['file']}, line {n['line']}", SMALL), [_text(n["message"]), _text(n["code"], SMALL)]]
            for n in result["code_notes"][:40]
        ]
        story += [
            _text("Lines of code worth a second look", HEADING),
            _text(
                "These come from reading the code. They are questions for the author and do not affect the result.",
                SMALL,
            ),
            _rows(rows, [45 * mm, width - 45 * mm]),
            Spacer(1, 7 * mm),
        ]

    review = result.get("model_review")
    if review and review["status"] == "completed":
        story += [
            _text("Explanation written by a model", HEADING),
            _text(f"By {audit.model} through {audit.provider_name}. The model did not decide the result.", SMALL),
            Spacer(1, 2 * mm),
            _text(review["summary"]),
            Spacer(1, 2 * mm),
        ]
        story += [_text(f"• {p['text']} ({', '.join(p['evidence_ids'])})") for p in review["points"]]
        if review["next_steps"]:
            story += [Spacer(1, 2 * mm), _text("Suggested next steps", STRONG)]
            story += [_text(f"{i}. {step}") for i, step in enumerate(review["next_steps"], 1)]
        story.append(Spacer(1, 7 * mm))
    elif review:
        story += [_text(f"The model explanation failed: {review['error']}", SMALL), Spacer(1, 7 * mm)]

    if result["unreadable_files"]:
        rows = [[_text(f["file"]), _text(f["reason"])] for f in result["unreadable_files"]]
        story += [
            _text("Files that could not be read", HEADING),
            _rows(rows, [55 * mm, width - 55 * mm]),
            Spacer(1, 7 * mm),
        ]

    rows = [[_text(f["name"]), _text(f["sha256"], SMALL)] for f in result["inputs"]]
    story += [_text("Files examined", HEADING), _rows(rows, [55 * mm, width - 55 * mm]), Spacer(1, 7 * mm)]
    story += [_text("Limits", HEADING), *[_text(f"• {limit}") for limit in result["limits"]], Spacer(1, 5 * mm)]
    engine = result["engine"]
    story.append(
        _text(
            f"Audit {audit.id}, started {result['started_at']} with PRISM Studio {engine['version']}. "
            f"Result fingerprint (SHA-256): {result['digest']}",
            SMALL,
        )
    )

    def footer(canvas: Any, doc: Any) -> None:
        canvas.saveState()
        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(MUTED)
        canvas.drawString(20 * mm + 6, 12 * mm, f"PRISM Studio audit {audit.id}")
        canvas.drawRightString(A4[0] - 20 * mm - 6, 12 * mm, f"Page {doc.page}")
        canvas.restoreState()

    document.build(story, onFirstPage=footer, onLaterPages=footer)
    return buffer.getvalue()
