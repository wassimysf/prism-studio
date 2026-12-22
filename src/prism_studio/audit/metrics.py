"""Evaluation metrics in plain Python. The test suite compares each one with scikit-learn."""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Callable
from itertools import groupby

Labels = list[str]
Numbers = list[float]


def _per_class(true: Labels, pred: Labels) -> list[tuple[int, int, int]]:
    """(true positives, predicted count, actual count) for each class."""
    hits = Counter(t for t, p in zip(true, pred, strict=True) if t == p)
    predicted, actual = Counter(pred), Counter(true)
    return [(hits[c], predicted[c], actual[c]) for c in sorted(set(actual) | set(predicted))]


def _ratio(part: float, whole: float) -> float:
    return part / whole if whole else 0.0


def accuracy(true: Labels, pred: Labels) -> float:
    return sum(t == p for t, p in zip(true, pred, strict=True)) / len(true)


def _averaged(measure: Callable[[int, int, int], float], average: str) -> Callable[[Labels, Labels], float]:
    def compute(true: Labels, pred: Labels) -> float:
        classes = _per_class(true, pred)
        if average == "weighted":
            return sum(measure(*c) * c[2] for c in classes) / len(true)
        return sum(measure(*c) for c in classes) / len(classes)

    return compute


def _precision(hit: int, predicted: int, _actual: int) -> float:
    return _ratio(hit, predicted)


def _recall(hit: int, _predicted: int, actual: int) -> float:
    return _ratio(hit, actual)


def _f1(hit: int, predicted: int, actual: int) -> float:
    return _ratio(2 * hit, predicted + actual)


POSITIVE_LABELS = ("1.0", "true", "yes", "positive", "pos", "t", "y")


def _binary(measure: Callable[[int, int, int], float]) -> Callable[[Labels, Labels], float]:
    def compute(true: Labels, pred: Labels) -> float:
        names = set(true) | set(pred)
        positive = next((p for p in POSITIVE_LABELS if p in names), None)
        if len(names) > 2 or positive is None:
            raise ValueError("This metric needs two classes, with the positive one written as 1, true or yes.")
        hits = sum(t == p == positive for t, p in zip(true, pred, strict=True))
        return measure(hits, pred.count(positive), true.count(positive))

    return compute


def balanced_accuracy(true: Labels, pred: Labels) -> float:
    recalls = [_ratio(hit, actual) for hit, _, actual in _per_class(true, pred) if actual]
    return sum(recalls) / len(recalls)


def matthews(true: Labels, pred: Labels) -> float:
    classes, n = _per_class(true, pred), len(true)
    correct = sum(hit for hit, _, _ in classes)
    covariance = correct * n - sum(p * a for _, p, a in classes)
    spread = (n * n - sum(p * p for _, p, _ in classes)) * (n * n - sum(a * a for _, _, a in classes))
    return covariance / math.sqrt(spread) if spread else 0.0


def cohen_kappa(true: Labels, pred: Labels) -> float:
    n = len(true)
    expected = sum(p * a for _, p, a in _per_class(true, pred)) / (n * n)
    return (accuracy(true, pred) - expected) / (1 - expected) if expected != 1 else float("nan")


def mae(true: Numbers, pred: Numbers) -> float:
    return math.fsum(abs(t - p) for t, p in zip(true, pred, strict=True)) / len(true)


def mse(true: Numbers, pred: Numbers) -> float:
    return math.fsum((t - p) ** 2 for t, p in zip(true, pred, strict=True)) / len(true)


def rmse(true: Numbers, pred: Numbers) -> float:
    return math.sqrt(mse(true, pred))


def r2(true: Numbers, pred: Numbers) -> float:
    mean = math.fsum(true) / len(true)
    spread = math.fsum((t - mean) ** 2 for t in true)
    if not spread:
        raise ValueError("R² is undefined because every actual value is the same.")
    return 1 - mse(true, pred) * len(true) / spread


def mape(true: Numbers, pred: Numbers) -> float:
    if any(t == 0 for t in true):
        raise ValueError("MAPE is undefined because some actual values are zero.")
    return math.fsum(abs((t - p) / t) for t, p in zip(true, pred, strict=True)) / len(true)


def median_absolute_error(true: Numbers, pred: Numbers) -> float:
    errors = sorted(abs(t - p) for t, p in zip(true, pred, strict=True))
    middle = len(errors) // 2
    return errors[middle] if len(errors) % 2 else (errors[middle - 1] + errors[middle]) / 2


def _binary_truth(true: Labels) -> list[bool]:
    names = set(true)
    positive = next((p for p in POSITIVE_LABELS if p in names), None)
    if len(names) != 2 or positive is None:
        raise ValueError("This metric needs exactly two classes, with the positive one written as 1, true or yes.")
    return [t == positive for t in true]


def roc_auc(true: Labels, score: Numbers) -> float:
    truth = _binary_truth(true)
    ranked = sorted(zip(score, truth, strict=True))
    rank_sum, seen = 0.0, 0
    for _, tied in groupby(ranked, key=lambda pair: pair[0]):
        members = [positive for _, positive in tied]
        rank_sum += sum(members) * (seen + (len(members) + 1) / 2)
        seen += len(members)
    positives = sum(truth)
    return (rank_sum - positives * (positives + 1) / 2) / (positives * (len(truth) - positives))


def brier(true: Labels, score: Numbers) -> float:
    return math.fsum((s - t) ** 2 for t, s in zip(_binary_truth(true), score, strict=True)) / len(true)


LABEL_METRICS: dict[str, Callable[[Labels, Labels], float]] = {
    "accuracy": accuracy,
    "balanced_accuracy": balanced_accuracy,
    "macro_f1": _averaged(_f1, "macro"),
    "macro_precision": _averaged(_precision, "macro"),
    "macro_recall": _averaged(_recall, "macro"),
    "weighted_f1": _averaged(_f1, "weighted"),
    "weighted_precision": _averaged(_precision, "weighted"),
    "weighted_recall": _averaged(_recall, "weighted"),
    "micro_f1": accuracy,  # identical for single-label classification
    "f1": _binary(_f1),
    "precision": _binary(_precision),
    "recall": _binary(_recall),
    "mcc": matthews,
    "cohen_kappa": cohen_kappa,
}
NUMBER_METRICS: dict[str, Callable[[Numbers, Numbers], float]] = {
    "mae": mae,
    "mse": mse,
    "rmse": rmse,
    "r2": r2,
    "mape": mape,
    "median_ae": median_absolute_error,
}
SCORE_METRICS: dict[str, Callable[[Labels, Numbers], float]] = {"roc_auc": roc_auc, "brier": brier}

# Metrics whose value lies between 0 and 1, so 87.1 can only mean 87.1 %.
FRACTIONS = set(LABEL_METRICS) | {"roc_auc", "mape", "r2"}

_SYNONYMS = {
    "acc": "accuracy", "f1_macro": "macro_f1", "macro_averaged_f1": "macro_f1", "f1_score_macro": "macro_f1",
    "macro_f1_score": "macro_f1", "f1_weighted": "weighted_f1", "f1_micro": "micro_f1",
    "precision_macro": "macro_precision", "recall_macro": "macro_recall", "precision_weighted": "weighted_precision",
    "recall_weighted": "weighted_recall", "f1_score": "f1", "sensitivity": "recall",
    "matthews_corrcoef": "mcc", "matthews_correlation": "mcc", "kappa": "cohen_kappa",
    "cohens_kappa": "cohen_kappa", "cohen_s_kappa": "cohen_kappa",
    "mean_absolute_error": "mae", "mean_squared_error": "mse",
    "root_mean_squared_error": "rmse", "r_squared": "r2", "r2_score": "r2",
    "mean_absolute_percentage_error": "mape", "median_absolute_error": "median_ae", "auc": "roc_auc",
    "auroc": "roc_auc", "roc_auc_score": "roc_auc", "brier_score": "brier", "balanced_acc": "balanced_accuracy",
}  # fmt: skip


_LABELS = {
    "macro_f1": "macro-F1", "weighted_f1": "weighted F1", "micro_f1": "micro-F1", "f1": "F1",
    "macro_precision": "macro-precision", "macro_recall": "macro-recall", "mcc": "MCC", "cohen_kappa": "Cohen's kappa",
    "mae": "MAE", "mse": "MSE", "rmse": "RMSE", "r2": "R²", "mape": "MAPE", "roc_auc": "ROC AUC",
    "brier": "Brier score",
    "median_ae": "median absolute error",
}  # fmt: skip


def metric_label(name: str) -> str:
    return _LABELS.get(name, name.replace("_", " "))


def metric_name(raw: str) -> str | None:
    name = re.sub(r"[^a-z0-9]+", "_", raw.replace("²", "2").lower()).strip("_")
    name = _SYNONYMS.get(name, name)
    return name if name in LABEL_METRICS or name in NUMBER_METRICS or name in SCORE_METRICS else None
