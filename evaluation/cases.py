"""Generate audit cases with a known answer."""

from __future__ import annotations

import random
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sklearn import metrics as sk

from prism_studio.audit.engine import FileInput
from tests.helpers import file, table


@dataclass(frozen=True)
class Case:
    check: str
    variant: str
    faulty: bool
    files: list[FileInput]
    claim: str
    seed: int
    plain: bool  # canonical column names and comma-separated


GROUPS = "No patient appears in both training and validation folds."
TIME = "Every training period strictly precedes its validation period."
SAMPLES = "No sample appears in both training and test data."
METRIC = "The reported metrics are computed from the test predictions."
RUNS = "All registered runs are reported."
GROWTH = "Revenue grew at the stated compound annual growth rate."
TARGET = "The features exclude the target label."
TUNING = "Hyperparameters were tuned on the validation set only."

NAMES = {
    "group_id": ["group_id", "patient_id", "Participant ID", "customer_id"],
    "split": ["split", "partition", "Subset", "role"],
    "fold": ["fold", "cv_fold", "Fold ID", "fold"],
    "sample_id": ["sample_id", "row_id", "Record ID", "sample_id"],
    "timestamp": ["timestamp", "date", "Event Time", "ds"],
    "y_true": ["y_true", "actual", "Ground Truth", "label"],
    "y_pred": ["y_pred", "predicted", "Prediction", "yhat"],
}
TRAIN, TEST = ["train", "Training", "train", "TRAIN"], ["validation", "test", "Held-out", "val"]
DELIMITERS = [",", ";", "\t", ","]


def _style(seed: int) -> tuple[Callable[[str], str], str, str, str, bool]:
    k = seed % 4
    return (lambda name: NAMES[name][k]), TRAIN[k], TEST[k], DELIMITERS[k], k == 0


def groups(seed: int) -> Iterator[Case]:
    rng = random.Random(seed)
    name, train, test, delimiter, plain = _style(seed)
    folds, people = rng.choice([1, 3, 5]), rng.randint(20, 400)
    home = {f"p{i:05d}": rng.randrange(max(folds, 2)) for i in range(people)}
    for spare, person in enumerate(list(home)[:2]):  # make sure two folds exist
        home[person] = spare
    header = [name("fold"), name("group_id"), name("split")]

    def rows(leaks: int) -> list[tuple[Any, ...]]:
        out: list[tuple[Any, ...]] = []
        for fold in range(folds):
            for person, own in home.items():
                out += [(fold, person, test if own == fold else train)] * rng.randint(1, 4)
        inside = [r for r in out if r[2] == train]
        for fold, person, _ in rng.sample(inside, min(leaks, len(inside))):
            out.insert(rng.randrange(len(out)), (fold, person, test))
        return out

    for faulty, variant in ((False, "sound"), (True, "one shared group"), (True, "many shared groups")):
        count = 0 if not faulty else 1 if "one" in variant else 25
        yield Case(
            "group_overlap",
            variant,
            faulty,
            [file("folds.csv", table(header, rows(count), delimiter))],
            GROUPS,
            seed,
            plain,
        )


def large_groups(seed: int) -> Iterator[Case]:
    rows = [(0, f"training-participant-{i:06d}", "train") for i in range(12_000)]
    rows += [(0, f"validation-participant-{i:06d}", "validation") for i in range(4_000)]
    header = ["fold", "group_id", "split"]
    yield Case("group_overlap", "sound, 600 KB", False, [file("folds.csv", table(header, rows))], GROUPS, seed, True)
    leak = [*rows, (0, f"training-participant-{seed:06d}", "validation")]
    yield Case(
        "group_overlap",
        "leak in the last row, 600 KB",
        True,
        [file("folds.csv", table(header, leak))],
        GROUPS,
        seed,
        True,
    )


def samples(seed: int) -> Iterator[Case]:
    rng = random.Random(seed)
    name, train, test, delimiter, plain = _style(seed)
    ids = [f"r{i}" for i in range(rng.randint(30, 500))]
    held = set(rng.sample(ids, len(ids) // 4))
    clean = [(i, test if i in held else train) for i in ids]
    oversampled = [(i, train) for i in ids if i not in held] + [(i, train) for i in ids if i not in held][
        : len(ids) // 5
    ]
    header = [name("sample_id"), name("split")]
    for faulty, variant, rows in (
        (False, "sound", clean),
        (False, "near miss: oversampled training data only", oversampled + [(i, test) for i in held]),
        (True, "oversampled before the split", [*clean, *[(i, train) for i in list(held)[:3]]]),
    ):
        yield Case(
            "sample_overlap", variant, faulty, [file("s.csv", table(header, rows, delimiter))], SAMPLES, seed, plain
        )


def times(seed: int) -> Iterator[Case]:
    rng = random.Random(seed)
    name, train, test, delimiter, plain = _style(seed)
    folds = rng.randint(1, 4)
    start = datetime(2024, 1, 1, tzinfo=UTC)
    daily = seed % 2 == 0
    step = timedelta(days=1) if daily else timedelta(hours=1)
    header = [name("fold"), name("split"), name("timestamp")]

    def shown(moment: datetime) -> str:
        return moment.date().isoformat() if daily else moment.isoformat()

    def rows(late: int, gap: timedelta = timedelta()) -> list[tuple[Any, ...]]:
        out: list[tuple[Any, ...]] = []
        for fold in range(folds):
            size = 60 + 20 * fold
            out += [(fold, train, shown(start + step * i)) for i in range(size)]
            out += [(fold, test, shown(start + step * (size + i) + gap)) for i in range(20)]
        out += [(folds - 1, train, shown(start + step * (60 + 20 * (folds - 1) + 5 + i))) for i in range(late)]
        rng.shuffle(out)
        return out

    yield Case("time_order", "sound", False, [file("w.csv", table(header, rows(0), delimiter))], TIME, seed, plain)
    yield Case(
        "time_order",
        "later rows in training",
        True,
        [file("w.csv", table(header, rows(3), delimiter))],
        TIME,
        seed,
        plain,
    )
    noon = datetime(2026, 3, 1, 12, tzinfo=UTC)
    same_day = [(train, (noon - timedelta(minutes=m)).isoformat()) for m in range(1, 200)]
    same_day += [(test, (noon + timedelta(minutes=m)).isoformat()) for m in range(0, 100)]
    content = table([name("split"), name("timestamp")], same_day, delimiter)
    yield Case("time_order", "near miss: in order within one day", False, [file("w.csv", content)], TIME, seed, False)


def reported(seed: int) -> Iterator[Case]:
    rng = random.Random(seed)
    name, _, _, delimiter, plain = _style(seed)
    kind = ["accuracy", "macro_f1", "mae", "rmse"][seed // 4 % 4]
    n = rng.randint(200, 900)
    if kind in {"mae", "rmse"}:
        true: list[Any] = [round(rng.uniform(10, 90), 3) for _ in range(n)]
        pred: list[Any] = [round(t + rng.gauss(0, 6), 3) for t in true]
        measure = sk.mean_absolute_error if kind == "mae" else sk.root_mean_squared_error
        value = float(measure(true, pred))
        wrong = value * 0.8
    else:
        true = [int(rng.random() < 0.2) for _ in range(n)]
        pred = [t if rng.random() < 0.88 else 1 - t for t in true]
        accuracy, f1 = sk.accuracy_score(true, pred), sk.f1_score(true, pred, average="macro")
        value, wrong = (accuracy, f1) if kind == "accuracy" else (f1, accuracy)
    header = [name("y_true"), name("y_pred")]
    predictions = file("predictions.csv", table(header, zip(true, pred, strict=True), delimiter))

    def case(variant: str, faulty: bool, number: Any, *extra: FileInput) -> Case:
        report = file("report.json", {"reported_metric_name": kind, "reported_metric_value": number})
        return Case("metric_match", variant, faulty, [predictions, *extra, report], METRIC, seed, plain)

    yield case("sound, full precision", False, value)
    yield case("near miss: rounded to 2 decimals", False, round(value, 2))
    yield case("near miss: rounded to 3 decimals", False, round(value, 3))
    yield case("wrong metric or value", True, round(wrong, 4))
    other = table(header, [(t, rng.choice(pred)) for t in true], delimiter)
    yield case("near miss: a second model's predictions", False, round(value, 4), file("baseline.csv", other))
    if kind in {"accuracy", "macro_f1"}:
        as_float = file(
            "predictions.csv", table(header, [(t, float(p)) for t, p in zip(true, pred, strict=True)], delimiter)
        )
        report = file("report.json", {"reported_metric_name": kind, "reported_metric_value": round(value, 6)})
        yield Case("metric_match", "near miss: 1 written as 1.0", False, [as_float, report], METRIC, seed, plain)


def registries(seed: int) -> Iterator[Case]:
    rng = random.Random(seed)
    runs = [f"run-{i:03d}" for i in range(rng.randint(5, 80))]
    shuffled = rng.sample(runs, len(runs))
    padding = {"settings": {f"option_{i}": i for i in range(400)}} if seed % 2 else {}

    def case(variant: str, faulty: bool, listed: list[str], **more: Any) -> Case:
        content = {**padding, "registered_runs": runs, "reported_runs": listed, **more}
        return Case("run_registry", variant, faulty, [file("runs.json", content)], RUNS, seed, True)

    yield case("sound, other order", False, shuffled)
    yield case("one run left out", True, shuffled[1:])
    yield case("a run nobody registered", True, [*shuffled, "run-extra"])


def growth(seed: int) -> Iterator[Case]:
    rng = random.Random(seed)
    first, years = rng.randint(2010, 2020), rng.randint(2, 6)
    values = [rng.uniform(1e6, 1e8)]
    for _ in range(years):
        values.append(values[-1] * rng.uniform(1.02, 1.3))
    rate = (values[-1] / values[0]) ** (1 / years) - 1
    series = file("y.csv", table(["year", "revenue"], [(first + i, round(v, 2)) for i, v in enumerate(values)]))
    simple = (values[-1] / values[0] - 1) / years  # the common mistake: total growth divided by years
    for faulty, variant, claimed in (
        (False, "sound", round(rate, 6)),
        (False, "near miss: rounded to 2 decimals", round(rate, 2)),
        (True, "average instead of compound", round(max(simple, rate + 0.004), 4)),
    ):
        report = file("g.json", {"start_year": first, "end_year": first + years, "claimed_cagr": claimed})
        yield Case("growth_rate", variant, faulty, [series, report], GROWTH, seed, True)


def targets(seed: int) -> Iterator[Case]:
    rng = random.Random(seed)
    y = [rng.randint(0, 1) for _ in range(rng.randint(60, 300))]
    informative = [rng.gauss(2 * v, 0.8) for v in y]
    noise = [rng.gauss(0, 1) for _ in y]
    recoded = ["yes" if v else "no" for v in y]
    slipped = [*recoded[:-1], "no" if y[-1] else "yes"]  # one row differs, so it is not a copy
    for faulty, variant, extra in (
        (False, "sound", noise),
        (True, "the target under another name", recoded),
        (False, "near miss: all but one row agree", slipped),
    ):
        content = table(["target", "age", "extra"], zip(y, informative, extra, strict=True))
        yield Case("target_copy", variant, faulty, [file("f.csv", content)], TARGET, seed, True)


def settings(seed: int) -> Iterator[Case]:
    good = {
        "selection_split": ["validation", "inner_cv", "Cross-Validation"][seed % 3],
        "preprocessing_fit_scope": "train",
    }
    bad = {**good, "selection_split": ["test", "holdout", "Test set"][seed % 3]}
    whole = {**good, "preprocessing_fit_scope": ["entire_dataset", "all data", "full"][seed % 3]}
    yield Case("protocol_settings", "sound", False, [file("p.json", good)], TUNING, seed, True)
    yield Case("protocol_settings", "tuned on the test set", True, [file("p.json", bad)], TUNING, seed, True)
    yield Case("protocol_settings", "fitted on everything", True, [file("p.json", whole)], TUNING, seed, True)


def every_case(seeds: int) -> Iterator[Case]:
    for seed in range(seeds):
        for build in (groups, samples, times, reported, registries, growth, targets, settings):
            yield from build(seed)
    for seed in range(4):
        yield from large_groups(seed)
