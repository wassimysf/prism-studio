"""Turn an uploaded or downloaded file into text the audit engine can read."""

from __future__ import annotations

import io
import re
from dataclasses import dataclass, field

from pypdf import PdfReader
from pypdf.errors import PyPdfError

from prism_studio.audit.records import RecordError, load_json, sniff
from prism_studio.core.errors import Invalid

EXTENSIONS = {
    ".csv": "text/csv",
    ".tsv": "text/tab-separated-values",
    ".json": "application/json",
    ".md": "text/markdown",
    ".txt": "text/plain",
    ".py": "text/x-python",
    ".pdf": "application/pdf",
}
MAX_PDF_PAGES = 500


@dataclass
class Parsed:
    text: str
    note: str = ""
    columns: list[str] = field(default_factory=list)


def clean_name(name: str) -> tuple[str, str]:
    """A display name without path parts or control characters, and its extension."""
    base = re.split(r"[\\/]", name)[-1]
    base = re.sub(r"[\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]", "", base).strip().strip(".")
    extension = "." + base.rsplit(".", 1)[-1].lower() if "." in base else ""
    if extension not in EXTENSIONS:
        raise Invalid("Use a CSV, TSV, JSON, PDF, Markdown, text or Python file.")
    if len(base) > 200:
        base = base[: 200 - len(extension)] + extension
    return base, extension


def parse(extension: str, content: bytes) -> Parsed:
    if not content.strip():
        raise Invalid("The file is empty.")
    if extension == ".pdf":
        return _parse_pdf(content)
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        encoding = "utf-16" if content[:2] in (b"\xff\xfe", b"\xfe\xff") else "cp1252"
        try:
            text = content.decode(encoding)
        except UnicodeDecodeError as exc:
            raise Invalid("The file is not readable text. Save it as UTF-8 and try again.") from exc
    if "\x00" in text:
        raise Invalid("The file is not text.")
    try:
        if extension in {".csv", ".tsv"}:
            _, header = sniff(text)
            return Parsed(text, columns=header)
        if extension == ".json":
            data = load_json(text)
            is_table = isinstance(data, list) and data and all(isinstance(r, dict) for r in data)
            return Parsed(text, columns=list(dict.fromkeys(k for r in data[:200] for k in r)) if is_table else [])
    except RecordError as exc:
        raise Invalid(str(exc)) from exc
    return Parsed(text)


def _parse_pdf(content: bytes) -> Parsed:
    try:
        reader = PdfReader(io.BytesIO(content))
        if reader.is_encrypted and not reader.decrypt(""):
            raise Invalid("The PDF is password-protected. Remove the password and try again.")
        total = len(reader.pages)
        pages = [(reader.pages[i].extract_text() or "").strip() for i in range(min(total, MAX_PDF_PAGES))]
    except Invalid:
        raise
    except (PyPdfError, ValueError, KeyError, TypeError, AttributeError, IndexError, RecursionError, OSError) as exc:
        raise Invalid("The PDF could not be read. It may be damaged.") from exc
    text = "\n\n".join(page for page in pages if page).replace("\x00", "")
    if not text:
        return Parsed("", "No text was found. This looks like a scan; run text recognition on it first.")
    note = f"Only the first {MAX_PDF_PAGES} of {total} pages were read." if total > MAX_PDF_PAGES else ""
    return Parsed(text, note)
