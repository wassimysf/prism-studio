"""The audit checks. Each one recomputes something from imported records.

A check reports what the records show. Whether a problem *contradicts* the study depends on what was
claimed, so ``needs_claim`` checks only become contradictions when a claim covers them; otherwise they
are raised for review.
"""

from __future__ import annotations

import math
import re
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from prism_studio.audit import metrics
from prism_studio.audit.records import (
    Dataset,
    Document,
    RecordError,
    Table,
    as_decimal,
    moments,
    normalise_labels,
    number,
    numbers,
    rounding_unit,
    tidy,
)

CONTRADICTION = "contradiction"
REVIEW = "needs_review"
FAILED = "could_not_run"
CONSISTENT = "consistent"
NOT_RUN = "not_applicable"
SEVERITY = (CONTRADICTION, REVIEW, FAILED, CONSISTENT, NOT_RUN)

MAX_EXAMPLES = 10


@dataclass
class Finding:
    """What one file (or pair of files) shows. ``examples`` can hold identifiers from the records and
    is therefore never sent to a model provider."""

    status: str
    message: str
    files: list[str]
    facts: dict[str, Any] = field(default_factory=dict)
    examples: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Template:
    file: str
    content: str


@dataclass(frozen=True)
class Check:
    id: str
    title: str
    question: str
    records: str
    remedy: str
    topics: re.Pattern[str]
    run: Callable[[Dataset], list[Finding]]
    templates: tuple[Template, ...]
    needs_claim: bool = False


def worst(statuses: Iterable[str]) -> str:
    return min(statuses, key=SEVERITY.index, default=NOT_RUN)


def _plural(count: int, singular: str, plural: str | None = None) -> str:
    return f"{count:,} {singular if count == 1 else plural or singular + 's'}"


def _per_table(dataset: Dataset, columns: tuple[str, ...], inspect: Callable[[Table], Finding | None]) -> list[Finding]:
    """Run on every table that has the columns. A bad file is reported, and the others still run."""
    findings = []
    for table in dataset.tables:
        if not table.has(*columns):
            continue
        try:
            finding = inspect(table)
        except RecordError as exc:
            finding = Finding(FAILED, str(exc), [table.name])
        if finding:
            findings.append(finding)
    return findings


# --- groups and samples shared between training and held-out data ----------------------------


def _shared(table: Table, canonical: str) -> tuple[int, int, dict[str, int], list[str]]:
    members: dict[str, dict[str, set[str]]] = defaultdict(lambda: {"train": set(), "held-out": set()})
    for fold, role, key in zip(table.folds(), table.splits(), table.filled(canonical), strict=True):
        members[fold][role].add(key)
    per_fold: dict[str, int] = {}
    shared: set[str] = set()
    for fold, roles in members.items():
        if not roles["train"] or not roles["held-out"]:
            where = "The file" if fold == "all" else f"Fold “{fold}”"
            raise RecordError(f"{where} needs both training and held-out rows.")
        both = roles["train"] & roles["held-out"]
        per_fold[fold] = len(both)
        shared |= both
    total = len({k for roles in members.values() for part in roles.values() for k in part})
    return len(shared), total, per_fold, sorted(shared)[:MAX_EXAMPLES]


def _overlap(table: Table, canonical: str, noun: str) -> Finding:
    count, total, per_fold, examples = _shared(table, canonical)
    column = table.locate(canonical)
    facts = {
        "column": column,
        "shared": count,
        "total": total,
        "folds_affected": sum(1 for n in per_fold.values() if n),
        "folds": len(per_fold),
        "rows": table.row_count,
    }
    if count:
        message = (
            f"{_plural(count, noun)} of {total:,} (column “{column}”) "
            f"{'is' if count == 1 else 'are'} in both training and held-out data."
        )
        return Finding(CONTRADICTION, message, [table.name], facts, examples)
    return Finding(
        CONSISTENT, f"None of the {total:,} {noun}s is in both training and held-out data.", [table.name], facts
    )


def _spread_over_folds(table: Table) -> Finding | None:
    """Fold files without a split column: each row is held out in its fold and used for training in the
    others, so a group that spans folds is on both sides."""
    if table.locate("split") or not table.has("fold", "group_id"):
        return None
    places: dict[str, set[str]] = defaultdict(set)
    for fold, group in zip(table.filled("fold"), table.filled("group_id"), strict=True):
        places[group].add(fold)
    folds = {f for found in places.values() for f in found}
    if len(folds) < 2:
        return None
    spread = sorted(g for g, found in places.items() if len(found) > 1)
    column = table.locate("group_id")
    facts = {"column": column, "shared": len(spread), "total": len(places), "folds": len(folds)}
    if spread:
        return Finding(
            REVIEW,
            f"{_plural(len(spread), 'group')} of {len(places):,} (column “{column}”) appear in more than one fold. "
            "If the folds were used for cross-validation, those groups were trained on and tested on.",
            [table.name],
            facts,
            spread[:MAX_EXAMPLES],
        )
    return Finding(CONSISTENT, f"Each of the {len(places):,} groups stays in one fold.", [table.name], facts)


def group_overlap(dataset: Dataset) -> list[Finding]:
    explicit = _per_table(dataset, ("split", "group_id"), lambda t: _overlap(t, "group_id", "group"))
    return explicit + _per_table(dataset, ("fold", "group_id"), _spread_over_folds)


def sample_overlap(dataset: Dataset) -> list[Finding]:
    return _per_table(dataset, ("split", "sample_id"), lambda t: _overlap(t, "sample_id", "sample"))


# --- time order --------------------------------------------------------------------------------


def _time_order(table: Table) -> Finding:
    column = str(table.locate("timestamp"))
    times, has_time = moments(table.filled("timestamp"), column)
    folds: dict[str, dict[str, list[Any]]] = defaultdict(lambda: {"train": [], "held-out": []})
    for fold, role, moment in zip(table.folds(), table.splits(), times, strict=True):
        folds[fold][role].append(moment)
    late, tied, details = [], [], []
    for fold, roles in folds.items():
        if not roles["train"] or not roles["held-out"]:
            where = "The file" if fold == "all" else f"Fold “{fold}”"
            raise RecordError(f"{where} needs both training and held-out rows.")
        last, first = max(roles["train"]), min(roles["held-out"])
        after = sum(1 for moment in roles["train"] if moment >= first)
        if last > first or (last == first and has_time):
            late.append(fold)
        elif last == first:
            tied.append(fold)
        details.append(
            {
                "fold": fold,
                "last_training": last.isoformat() if has_time else last.date().isoformat(),
                "first_held_out": first.isoformat() if has_time else first.date().isoformat(),
                "training_rows_not_earlier": after,
            }
        )
    facts = {"column": column, "folds": len(folds), "folds_out_of_order": len(late), "detail": details[:50]}
    if late:
        bad = next(d for d in details if d["fold"] == late[0])
        where = "" if late[0] == "all" else f" For example, fold “{late[0]}”:"
        message = (
            f"Training data is not strictly earlier than held-out data in {len(late)} of "
            f"{_plural(len(folds), 'fold')}.{where} training runs to {bad['last_training']}, "
            f"and held-out data starts at {bad['first_held_out']}."
        )
        return Finding(CONTRADICTION, message.replace(". training", ". Training"), [table.name], facts)
    if tied:
        return Finding(
            REVIEW,
            f"In {_plural(len(tied), 'fold')}, training ends on the same date that held-out data starts. "
            "The dates have no time of day, so the order within that date is unknown.",
            [table.name],
            facts,
        )
    message = f"All training data is earlier than the held-out data in {_plural(len(folds), 'fold')}."
    return Finding(CONSISTENT, message, [table.name], facts)


def time_order(dataset: Dataset) -> list[Finding]:
    return _per_table(dataset, ("split", "timestamp"), _time_order)


# --- reported numbers --------------------------------------------------------------------------


@dataclass
class _Reported:
    document: Document
    raw_name: str
    value: Any
    file: str | None
    split: str | None
    strict: bool


def _reported_metrics(dataset: Dataset) -> list[_Reported]:
    found = []
    for document in dataset.documents:
        for _, item in document.objects():
            file = item.get("predictions_file")
            split = item.get("split") if isinstance(item.get("split"), str) else None
            if "reported_metric_name" in item and "reported_metric_value" in item:
                name = str(item["reported_metric_name"])
                found.append(_Reported(document, name, item["reported_metric_value"], file, split, True))
            for key, strict in (("reported_metrics", True), ("metrics", False)):
                block = item.get(key)
                if isinstance(block, dict):
                    entries = [(str(k), v, file, split) for k, v in block.items()]
                elif isinstance(block, list):
                    entries = [
                        (str(e["name"]), e["value"], e.get("predictions_file") or file, e.get("split") or split)
                        for e in block
                        if isinstance(e, dict) and "name" in e and "value" in e
                    ]
                else:
                    continue
                found.extend(
                    _Reported(document, n, v, f, s, strict)
                    for n, v, f, s in entries
                    if strict or (metrics.metric_name(n) and as_decimal(v) is not None)
                )
    return found


def _named_tables(
    dataset: Dataset, tables: list[Table], file: str | None, columns: str
) -> tuple[list[Table], str | None]:
    if not file:
        return tables, None
    chosen = [t for t in tables if t.name == file]
    if chosen:
        return chosen, None
    known = any(t.name == file for t in dataset.tables)
    reason = f"does not have the columns {columns}" if known else "is not in this project"
    return [], f"The report names “{file}”, which {reason}."


def _rows(table: Table, split: str | None) -> dict[str, list[list[int]]]:
    """The ways a metric is commonly aggregated: name -> groups of row numbers to average over."""
    everything = list(range(table.row_count))
    choices: dict[str, list[int]] = {}
    if table.locate("split"):
        if split:
            names = [v.lower() for v in table.column("split")]
            choices[f"“{split}” rows"] = [i for i in everything if names[i] == split.lower()]
        else:
            roles = table.splits()
            choices["held-out rows"] = [i for i in everything if roles[i] == "held-out"]
            choices["all rows"] = everything
    else:
        choices["all rows"] = everything
    ways: dict[str, list[list[int]]] = {}
    for name, rows in choices.items():
        if not rows:
            continue
        ways[name] = [rows]
        if table.locate("fold"):
            folds = table.column("fold")
            grouped: dict[str, list[int]] = defaultdict(list)
            for i in rows:
                grouped[folds[i]].append(i)
            if len(grouped) > 1:
                ways[f"mean over folds, {name}"] = list(grouped.values())
    if not ways:
        raise RecordError(f"There are no rows with “{split}” in “{table.locate('split')}”.")
    return ways


def _compute(table: Table, metric: str, groups: list[list[int]]) -> float:
    def pick(values: list[Any], rows: list[int]) -> list[Any]:
        return [values[i] for i in rows]

    results = []
    if metric in metrics.NUMBER_METRICS:
        true = numbers(table.filled("y_true"), str(table.locate("y_true")))
        pred = numbers(table.filled("y_pred"), str(table.locate("y_pred")))
        measure: Callable[[Any, Any], float] = metrics.NUMBER_METRICS[metric]
        pairs: tuple[list[Any], list[Any]] = (true, pred)
    elif metric in metrics.SCORE_METRICS:
        (labels,) = normalise_labels(table.filled("y_true"))
        measure = metrics.SCORE_METRICS[metric]
        pairs = (labels, numbers(table.filled("y_score"), str(table.locate("y_score"))))
    else:
        left, right = normalise_labels(table.filled("y_true"), table.filled("y_pred"))
        measure, pairs = metrics.LABEL_METRICS[metric], (left, right)
    for rows in groups:
        results.append(measure(pick(pairs[0], rows), pick(pairs[1], rows)))
    return math.fsum(results) / len(results)


def _agreement(reported: Decimal, computed: float) -> str:
    """Compare at the precision the report used."""
    gap = abs(Decimal(repr(computed)) - reported)
    noise = max(Decimal("1e-9"), abs(reported) * Decimal("1e-9"))
    unit = rounding_unit(reported)
    if gap <= unit / 2 + noise:
        return CONSISTENT
    return REVIEW if gap <= unit + noise else CONTRADICTION


def _readings(metric: str, value: Decimal, raw: Any) -> list[tuple[Decimal, str]]:
    """0.871 is a fraction; 87.1 for a metric that cannot exceed 1 is a percentage."""
    percent = value.scaleb(-2)
    if isinstance(raw, str) and raw.strip().endswith("%"):
        return [(percent, f"{value}%")]
    if metric in metrics.FRACTIONS and abs(value) > 1:
        return [(percent, f"{value}%")] + ([(value, str(value))] if metric == "mape" else [])
    return [(value, str(value))]


def _same_as(table: Table, metric: str, reading: Decimal, ways: dict[str, list[list[int]]]) -> str | None:
    """Name another metric that reproduces the reported value, when the match is unlikely to be chance."""
    if rounding_unit(reading) > Decimal("0.001"):
        return None
    family = metrics.NUMBER_METRICS if metric in metrics.NUMBER_METRICS else metrics.LABEL_METRICS
    for other in family:
        for groups in ways.values():
            try:
                value = _compute(table, other, groups)
            except (ValueError, RecordError):
                continue
            if other != metric and math.isfinite(value) and _agreement(reading, value) == CONSISTENT:
                return other
    return None


def _compare_metric(table: Table, item: _Reported, metric: str, value: Decimal) -> Finding:
    ways = _rows(table, item.split)
    computed: dict[str, float] = {}
    for name, groups in ways.items():
        try:
            result = _compute(table, metric, groups)
        except RecordError:
            raise
        except ValueError as exc:  # the metric is undefined for these rows
            raise RecordError(str(exc)) from exc
        if math.isfinite(result):
            computed[name] = result
    if not computed:
        raise RecordError("The metric is undefined for these rows.")
    files = [item.document.name, table.name]
    outcomes = [
        (_agreement(reading, result), reading, shown, name, result)
        for reading, shown in _readings(metric, value, item.value)
        for name, result in computed.items()
    ]
    status, reading, shown, name, result = min(outcomes, key=lambda o: SEVERITY[::-1].index(o[0]))
    if status == CONTRADICTION:
        status, reading, shown, name, result = min(outcomes, key=lambda o: abs(float(o[1]) - o[4]))
    label = metrics.metric_label(metric)
    facts = {
        "metric": metric,
        "reported": shown,
        "recomputed": {k: round(v, 6) for k, v in computed.items()},
        "rows": table.row_count,
    }
    if status == CONSISTENT:
        return Finding(
            CONSISTENT, f"Reported {label} {shown} matches the predictions ({result:.4g}, {name}).", files, facts
        )
    if status == REVIEW:
        return Finding(
            REVIEW,
            f"Reported {label} {shown} is off by one in the last digit: the predictions give {result:.6g} ({name}). "
            "It may have been cut off instead of rounded.",
            files,
            facts,
        )
    message = f"Reported {label} is {shown}, but the predictions give {result:.4g} ({name})."
    twin = _same_as(table, metric, reading, ways)
    if twin:
        facts["matches_other_metric"] = twin
        message += f" The reported number equals the {metrics.metric_label(twin)} instead."
    return Finding(CONTRADICTION if item.strict else REVIEW, message, files, facts)


def metric_match(dataset: Dataset) -> list[Finding]:
    findings = []
    predictions = [t for t in dataset.tables if t.has("y_true") and (t.has("y_pred") or t.has("y_score"))]
    for item in _reported_metrics(dataset):
        metric, value = metrics.metric_name(item.raw_name), as_decimal(item.value)
        source = item.document.name
        if metric is None or value is None:
            reason = "is not a metric PRISM can recompute" if metric is None else "has no numeric value"
            findings.append(Finding(FAILED, f"“{item.raw_name}” {reason}.", [source]))
            continue
        needed = "y_score" if metric in metrics.SCORE_METRICS else "y_pred"
        usable, problem = _named_tables(
            dataset, [t for t in predictions if t.has(needed)], item.file, f"y_true and {needed}"
        )
        if problem:
            findings.append(Finding(FAILED, problem, [source]))
            continue
        if not usable:
            if item.strict:
                text = f"{item.raw_name} is reported, but no file has the columns y_true and {needed}."
                findings.append(Finding(NOT_RUN, text, [source]))
            continue
        results = []
        for table in usable:
            try:
                results.append(_compare_metric(table, item, metric, value))
            except RecordError as exc:
                results.append(Finding(FAILED, str(exc), [source, table.name]))
        findings.append(_one_of(results, f"reported {metrics.metric_label(metric)} {item.value}", "predictions_file"))
    return findings


def _one_of(results: list[Finding], what: str, key: str) -> Finding:
    """Several files could be the source of a number. Any match settles it; no match is ambiguous."""
    if len(results) == 1:
        return results[0]
    for status in (CONSISTENT, REVIEW):
        for result in results:
            if result.status == status:
                return result
    names = [r.files[-1] for r in results]
    return Finding(
        REVIEW,
        f"None of {len(results)} possible files reproduces the {what}. "
        f"Add “{key}” to the report to say which file it comes from.",
        [results[0].files[0], *names],
        {"candidates": [r.message for r in results][:MAX_EXAMPLES]},
    )


def growth_rate(dataset: Dataset) -> list[Finding]:
    findings = []
    series = [t for t in dataset.tables if t.has("year", "value")]
    for document in dataset.documents:
        for _, item in document.objects():
            if not {"start_year", "end_year", "claimed_cagr"} <= item.keys():
                continue
            start, end = as_decimal(item["start_year"]), as_decimal(item["end_year"])
            claimed = as_decimal(item["claimed_cagr"])
            if start is None or end is None or claimed is None or end <= start:
                text = "start_year, end_year and claimed_cagr must be numbers, with end_year after start_year."
                findings.append(Finding(FAILED, text, [document.name]))
                continue
            usable, problem = _named_tables(dataset, series, item.get("values_file"), "year and value")
            if problem:
                findings.append(Finding(FAILED, problem, [document.name]))
            elif not usable:
                text = "A growth rate is claimed, but no file has the columns year and value."
                findings.append(Finding(NOT_RUN, text, [document.name]))
            else:
                results = [_growth(t, document, int(start), int(end), claimed, item["claimed_cagr"]) for t in usable]
                findings.append(_one_of(results, f"claimed growth of {item['claimed_cagr']}", "values_file"))
    return findings


def _growth(table: Table, document: Document, start: int, end: int, claimed: Decimal, raw: Any) -> Finding:
    files = [document.name, table.name]
    try:
        years = numbers(table.filled("year"), str(table.locate("year")))
        values = numbers(table.filled("value"), str(table.locate("value")))
        if len(set(years)) != len(years):
            raise RecordError("A year appears more than once. Use one total per year.")
        by_year = dict(zip(years, values, strict=True))
        missing = [str(y) for y in (start, end) if y not in by_year]
        if missing:
            raise RecordError(f"There is no value for {' or '.join(missing)}.")
        if by_year[start] <= 0 or by_year[end] <= 0:
            raise RecordError("A growth rate needs positive start and end values.")
    except RecordError as exc:
        return Finding(FAILED, str(exc), files)
    computed = (by_year[end] / by_year[start]) ** (1 / (end - start)) - 1
    readings = [(claimed.scaleb(-2), f"{claimed}%")] if str(raw).strip().endswith("%") else [(claimed, str(raw))]
    if abs(claimed) > 1 and len(readings) == 1 and not str(raw).strip().endswith("%"):
        readings.append((claimed.scaleb(-2), f"{claimed}%"))
    status, shown = min(
        ((_agreement(reading, computed), shown) for reading, shown in readings),
        key=lambda o: SEVERITY[::-1].index(o[0]),
    )
    facts = {
        "claimed": shown,
        "recomputed": round(computed, 6),
        "start": {"year": start, "value": by_year[start]},
        "end": {"year": end, "value": by_year[end]},
    }
    text = f"Compound annual growth from {start} to {end} is {computed:.2%}; the report says {shown}."
    return Finding(status, text, files, facts)


# --- completeness of reporting -------------------------------------------------------------------


def _run_ids(value: Any) -> set[str] | None:
    if not isinstance(value, list):
        return None
    found = set()
    for entry in value:
        if isinstance(entry, dict):
            entry = next((entry[k] for k in ("id", "run_id", "trial_id", "name") if k in entry), None)
        if entry is None or isinstance(entry, dict | list):
            return None
        found.add(str(entry).strip())
    return found


def _registry(registered: set[str], reported: set[str], excluded: set[str], files: list[str]) -> Finding:
    omitted = sorted(registered - reported - excluded)
    unknown = sorted(reported - registered)
    facts = {
        "registered": len(registered),
        "reported": len(reported),
        "omitted": len(omitted),
        "not_registered": len(unknown),
        "excluded_with_reason": len(excluded & registered),
    }
    parts = []
    if omitted:
        verb = "was" if len(omitted) == 1 else "were"
        parts.append(f"{len(omitted):,} of {_plural(len(registered), 'registered run')} {verb} not reported.")
    if unknown:
        verb = "was" if len(unknown) == 1 else "were"
        parts.append(f"{_plural(len(unknown), 'reported run')} {verb} never registered.")
    if parts:
        return Finding(CONTRADICTION, " ".join(parts), files, facts, [*omitted, *unknown][:MAX_EXAMPLES])
    text = f"All {_plural(len(registered), 'registered run')} are accounted for."
    if excluded & registered:
        text += f" {len(excluded & registered)} were excluded with a stated reason."
    return Finding(CONSISTENT, text, files, facts)


def run_registry(dataset: Dataset) -> list[Finding]:
    findings = []
    for document in dataset.documents:
        for _, item in document.objects():
            if not {"registered_runs", "reported_runs"} <= item.keys():
                continue
            registered, reported = _run_ids(item["registered_runs"]), _run_ids(item["reported_runs"])
            if not registered or reported is None:
                text = "registered_runs and reported_runs must be lists of run names."
                findings.append(Finding(FAILED, text, [document.name]))
                continue
            stated = [
                e for e in item.get("excluded_runs") or [] if isinstance(e, dict) and str(e.get("reason") or "").strip()
            ]
            findings.append(_registry(registered, reported, _run_ids(stated) or set(), [document.name]))

    def from_table(table: Table) -> Finding:
        flags = {"true": True, "yes": True, "1": True, "y": True, "false": False, "no": False, "0": False, "n": False}
        runs, values = table.filled("run_id"), [v.lower() for v in table.filled("reported")]
        wrong = next((v for v in values if v not in flags), None)
        if wrong is not None:
            raise RecordError(f"“{table.locate('reported')}” contains “{wrong[:40]}”. Use true or false.")
        reported = {r for r, v in zip(runs, values, strict=True) if flags[v]}
        return _registry(set(runs), reported, set(), [table.name])

    return findings + _per_table(dataset, ("run_id", "reported"), from_table)


# --- features that give the answer away ------------------------------------------------------------


def _correlation(left: list[float], right: list[float]) -> float | None:
    n = len(left)
    a, b = math.fsum(left) / n, math.fsum(right) / n
    spread = math.fsum((x - a) ** 2 for x in left) * math.fsum((y - b) ** 2 for y in right)
    if spread <= 0:
        return None
    return math.fsum((x - a) * (y - b) for x, y in zip(left, right, strict=True)) / math.sqrt(spread)


def _target_copy(table: Table) -> Finding | None:
    target_name = str(table.locate("target"))
    if table.locate("y_pred") or table.locate("y_score"):
        return None  # a predictions file, not a feature table
    target = table.filled("target")
    roles = {table.locate(c) for c in ("fold", "split", "group_id", "sample_id", "timestamp", "run_id")}
    features = [h for h in table.header if h != target_name and h not in roles]
    if len(features) < 2 or len(target) < 20 or len(set(target)) < 2:
        return None
    numeric_target = [number(v) for v in target]
    copies, close = [], []
    for name in features:
        values = table.raw(name)
        distinct = len(set(values))
        few_values = distinct == len(set(target)) and distinct <= max(20, len(values) // 5)
        if few_values and len(set(zip(values, target, strict=True))) == distinct:
            copies.append(name)  # a one-to-one recoding
            continue
        numeric = [number(v) for v in values]
        if None in numeric or None in numeric_target:
            continue
        r = _correlation([v for v in numeric if v is not None], [v for v in numeric_target if v is not None])
        if r is not None and abs(r) > 0.999999:
            copies.append(name)
        elif r is not None and abs(r) >= 0.99:
            close.append(f"{name} (r = {r:.3f})")
    facts = {"target": target_name, "features": len(features), "rows": len(target), "copies": copies, "close": close}
    if copies:
        listed = ", ".join(f"“{c}”" for c in copies[:5])
        verb = "is an exact recoding" if len(copies) == 1 else "are exact recodings"
        return Finding(CONTRADICTION, f"{listed} {verb} of the target “{target_name}”.", [table.name], facts)
    if close:
        text = f"Almost a copy of the target “{target_name}”: {', '.join(close[:5])}."
        return Finding(REVIEW, text, [table.name], facts)
    text = f"None of {len(features)} features is a copy of the target “{target_name}”."
    return Finding(CONSISTENT, text, [table.name], facts)


def target_copy(dataset: Dataset) -> list[Finding]:
    return _per_table(dataset, ("target",), _target_copy)


# --- declared settings ----------------------------------------------------------------------------

_SETTINGS: dict[str, tuple[str, set[str], set[str]]] = {
    # key: (what it means, values that break a sound protocol, values that respect it)
    "selection_split": (
        "Model selection used",
        {"test", "test_set", "held_out", "holdout", "final_test"},
        {"validation", "val", "validation_set", "inner_cv", "nested_cv", "cross_validation", "cv", "train", "training"},
    ),
    "preprocessing_fit_scope": ("Preprocessing was fitted on", set(), set()),
    "feature_selection_fit_scope": ("Feature selection was fitted on", set(), set()),
    "resampling_scope": ("Resampling was applied to", set(), set()),
}
_WHOLE = {
    "all",
    "all_data",
    "full",
    "full_data",
    "full_dataset",
    "entire_dataset",
    "entire_data",
    "whole_dataset",
    "global",
}
_TRAIN_ONLY = {"train", "training", "train_only", "training_only", "training_data", "training_fold", "training_folds",
               "train_fold", "within_fold", "within_cv_fold", "per_fold", "inside_fold", "fold"}  # fmt: skip


def protocol_settings(dataset: Dataset) -> list[Finding]:
    findings = []
    for document in dataset.documents:
        for _, item in document.objects():
            for key in _SETTINGS.keys() & item.keys():
                meaning, bad, good = _SETTINGS[key]
                bad, good = bad or _WHOLE, good or _TRAIN_ONLY
                value = tidy(str(item[key]))
                facts = {"setting": key, "value": str(item[key])}
                shown = str(item[key]).replace("_", " ")
                if value in bad:
                    status, text = CONTRADICTION, f"{meaning} “{shown}”, so held-out data influenced the model."
                elif value in good:
                    status, text = CONSISTENT, f"{meaning} “{shown}”."
                else:
                    status, text = REVIEW, f"{meaning} “{shown}”, which PRISM does not recognise."
                findings.append(Finding(status, text, [document.name], facts))
    return findings


def _topics(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern, re.IGNORECASE | re.DOTALL | re.VERBOSE)


_UNITS = (
    r"(?:patient|participant|subject|person|people|individual|user|customer|client|household"
    r"|entit(?:y|ie)|group|site|cluster)s?"
)

CHECKS: tuple[Check, ...] = (
    Check(
        id="group_overlap",
        title="Groups kept apart",
        question="Is any patient, customer or other group in both training and held-out data?",
        records="A table with split and group_id. Add fold for cross-validation.",
        remedy="Split by group (for example with GroupKFold), rerun the evaluation and export the new assignments.",
        topics=_topics(
            rf"group[-\s]?(?:aware|wise|based|level|disjoint|k-?fold|cross)|GroupKFold|leave-one-(?:subject|patient|group)"
            rf"|\b{_UNITS}\b.*\b(?:disjoint|overlap\w*|isolat\w*|separat\w*|exclusive\w*|both|never|only\s+one|single|entirely|same\s+fold)\b"
            rf"|\b(?:no|disjoint)\s+{_UNITS}\b"
        ),
        run=group_overlap,
        templates=(Template("fold_assignments.csv", "fold,group_id,split\n"),),
        needs_claim=True,
    ),
    Check(
        id="sample_overlap",
        title="Samples used once",
        question="Is any sample in both training and held-out data, for example after oversampling?",
        records="A table with split and sample_id. Add fold for cross-validation.",
        remedy="Split first, then oversample or augment the training part only.",
        topics=_topics(
            r"oversampl|resampl|\bSMOTE\b|augment|duplicat"
            r"|\b(?:sample|record|observation|image|row|example)s?\b.*\b(?:both|overlap\w*|disjoint|only\s+once|twice)\b"
            r"|(?:train\w*|test|held[-\s]?out)\b.*\b(?:overlap\w*|untouched|disjoint|unseen|separate)\b"
            r"|\b(?:untouched|unseen|separate)\b.*\b(?:test|held[-\s]?out)"
        ),
        run=sample_overlap,
        templates=(Template("sample_assignments.csv", "sample_id,split\n"),),
    ),
    Check(
        id="time_order",
        title="Training before testing",
        question="Is all training data earlier than the data it is tested on?",
        records="A table with split and timestamp. Add fold for rolling windows.",
        remedy="Train only on data from before each test period, rerun the forecast and export the new windows.",
        topics=_topics(
            r"chronolog|temporal|time[-\s]?(?:ordered|series\s+split|based\s+split|aware)|rolling[-\s]origin|walk[-\s]forward"
            r"|forward[-\s]in[-\s]time|future\s+(?:data|information|observation|value|outcome)|out[-\s]of[-\s]time"
            r"|train\w*\b.*\b(?:precede\w*|before|earlier\s+than|prior\s+to)\b.*\b(?:validat|test|held|evaluat)"
            r"|(?:validat|test|held|evaluat)\w*\b.*\b(?:after|later\s+than|follow\w*)\b.*\btrain"
        ),
        run=time_order,
        templates=(Template("time_windows.csv", "fold,split,timestamp\n"),),
        needs_claim=True,
    ),
    Check(
        id="metric_match",
        title="Reported metrics",
        question="Do the reported metrics follow from the predictions?",
        records="A table with y_true and y_pred (or y_score), and a JSON file with reported_metrics.",
        remedy="Recalculate the metric from the final predictions and correct the report.",
        topics=_topics(
            r"\b(?:macro|micro|weighted)\b|\bF1\b|accuracy|\bprecision\b|\brecall\b|\bAU(?:RO)?C\b|\bMAE\b|\bR?MSE\b|\bMAPE\b"
            r"|\bMCC\b|kappa|\bR(?:²|2)\b|brier|mean\s+(?:absolute|squared)|sensitivity"
        ),
        run=metric_match,
        templates=(
            Template("predictions.csv", "y_true,y_pred\n"),
            Template(
                "report.json",
                '{\n  "reported_metrics": [\n    {"name": "", "value": null, "predictions_file": ""}\n  ]\n}\n',
            ),
        ),
    ),
    Check(
        id="run_registry",
        title="All runs reported",
        question="Were any registered runs left out of the report?",
        records="A JSON file with registered_runs and reported_runs, or a table with run_id and reported.",
        remedy="Report every registered run, or list exclusions with a reason in excluded_runs.",
        topics=_topics(
            r"pre-?regist|\bregister\w*\b.*\b(?:run|trial|experiment)"
            r"|\b(?:all|every|each|no)\b.*\b(?:run|trial|experiment)s?\b"
            r"|\b(?:run|trial|experiment)s?\b.*\b(?:reported|published|excluded|omitted|included)\b"
        ),
        run=run_registry,
        templates=(
            Template("runs.csv", "run_id,reported\n"),
            Template("runs.json", '{\n  "registered_runs": [],\n  "reported_runs": [],\n  "excluded_runs": []\n}\n'),
        ),
    ),
    Check(
        id="target_copy",
        title="No answer in the features",
        question="Is any feature a copy of the value being predicted?",
        records="A feature table with a target column and at least 20 rows.",
        remedy="Remove features that are derived from the target or only known after the outcome.",
        topics=_topics(
            r"target[-\s](?:leak|deriv)|\bleakage\b|pre-?outcome"
            r"|\b(?:feature|predictor|input|covariate)s?\b.*\b(?:target|label|outcome)\b"
        ),
        run=target_copy,
        templates=(Template("features.csv", "target,feature_1,feature_2\n"),),
    ),
    Check(
        id="protocol_settings",
        title="Declared settings",
        question="Do the recorded settings keep held-out data out of model building?",
        records=(
            "A JSON file with selection_split, preprocessing_fit_scope, "
            "feature_selection_fit_scope or resampling_scope."
        ),
        remedy="Fit every step on training data only and choose models on validation data.",
        topics=_topics(
            r"hyper-?parameter|\btun(?:ed|ing)\b|model\s+selection|early\s+stopping"
            r"|\b(?:select|chosen|choos)\w*\b.*\b(?:validation|test)\b"
            r"|(?:scal(?:ing|er|ed)|standardi[sz]|normali[sz]|preprocess|imput|feature\s+selection|oversampl|resampl|SMOTE)"
            r".*\b(?:folds?|train\w*|within|only|split)\b"
        ),
        run=protocol_settings,
        templates=(
            Template(
                "protocol.json",
                '{\n  "selection_split": "",\n  "preprocessing_fit_scope": "",\n'
                '  "feature_selection_fit_scope": "",\n  "resampling_scope": ""\n}\n',
            ),
        ),
        needs_claim=True,
    ),
    Check(
        id="growth_rate",
        title="Growth rates",
        question="Does the claimed compound annual growth rate follow from the yearly figures?",
        records="A table with year and value, and a JSON file with start_year, end_year and claimed_cagr.",
        remedy="Recalculate the rate from the first and last yearly figures and correct the report.",
        topics=_topics(r"\bCAGR\b|growth\s+rate|annual(?:i[sz]ed)?\s+growth|compound\w*\s+(?:annual|growth)"),
        run=growth_rate,
        templates=(
            Template("yearly_values.csv", "year,value\n"),
            Template("growth.json", '{\n  "start_year": null,\n  "end_year": null,\n  "claimed_cagr": null\n}\n'),
        ),
    ),
)

CHECKS_BY_ID = {check.id: check for check in CHECKS}


def checks_for(statement: str) -> list[str]:
    """Which checks speak to a claim, judged from its wording."""
    opening = statement[:1000]  # keeps matching fast whatever is typed
    return [check.id for check in CHECKS if check.topics.search(opening)]
