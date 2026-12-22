"""Every metric must agree with scikit-learn, the reference implementation."""

from __future__ import annotations

import random

import pytest
from sklearn import metrics as sk

from prism_studio.audit import metrics

LABEL_REFERENCE = {
    "accuracy": sk.accuracy_score,
    "balanced_accuracy": sk.balanced_accuracy_score,
    "macro_f1": lambda t, p: sk.f1_score(t, p, average="macro", zero_division=0),
    "macro_precision": lambda t, p: sk.precision_score(t, p, average="macro", zero_division=0),
    "macro_recall": lambda t, p: sk.recall_score(t, p, average="macro", zero_division=0),
    "weighted_f1": lambda t, p: sk.f1_score(t, p, average="weighted", zero_division=0),
    "weighted_precision": lambda t, p: sk.precision_score(t, p, average="weighted", zero_division=0),
    "weighted_recall": lambda t, p: sk.recall_score(t, p, average="weighted", zero_division=0),
    "micro_f1": lambda t, p: sk.f1_score(t, p, average="micro"),
    "f1": lambda t, p: sk.f1_score(t, p, pos_label="1.0", zero_division=0),
    "precision": lambda t, p: sk.precision_score(t, p, pos_label="1.0", zero_division=0),
    "recall": lambda t, p: sk.recall_score(t, p, pos_label="1.0", zero_division=0),
    "mcc": sk.matthews_corrcoef,
    "cohen_kappa": sk.cohen_kappa_score,
}
NUMBER_REFERENCE = {
    "mae": sk.mean_absolute_error,
    "mse": sk.mean_squared_error,
    "rmse": sk.root_mean_squared_error,
    "r2": sk.r2_score,
    "mape": sk.mean_absolute_percentage_error,
    "median_ae": sk.median_absolute_error,
}
BINARY = {"f1", "precision", "recall"}


def test_every_metric_has_a_reference() -> None:
    assert set(LABEL_REFERENCE) == set(metrics.LABEL_METRICS)
    assert set(NUMBER_REFERENCE) == set(metrics.NUMBER_METRICS)
    assert set(metrics.SCORE_METRICS) == {"roc_auc", "brier"}


@pytest.mark.parametrize("name", sorted(LABEL_REFERENCE))
@pytest.mark.parametrize("seed", range(12))
def test_label_metrics(name: str, seed: int) -> None:
    rng = random.Random(seed)
    classes = ["0.0", "1.0"] if name in BINARY or seed % 3 == 0 else ["a", "b", "c", "d"][: 2 + seed % 3]
    weights = [rng.random() + 0.05 for _ in classes]
    true = rng.choices(classes, weights, k=60 + seed * 17)
    pred = [t if rng.random() < 0.6 else rng.choice(classes) for t in true]
    if name in BINARY:
        true[0], pred[0] = "1.0", "1.0"
    assert metrics.LABEL_METRICS[name](true, pred) == pytest.approx(LABEL_REFERENCE[name](true, pred), abs=1e-12)


def test_a_class_that_is_never_predicted_still_counts() -> None:
    true, pred = ["a", "a", "b", "c"], ["a", "a", "a", "d"]
    for name in ("macro_f1", "macro_precision", "macro_recall", "weighted_f1", "mcc"):
        assert metrics.LABEL_METRICS[name](true, pred) == pytest.approx(LABEL_REFERENCE[name](true, pred))


@pytest.mark.parametrize("name", sorted(NUMBER_REFERENCE))
@pytest.mark.parametrize("seed", range(8))
def test_number_metrics(name: str, seed: int) -> None:
    rng = random.Random(seed)
    true = [rng.gauss(50, 12) for _ in range(40 + seed)]
    pred = [t + rng.gauss(0, 5) for t in true]
    assert metrics.NUMBER_METRICS[name](true, pred) == pytest.approx(NUMBER_REFERENCE[name](true, pred), rel=1e-10)


@pytest.mark.parametrize("seed", range(8))
def test_score_metrics_including_ties(seed: int) -> None:
    rng = random.Random(seed)
    true = [rng.choice(["0.0", "1.0"]) for _ in range(120)] + ["0.0", "1.0"]
    score = [round(min(1, max(0, rng.gauss(0.6 if t == "1.0" else 0.4, 0.25))), 1) for t in true]
    truth = [int(t == "1.0") for t in true]
    assert metrics.roc_auc(true, score) == pytest.approx(sk.roc_auc_score(truth, score))
    assert metrics.brier(true, score) == pytest.approx(sk.brier_score_loss(truth, score))


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Macro-F1", "macro_f1"), ("f1_macro", "macro_f1"), ("ROC AUC", "roc_auc"), ("R²", "r2"), ("RMSE", "rmse"),
        ("Mean Absolute Error", "mae"), ("Cohen's kappa", "cohen_kappa"), ("vibes", None), ("Accuracy", "accuracy"),
    ],
)  # fmt: skip
def test_metric_names(raw: str, expected: str | None) -> None:
    assert metrics.metric_name(raw) == expected


def test_undefined_metrics_say_why() -> None:
    with pytest.raises(ValueError, match="same"):
        metrics.r2([1.0, 1.0], [1.0, 2.0])
    with pytest.raises(ValueError, match="zero"):
        metrics.mape([0.0, 1.0], [1.0, 1.0])
    with pytest.raises(ValueError, match="two classes"):
        metrics.LABEL_METRICS["f1"](["a", "b", "c"], ["a", "b", "c"])
    with pytest.raises(ValueError, match="two classes"):
        metrics.roc_auc(["0.0", "0.0"], [0.1, 0.2])
