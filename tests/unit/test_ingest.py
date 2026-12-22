from __future__ import annotations

import io

import pytest
from pypdf import PdfReader, PdfWriter
from reportlab.pdfgen import canvas

from prism_studio.audit import ingest
from prism_studio.core.errors import Invalid


def pdf(*pages: str) -> bytes:
    stream = io.BytesIO()
    drawing = canvas.Canvas(stream)
    for text in pages:
        drawing.drawString(72, 720, text)
        drawing.showPage()
    drawing.save()
    return stream.getvalue()


def test_pdf_text() -> None:
    parsed = ingest.parse(".pdf", pdf("No patient is shared.", "Accuracy was 0.91."))
    assert "No patient is shared." in parsed.text
    assert "Accuracy was 0.91." in parsed.text
    assert parsed.note == ""


def test_a_scanned_pdf_says_so() -> None:
    assert "text recognition" in ingest.parse(".pdf", pdf("")).note


def test_a_cut_pdf_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ingest, "MAX_PDF_PAGES", 2)
    parsed = ingest.parse(".pdf", pdf("one", "two", "three"))
    assert "three" not in parsed.text
    assert parsed.note == "Only the first 2 of 3 pages were read."


def test_a_locked_pdf_is_refused() -> None:
    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(pdf("secret"))))
    writer.encrypt("password", algorithm="RC4-128")
    stream = io.BytesIO()
    writer.write(stream)
    with pytest.raises(Invalid, match="password"):
        ingest.parse(".pdf", stream.getvalue())


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16", "cp1252"])
def test_text_encodings(encoding: str) -> None:
    parsed = ingest.parse(".csv", "group_id,split\né,train\n".encode(encoding))
    assert parsed.columns == ["group_id", "split"]
    assert "é,train" in parsed.text


def test_json_columns() -> None:
    assert ingest.parse(".json", b'[{"a": 1}, {"b": 2}]').columns == ["a", "b"]
    assert ingest.parse(".json", b'{"a": 1}').columns == []


@pytest.mark.parametrize(
    ("raw", "clean"),
    [("a/b\\c.csv", "c.csv"), ("rep\u202efdp.csv", "repfdp.csv"), ("x\n.md", "x.md"), ("n" * 300 + ".csv", None)],
)
def test_names(raw: str, clean: str | None) -> None:
    name, extension = ingest.clean_name(raw)
    assert name.endswith(extension)
    assert len(name) <= 200
    if clean:
        assert name == clean
