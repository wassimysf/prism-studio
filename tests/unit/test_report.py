from __future__ import annotations

import io

import pytest
from pypdf import PdfReader
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import SimpleDocTemplate

from prism_studio.db.models import Audit
from prism_studio.reports.pdf import audit_pdf
from prism_studio.reports.text import RightToLeft, paragraph
from tests.helpers import audit, file, table

STYLE = ParagraphStyle("t", fontName="Helvetica", fontSize=10, leading=14)


@pytest.mark.parametrize(
    ("text", "font"),
    [
        ("Étude naïve", "Helvetica"),
        ("Исследование", "PrismWide"),
        ("臨床研究", "STSong-Light"),
        ("患者は", "HeiseiKakuGo-W5"),
        ("임상", "HYGothic-Medium"),
    ],
)
def test_each_script_gets_a_font_that_has_it(text: str, font: str) -> None:
    assert paragraph(text, STYLE).style.fontName == font


def test_arabic_is_joined_wrapped_and_reordered() -> None:
    flowable = paragraph("دراسة سريرية في بيروت", STYLE)
    assert isinstance(flowable, RightToLeft)
    assert flowable._right
    flowable.wrap(60, 500)
    assert len(flowable._lines) > 1
    assert any("\ufe70" <= letter <= "\ufeff" for letter in flowable._lines[0])  # joined letter forms
    mixed = paragraph("No patient (مريض) is shared", STYLE)
    assert isinstance(mixed, RightToLeft)
    assert not mixed._right
    unbroken = paragraph("م" * 300, STYLE)
    unbroken.wrap(80, 500)
    assert len(unbroken._lines) > 3
    SimpleDocTemplate(io.BytesIO()).build([flowable, mixed, unbroken])


def test_a_very_large_audit_still_prints() -> None:
    files = [file(f"s{i}.csv", table(["group_id", "split"], [("a", "train"), ("a", "test")])) for i in range(60)]
    result = audit(files, *[f"Patient {i} is never in both training and test data." for i in range(80)])
    pdf = audit_pdf(Audit(id="aud_1", provider_name="", model=""), result)
    text = "\n".join(page.extract_text() for page in PdfReader(io.BytesIO(pdf)).pages)
    assert "40 more in the JSON report" in text
