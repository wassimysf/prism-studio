"""Read imported files into tables and JSON documents, without ever truncating them silently."""

from __future__ import annotations

import csv
import io
import json
import re
from collections import deque
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from functools import cached_property
from typing import Any

# Canonical column -> names people commonly use for it, best match first.
COLUMN_ALIASES: dict[str, tuple[str, ...]] = {
    "fold": ("fold", "fold_id", "cv_fold", "fold_index", "split_id"),
    "split": ("split", "partition", "subset", "role", "data_split", "set"),
    "group_id": (
        "group_id",
        "group",
        "patient_id",
        "participant_id",
        "subject_id",
        "person_id",
        "user_id",
        "customer_id",
        "client_id",
        "household_id",
        "entity_id",
        "patient",
        "participant",
        "subject",
    ),
    "sample_id": ("sample_id", "row_id", "record_id", "example_id", "observation_id", "source_id", "id"),
    "timestamp": ("timestamp", "datetime", "date", "time", "event_time", "ds", "period", "month"),
    "y_true": ("y_true", "actual", "ground_truth", "truth", "observed", "label", "target", "true_label"),
    "y_pred": ("y_pred", "predicted", "prediction", "predicted_label", "pred", "yhat", "y_hat", "forecast"),
    "y_score": ("y_score", "score", "probability", "proba", "y_prob", "y_proba"),
    "year": ("year", "fiscal_year", "fy"),
    "value": ("value", "revenue", "sales", "amount", "turnover"),
    "run_id": ("run_id", "trial_id", "experiment_id", "run"),
    "reported": ("reported", "is_reported", "published", "included_in_report"),
    "target": ("target", "label", "outcome", "y", "class"),
}

SPLIT_NAMES = {
    "train": "train", "training": "train", "tr": "train", "development": "train", "dev": "train", "fit": "train",
    "test": "held-out", "testing": "held-out", "validation": "held-out", "valid": "held-out", "val": "held-out",
    "holdout": "held-out", "hold-out": "held-out", "held-out": "held-out", "heldout": "held-out",
    "eval": "held-out", "evaluation": "held-out", "oos": "held-out", "out-of-sample": "held-out",
}  # fmt: skip

MAX_JSON_DEPTH = 5


class RecordError(ValueError):
    """A file has the right columns but its contents cannot be used. Shown to the user."""


def tidy(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", name.strip().lower()).strip("_")


@dataclass
class Table:
    name: str
    sha256: str
    header: list[str]
    text: str
    delimiter: str
    column_map: Mapping[str, str] = field(default_factory=dict)
    max_rows: int = 1_000_000

    def locate(self, canonical: str) -> str | None:
        """The real column name for a canonical one: explicit mapping first, then common names."""
        chosen = self.column_map.get(canonical)
        if chosen:
            return chosen if chosen in self.header else None
        available = {tidy(h): h for h in reversed(self.header)}
        taken = {v for k, v in self.column_map.items() if k != canonical}
        for alias in COLUMN_ALIASES.get(canonical, (canonical,)):
            if alias in available and available[alias] not in taken:
                return available[alias]
        return None

    def has(self, *canonical: str) -> bool:
        return all(self.locate(c) for c in canonical)

    @cached_property
    def _columns(self) -> dict[str, list[str]]:
        reader = csv.reader(io.StringIO(self.text), delimiter=self.delimiter)
        next(reader)
        width = len(self.header)
        rows: list[list[str]] = []
        for row in _rows(reader):
            if not row or not any(cell.strip() for cell in row):
                continue
            if len(row) != width:
                raise RecordError(f"Line {reader.line_num} has {len(row)} values; the header has {width}.")
            rows.append(row)
            if len(rows) > self.max_rows:
                raise RecordError(f"The file has more than {self.max_rows:,} rows, the configured limit.")
        if not rows:
            raise RecordError("The file has a header but no rows.")
        return {
            name: [cell.strip() for cell in column]
            for name, column in zip(self.header, zip(*rows, strict=True), strict=True)
        }

    @property
    def row_count(self) -> int:
        return len(self._columns[self.header[0]])

    def column(self, canonical: str) -> list[str]:
        name = self.locate(canonical)
        if name is None:
            raise RecordError(f"There is no “{canonical}” column.")
        return self._columns[name]

    def raw(self, name: str) -> list[str]:
        return self._columns[name]

    def filled(self, canonical: str) -> list[str]:
        """The column, or an error that names the first empty cell."""
        values = self.column(canonical)
        for index, value in enumerate(values):
            if not value:
                raise RecordError(f"Row {index + 1} has no value in “{self.locate(canonical)}”.")
        return values

    def splits(self) -> list[str]:
        found = []
        for index, value in enumerate(self.filled("split")):
            role = SPLIT_NAMES.get(value.lower())
            if role is None:
                raise RecordError(
                    f"Row {index + 1} has “{value[:40]}” in “{self.locate('split')}”. Use train, validation or test."
                )
            found.append(role)
        return found

    def folds(self) -> list[str]:
        """The fold column, or a single fold for a plain train/test split."""
        return self.filled("fold") if self.locate("fold") else ["all"] * self.row_count

    def used(self, *canonical: str) -> dict[str, str]:
        return {c: name for c in canonical if (name := self.locate(c))}


@dataclass
class Document:
    name: str
    sha256: str
    data: Any

    def objects(self) -> Iterator[tuple[str, dict[str, Any]]]:
        """Every JSON object in the file with its path, outermost first."""
        queue: deque[tuple[str, Any, int]] = deque([("", self.data, 0)])
        while queue:
            path, value, depth = queue.popleft()
            if isinstance(value, dict):
                yield path, value
                children = [(f"{path}.{k}".lstrip("."), v) for k, v in value.items()]
            elif isinstance(value, list) and len(value) <= 1000:
                children = [(f"{path}.{i}".lstrip("."), v) for i, v in enumerate(value)]
            else:
                continue
            if depth < MAX_JSON_DEPTH:
                queue.extend((p, v, depth + 1) for p, v in children if isinstance(v, dict | list))


@dataclass
class TextFile:
    name: str
    sha256: str
    extension: str
    text: str


@dataclass
class Dataset:
    """Everything one audit looks at: a snapshot, so later edits cannot change a finished result."""

    tables: list[Table] = field(default_factory=list)
    documents: list[Document] = field(default_factory=list)
    texts: list[TextFile] = field(default_factory=list)
    unreadable: list[dict[str, str]] = field(default_factory=list)

    @property
    def code(self) -> list[TextFile]:
        return [t for t in self.texts if t.extension == ".py"]

    @property
    def prose(self) -> list[TextFile]:
        return [t for t in self.texts if t.extension != ".py"]

    def add(
        self, name: str, extension: str, sha256: str, text: str, column_map: Mapping[str, str], max_rows: int
    ) -> None:
        try:
            if extension in {".csv", ".tsv"}:
                delimiter, header = sniff(text)
                self.tables.append(Table(name, sha256, header, text, delimiter, column_map, max_rows))
            elif extension == ".json":
                data = load_json(text)
                self.documents.append(Document(name, sha256, data))
                table = _records_as_table(name, sha256, data, column_map, max_rows)
                if table:
                    self.tables.append(table)
            else:
                self.texts.append(TextFile(name, sha256, extension, text))
        except RecordError as exc:
            self.unreadable.append({"file": name, "reason": str(exc)})


def load_json(text: str) -> Any:
    """Decimals keep the digits exactly as written, which tells us how far a number was rounded."""
    try:
        data = json.loads(text, parse_float=Decimal, parse_constant=_refuse_constant)
        if _SURROGATE.search(text):  # half of a character pair cannot be stored, printed or sent
            json.dumps(data, ensure_ascii=False, default=str).encode()
    except UnicodeEncodeError as exc:
        raise RecordError("This is not valid JSON (it contains half of a Unicode character).") from exc
    except (ValueError, RecursionError) as exc:
        raise RecordError(f"This is not valid JSON ({str(exc)[:120]}).") from exc
    return data


_SURROGATE = re.compile(r"\\u[dD][89a-fA-F]")


def _refuse_constant(name: str) -> None:
    raise ValueError(f"{name} is not a JSON number")


def _rows(reader: Any) -> Iterator[list[str]]:
    try:
        yield from reader
    except csv.Error as exc:
        raise RecordError(f"Line {reader.line_num} cannot be read ({exc}).") from exc


def sniff(text: str) -> tuple[str, list[str]]:
    """Find the delimiter from the header line and check that the header is usable."""
    first = next((line for line in text.splitlines() if line.strip()), "")
    if not first:
        raise RecordError("The file is empty.")
    delimiter = max(",;\t|", key=first.count)
    header = [h.strip() for h in next(_rows(csv.reader(io.StringIO(text), delimiter=delimiter)))]
    if len(set(header)) != len(header):
        repeated = next(h for h in header if header.count(h) > 1)
        raise RecordError(f"Two columns have the same name: “{repeated}”.")
    return delimiter, header


def _records_as_table(name: str, sha256: str, data: Any, column_map: Mapping[str, str], max_rows: int) -> Table | None:
    """A JSON array of flat objects is a table too."""
    if not isinstance(data, list) or not data or not all(isinstance(r, dict) for r in data):
        return None
    if any(isinstance(v, dict | list) for record in data[:50] for v in record.values()):
        return None
    header = list(dict.fromkeys(str(k) for record in data for k in record))
    stream = io.StringIO()
    writer = csv.writer(stream, lineterminator="\n")
    writer.writerow(header)
    writer.writerows([["" if r.get(h) is None else str(r.get(h)) for h in header] for r in data])
    return Table(name, sha256, header, stream.getvalue(), ",", column_map, max_rows)


# --- values ---------------------------------------------------------------------------------


def number(text: str) -> float | None:
    try:
        value = float(text)
    except ValueError:
        return None
    return value if value == value and abs(value) != float("inf") else None


def numbers(values: list[str], column: str) -> list[float]:
    found = []
    for index, text in enumerate(values):
        value = number(text)
        if value is None:
            raise RecordError(f"Row {index + 1} has “{text[:40]}” in “{column}”, which is not a number.")
        found.append(value)
    return found


def as_decimal(value: Any) -> Decimal | None:
    """A reported number, whether written as JSON number or as text such as ``"87.1%"``."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        parsed = Decimal(str(value).strip().rstrip("%").strip())
    except InvalidOperation:
        return None
    return parsed if parsed.is_finite() else None


def rounding_unit(value: Decimal) -> Decimal:
    """The size of the last digit that was written down: 0.87 -> 0.01."""
    exponent = value.as_tuple().exponent
    return Decimal(1).scaleb(exponent if isinstance(exponent, int) and exponent < 0 else 0)


def normalise_labels(*columns: list[str]) -> list[list[str]]:
    """Make labels comparable: ``1`` equals ``1.0`` and ``Yes`` equals ``yes``."""
    if all(number(v) is not None for column in columns for v in column):
        return [[repr(float(v)) for v in column] for column in columns]
    return [[v.casefold() for v in column] for column in columns]


_DATE_ONLY = re.compile(r"\d{4}([-/.]\d{1,2}([-/.]\d{1,2})?)?")


def moments(values: list[str], column: str) -> tuple[list[datetime], bool]:
    """Parse dates and times. The flag says whether any value carries a time of day."""
    parsed: list[datetime] = []
    has_time = False
    for index, text in enumerate(values):
        moment, timed = _moment(text)
        if moment is None:
            raise RecordError(
                f"Row {index + 1} has “{text[:40]}” in “{column}”. "
                "Use ISO dates such as 2026-03-31 or 2026-03-31T14:00:00Z."
            )
        parsed.append(moment)
        has_time = has_time or timed
    return parsed, has_time


def _moment(text: str) -> tuple[datetime | None, bool]:
    if _DATE_ONLY.fullmatch(text):
        parts = [int(p) for p in re.split(r"[-/.]", text)] + [1, 1]
        try:
            day = date(parts[0], parts[1], parts[2])
        except ValueError:
            return None, False
        return datetime(day.year, day.month, day.day, tzinfo=UTC), False
    if re.fullmatch(r"\d{10}(\d{3})?(\.\d+)?", text):  # Unix seconds or milliseconds
        seconds = float(text) / (1000 if len(text.split(".")[0]) == 13 else 1)
        return datetime.fromtimestamp(seconds, UTC), True
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None, False
    return (moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)), True
