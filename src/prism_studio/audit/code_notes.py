"""Read imported Python as text and point at lines worth a second look.

Code is parsed, never imported or run. A note is a question for the author, not a finding: it never
changes the verdict of an audit.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass

from prism_studio.audit.records import TextFile

SPLITTERS = {"train_test_split", "split", "cross_val_score", "cross_validate", "cross_val_predict"}
UNGROUPED = {"KFold", "StratifiedKFold", "ShuffleSplit", "StratifiedShuffleSplit", "RepeatedKFold", "train_test_split"}
RESAMPLERS = re.compile(r"smote|oversampl|over_sampl|randomoversampler|undersampl|resample|rebalance|adasyn", re.I)
GROUP_NAMES = re.compile(r"\b\w*(?:group|patient|participant|subject|customer|household|user_id)\w*\b", re.I)
TIME_NAMES = re.compile(r"timestamp|datetime|to_datetime|TimeSeries|\btime_|_time\b|\bdates?\b|\bt(?:tr|te)\b", re.I)
TEST_DATA = re.compile(r"^(?:x|y|xs|ys)_?(?:test|te)$|^test_(?:x|y|data|labels|features)$", re.I)
SCORING = re.compile(r"score$|^score|accuracy|f1|_error$|auc", re.I)


Add = Callable[[ast.AST, str, str], None]


@dataclass(frozen=True)
class Note:
    file: str
    line: int
    check: str
    message: str
    code: str


def _name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def _calls(scope: ast.AST) -> list[ast.Call]:
    """Calls in source order, without descending into nested functions."""
    found: list[ast.Call] = []

    def visit(node: ast.AST) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef | ast.Lambda):
                continue
            if isinstance(child, ast.Call):
                found.append(child)
            visit(child)

    visit(scope)
    return sorted(found, key=lambda c: (c.lineno, c.col_offset))


def _scopes(tree: ast.Module) -> Iterator[ast.AST]:
    yield tree
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            yield node


def _keyword(call: ast.Call, name: str) -> object:
    for keyword in call.keywords:
        if keyword.arg == name and isinstance(keyword.value, ast.Constant):
            return keyword.value.value
    return None


def _names(node: ast.AST) -> set[str]:
    return {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}


def review(file: TextFile) -> list[Note]:
    try:
        tree = ast.parse(file.text)
    except (SyntaxError, ValueError, RecursionError, MemoryError) as exc:
        line = getattr(exc, "lineno", None) or 1
        return [Note(file.name, line, "", "This file is not valid Python 3, so it was not reviewed.", "")]
    lines = file.text.splitlines()
    notes: dict[tuple[int, str], Note] = {}

    def add(node: ast.AST, check: str, message: str) -> None:
        line = getattr(node, "lineno", 1)
        code = lines[line - 1].strip()[:200] if line <= len(lines) else ""
        notes.setdefault((line, check), Note(file.name, line, check, message, code))

    has_groups = bool(GROUP_NAMES.search(re.sub(r"GroupKFold|GroupShuffleSplit", "", file.text)))
    has_times = bool(TIME_NAMES.search(file.text))
    for scope in _scopes(tree):
        _ordering(scope, add)
        for call in _calls(scope):
            _splitting(call, has_groups, has_times, add)
        _naming(scope, add)
        _selection(scope, add)
    return sorted(notes.values(), key=lambda n: n.line)[:50]


def _ordering(scope: ast.AST, add: Add) -> None:
    calls = _calls(scope)
    split = next((c for c in calls if _name(c.func) in SPLITTERS), None)
    if split is None:
        return
    for call in calls:
        if (call.lineno, call.col_offset) >= (split.lineno, split.col_offset):
            break
        name = _name(call.func)
        if RESAMPLERS.search(name) or RESAMPLERS.search(_receiver(call)):
            add(call, "sample_overlap", "Data is resampled before it is split.")
        elif name == "fit_transform" and not _within(split, call):
            message = "This step is fitted before the split, so it sees held-out data."
            add(call, "protocol_settings", message)


def _receiver(call: ast.Call) -> str:
    if isinstance(call.func, ast.Attribute):
        value = call.func.value
        return _name(value.func) if isinstance(value, ast.Call) else _name(value)
    return ""


def _within(outer: ast.AST, inner: ast.AST) -> bool:
    return any(node is inner for node in ast.walk(outer))


def _splitting(call: ast.Call, has_groups: bool, has_times: bool, add: Add) -> None:
    name = _name(call.func)
    if name not in UNGROUPED:
        return
    if has_groups:
        message = f"{name} ignores groups, although this file has a group column."
        add(call, "group_overlap", message)
    shuffles = _keyword(call, "shuffle")
    shuffled = shuffles is True or (name in {"train_test_split", "ShuffleSplit"} and shuffles is not False)
    if has_times and shuffled:
        add(call, "time_order", "This split shuffles rows, although this file handles dates.")


def _naming(scope: ast.AST, add: Add) -> None:
    for node in ast.walk(scope):
        if isinstance(node, ast.Assign):
            pairs = [(_name(t), node.value) for t in node.targets]
        elif isinstance(node, ast.Dict):
            keys = zip(node.keys, node.values, strict=True)
            pairs = [(str(k.value), v) for k, v in keys if isinstance(k, ast.Constant)]
        else:
            continue
        for target, value in pairs:
            label = str(target).lower()
            called = {_name(c.func) for c in ast.walk(value) if isinstance(c, ast.Call)}
            if "f1" in label and "accuracy_score" in called and "f1_score" not in called:
                add(value, "metric_match", f"“{target}” is filled with accuracy_score.")
            if "acc" in label and "f1_score" in called and "accuracy_score" not in called:
                add(value, "metric_match", f"“{target}” is filled with f1_score.")
        for _, value in pairs:
            for call in [c for c in ast.walk(value) if isinstance(c, ast.Call)]:
                if _name(call.func) in {"column_stack", "hstack", "c_", "concatenate", "concat"} and call.args:
                    names = {n.lower() for n in _names(call.args[0])}
                    if names & {"x", "features"} and names & {"y", "target", "label", "labels"}:
                        add(call, "target_copy", "The target is joined to the features.")


def _selection(scope: ast.AST, add: Add) -> None:
    for node in ast.walk(scope):
        if isinstance(node, ast.For | ast.ListComp):
            for call in [c for c in ast.walk(node) if isinstance(c, ast.Call)]:
                used = {n for a in call.args for n in _names(a)}
                if SCORING.search(_name(call.func)) and any(TEST_DATA.match(n) for n in used):
                    message = "Test data is scored inside a loop. If the loop picks a model, the test set was used up."
                    add(call, "protocol_settings", message)
        elif (
            isinstance(node, ast.Call)
            and _name(node.func) == "fit"
            and any(TEST_DATA.match(n) for a in node.args for n in _names(a))
        ):
            add(node, "protocol_settings", "A model or step is fitted on test data.")
