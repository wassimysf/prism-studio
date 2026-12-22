from __future__ import annotations

import textwrap

import pytest

from prism_studio.audit.code_notes import review
from prism_studio.audit.records import TextFile


def notes(source: str) -> list[tuple[int, str]]:
    return [(n.line, n.check) for n in review(TextFile("m.py", "", ".py", textwrap.dedent(source).strip()))]


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("X = StandardScaler().fit_transform(X)\nscores = cross_val_score(model, X, y)", [(1, "protocol_settings")]),
        ("X = SelectKBest(k=5).fit_transform(X, y)\na, b = train_test_split(X)", [(1, "protocol_settings")]),
        ("X, y = SMOTE().fit_resample(X, y)\na, b = train_test_split(X, y)", [(1, "sample_overlap")]),
        ("patient_id = d['patient_id']\ncv = KFold(5)", [(2, "group_overlap")]),
        ("t = pd.to_datetime(d.t)\na, b = train_test_split(d)", [(2, "time_order")]),
        ("t = pd.to_datetime(d.t)\ncv = KFold(5, shuffle=True)", [(2, "time_order")]),
        ("macro_f1 = accuracy_score(y, p)", [(1, "metric_match")]),
        ("report = {'accuracy': f1_score(y, p)}", [(1, "metric_match")]),
        ("Z = np.column_stack([X, y])", [(1, "target_copy")]),
        (
            "for c in grid:\n    m.fit(X, y)\n    s = accuracy_score(y_test, m.predict(X_test))",
            [(3, "protocol_settings")],
        ),
        ("m.fit(X_test, y_test)", [(1, "protocol_settings")]),
    ],
)
def test_lines_worth_a_look(source: str, expected: list[tuple[int, str]]) -> None:
    assert notes(source) == expected


@pytest.mark.parametrize(
    "source",
    [
        "a, b = train_test_split(X)\na = StandardScaler().fit_transform(a)",
        "scores = cross_val_score(make_pipeline(StandardScaler(), model), X, y)",
        "a, b = train_test_split(X)\na = SMOTE().fit_resample(a)",
        "groups = d['patient_id']\ncv = GroupKFold(5)",
        "t = pd.to_datetime(d.t)\na, b = train_test_split(d, shuffle=False)",
        "t = pd.to_datetime(d.t)\ncv = TimeSeriesSplit(5)",
        "macro_f1 = f1_score(y, p, average='macro')\naccuracy = accuracy_score(y, p)",
        "for c in grid:\n    s = accuracy_score(y_val, m.predict(X_val))",
        "X = np.column_stack([age, dose])",
        "def prepare(X):\n    return scaler.fit_transform(X)\n\ndef run(X):\n    return train_test_split(X)",
    ],
)
def test_sound_code_gets_no_notes(source: str) -> None:
    assert notes(source) == []


@pytest.mark.parametrize("source", ["def broken(:", "print 'python 2'", "x" + "[" * 5000])
def test_code_that_cannot_be_parsed(source: str) -> None:
    (note,) = review(TextFile("m.py", "", ".py", source))
    assert "not valid Python 3" in note.message
