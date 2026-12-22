"""Whatever a file contains, an audit finishes and its result can be stored and sent."""

from __future__ import annotations

import csv
import io
import json
import random
import time
from typing import Any

import pytest

from prism_studio.audit.checks import checks_for
from prism_studio.audit.ingest import parse
from prism_studio.core.errors import Invalid
from tests.helpers import audit, check, file

CELLS = [
    "", "a", "1", "1.0", "nan", "inf", "1e400", "0", "-1", "true", "train", "test", "2026-01-01", "2026-13-45",
    "9" * 400, '"', "é", "\u202e", "1,5", "１２", "2026-01-01T00:00:00+99:00", "99999999999", "9999999999999",
]  # fmt: skip
HEADS = [
    "fold", "group_id", "split", "sample_id", "timestamp", "y_true", "y_pred", "y_score", "year", "value", "run_id",
    "reported", "target", "x",
]  # fmt: skip
KEYS = [
    "reported_metric_name", "reported_metric_value", "reported_metrics", "metrics", "registered_runs", "reported_runs",
    "excluded_runs", "start_year", "end_year", "claimed_cagr", "selection_split", "preprocessing_fit_scope",
    "predictions_file", "split", "name", "value", "accuracy", "mae", "roc_auc",
]  # fmt: skip
VALUES: list[Any] = [None, True, 0, -1, 0.5, 1e308, "", "a", "87%", "1e999", [], {}, [[]], ["a", None], 10**400, "test"]


def _json(rng: random.Random, depth: int = 0) -> Any:
    kind = rng.random()
    if depth < 3 and kind < 0.35:
        return {rng.choice(KEYS): _json(rng, depth + 1) for _ in range(rng.randint(0, 6))}
    if depth < 3 and kind < 0.5:
        return [_json(rng, depth + 1) for _ in range(rng.randint(0, 4))]
    return rng.choice([*VALUES, "accuracy", "mae", "p0.csv"])


def _csv(rng: random.Random) -> str:
    stream = io.StringIO()
    writer = csv.writer(stream)
    header, pool = rng.sample(HEADS, rng.randint(1, 8)), rng.sample(CELLS, rng.randint(1, 6))
    writer.writerow(header)
    for _ in range(rng.choice([0, 1, 3, 30])):
        writer.writerow([rng.choice(pool) for _ in header])
    text = stream.getvalue()
    return text[: rng.randint(0, len(text))] if rng.random() < 0.1 else text


@pytest.mark.parametrize("seed", range(40))
def test_random_files(seed: int) -> None:
    rng = random.Random(seed)
    for _ in range(50):
        report = {key: _json(rng, 1) for key in rng.sample(KEYS, 7)}
        files = [file("p0.csv", _csv(rng)), file("p1.csv", _csv(rng)), file("r.json", json.dumps(report))]
        result = audit(files, "No patient is in both training and test data.")
        json.dumps(result, allow_nan=False, ensure_ascii=False).encode()


def test_half_characters_and_oversized_cells() -> None:
    with pytest.raises(Invalid, match="Unicode"):
        parse(".json", b'{"registered_runs": ["\\ud800"], "reported_runs": []}')
    assert parse(".json", b'{"mood": "\\ud83d\\ude00"}').text
    cell = "x" * 200_000
    result = audit([file("s.csv", f"group_id,split\n{cell},train\nb,test\n")], "No patient is in both parts.")
    assert check(result, "group_overlap")["status"] == "could_not_run"
    assert "Line 2" in check(result, "group_overlap")["findings"][0]["message"]


def test_matching_a_claim_is_fast_whatever_is_typed() -> None:
    started = time.perf_counter()
    for text in ("train before ", "patient ", "no run trial ", "select validation ", "scaling ", "train test follow "):
        checks_for((text * 400)[:3000])
    assert time.perf_counter() - started < 1
