"""What each check concludes, including cases the first version of PRISM got wrong."""

from __future__ import annotations

import random

import pytest

from prism_studio.audit.checks import CHECKS, checks_for
from tests.helpers import audit, check, file, table

GROUPS = "No patient appears in both training and validation folds."
TIME = "Every training period strictly precedes its validation period."
TUNING = "Hyperparameters were tuned on the validation set only."


def status(result: dict, check_id: str) -> str:
    return check(result, check_id)["status"]


def message(result: dict, check_id: str) -> str:
    return check(result, check_id)["findings"][0]["message"]


# --- regressions: each of these gave a wrong or missing answer in version 5 ---------------------


def test_a_leak_at_the_end_of_a_large_file_is_found() -> None:
    rows = [("0", f"train-participant-{i:06d}", "train") for i in range(9000)]
    rows += [("0", f"val-participant-{i:06d}", "validation") for i in range(9000)]
    rows += [("0", "train-participant-000001", "validation")]
    content = table(["fold", "group_id", "split"], rows)
    assert len(content) > 500_000
    result = audit([file("folds.csv", content)], GROUPS)
    assert status(result, "group_overlap") == "contradiction"
    assert check(result, "group_overlap")["findings"][0]["facts"]["shared"] == 1
    assert check(result, "group_overlap")["findings"][0]["facts"]["rows"] == 18_001


def _predictions(seed: int, rate: float, n: int = 997) -> tuple[str, float]:
    rng = random.Random(seed)
    pairs = [(t, t if rng.random() < rate else 1 - t) for t in (rng.randint(0, 1) for _ in range(n))]
    return table(["y_true", "y_pred"], pairs), sum(t == p for t, p in pairs) / n


def test_a_correctly_rounded_metric_is_not_a_contradiction() -> None:
    content, accuracy = _predictions(1, 0.87)
    for digits in (2, 3, 4, 10):
        report = {"reported_metric_name": "accuracy", "reported_metric_value": round(accuracy, digits)}
        assert status(audit([file("p.csv", content), file("r.json", report)]), "metric_match") == "consistent"
    wrong = {"reported_metric_name": "accuracy", "reported_metric_value": round(accuracy + 0.02, 2)}
    assert status(audit([file("p.csv", content), file("r.json", wrong)]), "metric_match") == "contradiction"


def test_an_unrelated_predictions_file_does_not_cause_a_contradiction() -> None:
    first, accuracy = _predictions(1, 0.87)
    second, _ = _predictions(2, 0.5)
    report = {"reported_metrics": {"accuracy": round(accuracy, 3)}}
    files = [file("a.csv", first), file("b.csv", second)]
    assert status(audit([*files, file("r.json", report)]), "metric_match") == "consistent"
    # With no match at all, PRISM asks which file is meant instead of accusing.
    vague = audit([*files, file("r.json", {"reported_metrics": {"accuracy": 0.7}})])
    assert status(vague, "metric_match") == "needs_review"
    assert "predictions_file" in message(vague, "metric_match")
    named = {"reported_metrics": [{"name": "accuracy", "value": 0.7, "predictions_file": "a.csv"}]}
    assert status(audit([*files, file("r.json", named)]), "metric_match") == "contradiction"


def test_times_on_the_same_day_are_compared_by_the_clock() -> None:
    header = ["split", "timestamp"]
    ordered = table(header, [("train", "2026-01-05T08:00:00"), ("validation", "2026-01-05T14:00:00")])
    reverse = table(header, [("train", "2026-01-05T15:00:00"), ("validation", "2026-01-05T14:00:00")])
    assert status(audit([file("t.csv", ordered)], TIME), "time_order") == "consistent"
    assert status(audit([file("t.csv", reverse)], TIME), "time_order") == "contradiction"


def test_labels_written_differently_are_the_same_label() -> None:
    content = table(["y_true", "y_pred"], [("1", "1.0"), ("0", "0.0"), ("1", "1.0")])
    report = {"reported_metric_name": "accuracy", "reported_metric_value": 1.0}
    assert status(audit([file("p.csv", content), file("r.json", report)]), "metric_match") == "consistent"


def test_a_registry_deep_inside_a_long_json_file_is_found() -> None:
    document = {
        "config": {f"parameter_{i}": i for i in range(2000)},
        "study": {"registered_runs": ["a", "b", "c"], "reported_runs": ["a"]},
    }
    result = audit([file("card.json", document)])
    assert status(result, "run_registry") == "contradiction"
    assert check(result, "run_registry")["findings"][0]["examples"] == ["b", "c"]


def test_common_column_names_work_without_renaming() -> None:
    content = table(["CV Fold", "Patient ID", "Partition"], [("0", "a", "Training"), ("0", "a", "Test")])
    result = audit([file("f.csv", content)], GROUPS)
    assert status(result, "group_overlap") == "contradiction"
    assert check(result, "group_overlap")["findings"][0]["facts"]["column"] == "Patient ID"


# --- groups and samples ----------------------------------------------------------------------------


def test_overlap_without_a_claim_is_raised_for_review() -> None:
    content = table(["group_id", "split"], [("a", "train"), ("a", "test"), ("b", "test")])
    assert status(audit([file("s.csv", content)]), "group_overlap") == "needs_review"
    assert audit([file("s.csv", content)])["verdict"] == "needs_review"
    assert audit([file("s.csv", content)], GROUPS)["verdict"] == "contradicted"


def test_the_same_group_may_change_sides_between_folds() -> None:
    rows = [("0", "a", "train"), ("0", "b", "test"), ("1", "a", "test"), ("1", "b", "train")]
    assert status(audit([file("s.csv", table(["fold", "group_id", "split"], rows))], GROUPS), "group_overlap") == (
        "consistent"
    )


def test_groups_spread_over_folds_without_a_split_column() -> None:
    header = ["fold", "patient_id", "y_true", "y_pred"]
    spread = table(header, [("0", "a", 1, 1), ("1", "a", 1, 0), ("1", "b", 0, 0)])
    kept = table(header, [("0", "a", 1, 1), ("0", "a", 1, 0), ("1", "b", 0, 0)])
    assert status(audit([file("p.csv", spread)], GROUPS), "group_overlap") == "needs_review"
    assert status(audit([file("p.csv", kept)], GROUPS), "group_overlap") == "consistent"


def test_an_explicit_column_choice_wins() -> None:
    content = table(["patient_id", "clinic", "split"], [("a", "x", "train"), ("b", "x", "test")])
    assert status(audit([file("s.csv", content)], GROUPS), "group_overlap") == "consistent"
    chosen = file("s.csv", content, {"group_id": "clinic"})
    assert status(audit([chosen], GROUPS), "group_overlap") == "contradiction"


def test_oversampling_before_the_split() -> None:
    content = table(["row_id", "split"], [(1, "train"), (2, "train"), (1, "test"), (3, "test")])
    result = audit([file("s.csv", content)])
    assert status(result, "sample_overlap") == "contradiction"
    assert "1 sample of 3" in message(result, "sample_overlap")


# --- time ------------------------------------------------------------------------------------------


def test_same_date_on_both_sides_needs_a_person() -> None:
    content = table(["split", "date"], [("train", "2026-01-05"), ("test", "2026-01-05"), ("test", "2026-01-06")])
    assert status(audit([file("t.csv", content)], TIME), "time_order") == "needs_review"


@pytest.mark.parametrize(
    ("early", "late"),
    [
        ("2025", "2026"),
        ("2025-12", "2026-01"),
        ("2025/12/31", "2026/01/01"),
        ("1735689600", "1767225600"),
        ("2026-01-01T10:00:00+02:00", "2026-01-01T09:00:00Z"),
    ],
)
def test_date_formats(early: str, late: str) -> None:
    header = ["split", "timestamp"]
    good = table(header, [("train", early), ("test", late)])
    bad = table(header, [("train", late), ("test", early)])
    assert status(audit([file("t.csv", good)], TIME), "time_order") == "consistent"
    assert status(audit([file("t.csv", bad)], TIME), "time_order") == "contradiction"


def test_unreadable_dates_name_the_row() -> None:
    content = table(["split", "date"], [("train", "2026-01-05"), ("test", "last week")])
    result = audit([file("t.csv", content)], TIME)
    assert status(result, "time_order") == "could_not_run"
    assert "Row 2" in message(result, "time_order")
    assert "last week" in message(result, "time_order")


# --- reported numbers --------------------------------------------------------------------------------


def test_a_swapped_metric_is_named() -> None:
    rows = [(0, 0)] * 90 + [(1, 0)] * 7 + [(1, 1)] * 3
    report = {"reported_metrics": {"Macro-F1": 0.93}}
    result = audit([file("p.csv", table(["y_true", "y_pred"], rows)), file("r.json", report)])
    assert status(result, "metric_match") == "contradiction"
    precise = {"reported_metrics": {"Macro-F1": "0.930"}}
    result = audit([file("p.csv", table(["y_true", "y_pred"], rows)), file("r.json", precise)])
    assert check(result, "metric_match")["findings"][0]["facts"]["matches_other_metric"] == "accuracy"


def test_percentages() -> None:
    rows = [(1, 1)] * 87 + [(1, 0)] * 13
    content = file("p.csv", table(["y_true", "y_pred"], rows))
    for value in (87, "87%", "87.0 %", 0.87):
        assert status(audit([content, file("r.json", {"reported_metrics": {"accuracy": value}})]), "metric_match") == (
            "consistent"
        ), value
    assert status(audit([content, file("r.json", {"reported_metrics": {"accuracy": 91}})]), "metric_match") == (
        "contradiction"
    )


def test_a_mean_over_folds_is_an_accepted_way_to_report() -> None:
    rows = [(0, 1, 1)] * 9 + [(0, 1, 0)] + [(1, 1, 1)] * 1 + [(1, 1, 0)] * 1
    content = file("p.csv", table(["fold", "y_true", "y_pred"], rows))
    result = audit([content, file("r.json", {"reported_metrics": {"accuracy": 0.700}})])
    assert status(result, "metric_match") == "consistent"
    assert "mean over folds" in message(result, "metric_match")


def test_held_out_rows_are_used_when_there_is_a_split() -> None:
    rows = [("train", 1, 1)] * 10 + [("test", 1, 1)] * 5 + [("test", 1, 0)] * 5
    content = file("p.csv", table(["split", "y_true", "y_pred"], rows))
    assert status(audit([content, file("r.json", {"reported_metrics": {"accuracy": 0.5}})]), "metric_match") == (
        "consistent"
    )


def test_a_cut_off_digit_is_not_called_a_contradiction() -> None:
    rows = [(1, 1)] * 2 + [(1, 0)]
    content = file("p.csv", table(["y_true", "y_pred"], rows))
    assert status(audit([content, file("r.json", {"reported_metrics": {"accuracy": 0.666}})]), "metric_match") == (
        "needs_review"
    )


def test_probabilities_and_regression() -> None:
    scores = table(["y_true", "y_score"], [(0, 0.1), (0, 0.4), (1, 0.35), (1, 0.8)])
    assert status(
        audit([file("p.csv", scores), file("r.json", {"reported_metrics": {"AUC": 0.75}})]), "metric_match"
    ) == ("consistent")
    numbers = table(["actual", "forecast"], [(10, 12), (20, 17), (30, 31)])
    good, bad = {"reported_metrics": {"MAE": 2.0}}, {"reported_metrics": {"MAE": 1.2}}
    assert status(audit([file("p.csv", numbers), file("r.json", good)]), "metric_match") == "consistent"
    assert status(audit([file("p.csv", numbers), file("r.json", bad)]), "metric_match") == "contradiction"


def test_problems_with_a_report_are_stated() -> None:
    content = file("p.csv", table(["y_true", "y_pred"], [(1, 1), (0, 1)]))
    cases = {
        "not a metric": {"reported_metrics": {"vibes": 0.9}},
        "no numeric value": {"reported_metrics": {"accuracy": "high"}},
        "is not in this project": {
            "reported_metric_name": "accuracy", "reported_metric_value": 0.5, "predictions_file": "gone.csv",
        },
    }  # fmt: skip
    for expected, report in cases.items():
        result = audit([content, file("r.json", report)])
        assert status(result, "metric_match") == "could_not_run"
        assert expected in message(result, "metric_match")
    alone = audit([file("r.json", {"reported_metrics": {"accuracy": 0.9}})])
    assert status(alone, "metric_match") == "not_applicable"
    assert "y_true and y_pred" in message(alone, "metric_match")


def test_growth_rate() -> None:
    years = file("y.csv", table(["year", "revenue"], [(2023, 125), (2024, 139), (2025, 153), (2026, 173)]))

    def claim(value: object) -> str:
        report = {"start_year": 2023, "end_year": 2026, "claimed_cagr": value}
        return status(audit([years, file("g.json", report)]), "growth_rate")

    assert claim(0.114) == claim(0.11) == claim("11.4%") == claim(11.4) == "consistent"
    assert claim(0.29) == claim("29%") == "contradiction"
    gap = {"start_year": 2020, "end_year": 2026, "claimed_cagr": 0.1}
    result = audit([years, file("g.json", gap)])
    assert status(result, "growth_rate") == "could_not_run"
    assert "2020" in message(result, "growth_rate")


# --- registry, target, settings ----------------------------------------------------------------------


def test_registry_with_stated_exclusions() -> None:
    base = {"registered_runs": ["a", "b", "c"], "reported_runs": ["a", "b"]}
    assert status(audit([file("r.json", base)]), "run_registry") == "contradiction"
    explained = {**base, "excluded_runs": [{"id": "c", "reason": "Sensor failure"}]}
    assert status(audit([file("r.json", explained)]), "run_registry") == "consistent"
    unexplained = {**base, "excluded_runs": [{"id": "c", "reason": ""}]}
    assert status(audit([file("r.json", unexplained)]), "run_registry") == "contradiction"
    extra = {"registered_runs": [{"id": "a"}], "reported_runs": [{"run_id": "a"}, {"run_id": "z"}]}
    result = audit([file("r.json", extra)])
    assert "never registered" in message(result, "run_registry")


def test_registry_as_a_table() -> None:
    good = table(["run_id", "reported"], [("a", "yes"), ("b", "Yes")])
    bad = table(["run_id", "reported"], [("a", "yes"), ("b", "no")])
    assert status(audit([file("r.csv", good)]), "run_registry") == "consistent"
    assert status(audit([file("r.csv", bad)]), "run_registry") == "contradiction"


def test_target_copies() -> None:
    rng = random.Random(3)
    y = [rng.randint(0, 1) for _ in range(60)]
    honest = [rng.gauss(v, 1.5) for v in y]
    noise = [rng.gauss(0, 1) for _ in y]
    clean = table(["target", "age", "dose"], zip(y, honest, noise, strict=True))
    copy = table(["target", "age", "status"], zip(y, honest, ["dead" if v else "alive" for v in y], strict=True))
    near = table(["target", "a", "b"], [(v, v * 2 + rng.gauss(0, 0.02), n) for v, n in zip(honest, noise, strict=True)])
    assert status(audit([file("f.csv", clean)]), "target_copy") == "consistent"
    assert status(audit([file("f.csv", copy)]), "target_copy") == "contradiction"
    assert status(audit([file("f.csv", near)]), "target_copy") == "needs_review"


def test_declared_settings() -> None:
    bad = {"selection_split": "test", "preprocessing_fit_scope": "entire_dataset"}
    good = {"selection_split": "validation", "preprocessing_fit_scope": "within_cv_fold"}
    assert status(audit([file("p.json", bad)], TUNING), "protocol_settings") == "contradiction"
    assert status(audit([file("p.json", bad)]), "protocol_settings") == "needs_review"
    assert status(audit([file("p.json", good)], TUNING), "protocol_settings") == "consistent"
    assert status(audit([file("p.json", {"selection_split": "Tuesday"})], TUNING), "protocol_settings") == (
        "needs_review"
    )


# --- files with problems -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        ("group_id,split\na,train\nb\n", "Line 3 has 1 values"),
        ("group_id,split\na,train\n,test\n", "Row 2 has no value"),
        ("group_id,split\na,train\nb,maybe\n", "“maybe”"),
        ("group_id,split\n", "no rows"),
        ("group_id,split\na,train\n", "both training and held-out"),
    ],
)
def test_a_broken_table_is_reported_not_ignored(content: str, expected: str) -> None:
    result = audit([file("s.csv", content)], GROUPS)
    assert status(result, "group_overlap") == "could_not_run"
    assert expected in message(result, "group_overlap")
    assert result["verdict"] == "insufficient_evidence"
    assert "could not be checked" in result["headline"]


def test_one_broken_file_does_not_hide_the_others() -> None:
    good = table(["group_id", "split"], [("a", "train"), ("a", "test")])
    result = audit([file("broken.csv", "group_id,split\na\n"), file("good.csv", good)], GROUPS)
    assert status(result, "group_overlap") == "contradiction"
    assert {f["status"] for f in check(result, "group_overlap")["findings"]} == {"contradiction", "could_not_run"}


def test_row_limit_is_an_error_not_a_silent_cut() -> None:
    content = table(["group_id", "split"], [(i, "train") for i in range(20)])
    result = audit([file("s.csv", content)], GROUPS, max_rows=10)
    assert "more than 10 rows" in message(result, "group_overlap")


@pytest.mark.parametrize("delimiter", [";", "\t", "|"])
def test_other_delimiters(delimiter: str) -> None:
    content = table(["group_id", "split"], [("a", "train"), ("a", "test")], delimiter)
    assert status(audit([file("s.csv", content)], GROUPS), "group_overlap") == "contradiction"


def test_json_records_are_a_table() -> None:
    records = [{"group_id": "a", "split": "train"}, {"group_id": "a", "split": "test"}]
    assert status(audit([file("s.json", records)], GROUPS), "group_overlap") == "contradiction"


# --- claims ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("statement", "expected"),
    [
        (GROUPS, "group_overlap"),
        ("We used group-aware five-fold cross-validation.", "group_overlap"),
        ("Each participant remains entirely in one partition.", "group_overlap"),
        (TIME, "time_order"),
        ("All models were validated chronologically.", "time_order"),
        ("Oversampling was applied after the split.", "sample_overlap"),
        ("No sample appears in both training and test data within a fold.", "sample_overlap"),
        ("The model reached a macro-F1 of 0.81.", "metric_match"),
        ("All twelve registered experiments are reported.", "run_registry"),
        ("Features exclude the target label.", "target_copy"),
        (TUNING, "protocol_settings"),
        ("Scaling parameters were learned within each training fold.", "protocol_settings"),
        ("Revenue grew at a CAGR of 11.4%.", "growth_rate"),
    ],
)
def test_claims_find_their_check(statement: str, expected: str) -> None:
    assert expected in checks_for(statement)


@pytest.mark.parametrize(
    "statement",
    ["The clinic opened in 1998.", "Funding was provided by the ministry.", "We thank the reviewers for their time."],
)
def test_ordinary_sentences_match_nothing(statement: str) -> None:
    assert checks_for(statement) == []


def test_claim_outcomes() -> None:
    content = table(["group_id", "split"], [("a", "train"), ("a", "test")])
    result = audit([file("s.csv", content)], GROUPS, "Accuracy was 0.9.", "The clinic opened in 1998.")
    assert [c["outcome"] for c in result["claims"]] == ["contradicted", "untested", "no_check"]
    assert "y_true and y_pred" in result["claims"][1]["note"]


def test_every_check_documents_itself() -> None:
    for item in CHECKS:
        assert item.question.endswith("?")
        assert item.records
        assert item.remedy
        assert item.templates
