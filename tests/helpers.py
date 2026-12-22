"""Small builders shared by the tests."""

from __future__ import annotations

import csv
import hashlib
import io
import json
from collections.abc import Iterable, Sequence
from typing import Any

from prism_studio.audit.engine import ClaimInput, FileInput, run_audit


def table(header: Sequence[str], rows: Iterable[Sequence[Any]], delimiter: str = ",") -> str:
    stream = io.StringIO()
    writer = csv.writer(stream, lineterminator="\n", delimiter=delimiter)
    writer.writerow(header)
    writer.writerows(rows)
    return stream.getvalue()


def file(name: str, content: Any, column_map: dict[str, str] | None = None) -> FileInput:
    text = content if isinstance(content, str) else json.dumps(content)
    digest = hashlib.sha256(text.encode()).hexdigest()
    return FileInput(name, "." + name.rsplit(".", 1)[1], digest, len(text), "upload", text, column_map or {})


def audit(files: list[FileInput], *claims: str, max_rows: int = 1_000_000) -> dict[str, Any]:
    inputs = [ClaimInput(f"clm_{i}", statement) for i, statement in enumerate(claims)]
    return run_audit("Test", "", files, inputs, max_rows=max_rows)


def check(result: dict[str, Any], check_id: str) -> dict[str, Any]:
    return next(c for c in result["checks"] if c["id"] == check_id)
