# Checks and record formats

A check runs by itself when a project has the files it needs. Tables can be CSV, TSV or a JSON list; the delimiter is
detected. Common column names are recognised (`patient_id` for `group_id`, `actual` for `y_true`), and you can assign
columns by hand. The full list, with empty templates, is on the **Checks** page.

| Check | Needs | Finds |
|---|---|---|
| Groups kept apart | table: `split`, `group_id`, optional `fold` | A patient, customer or other group in both training and held-out data |
| Samples used once | table: `split`, `sample_id`, optional `fold` | A sample on both sides, for example after oversampling too early |
| Training before testing | table: `split`, `timestamp`, optional `fold` | Training data that is not earlier than the data it is tested on |
| Reported metrics | table: `y_true` and `y_pred` or `y_score`; JSON: `reported_metrics` | Metrics that do not follow from the predictions |
| All runs reported | JSON: `registered_runs`, `reported_runs`; or table: `run_id`, `reported` | Runs that were left out, or never registered |
| No answer in the features | table: `target` and features, 20+ rows | A feature that is a copy or recoding of the target |
| Declared settings | JSON: `selection_split`, `preprocessing_fit_scope`, `feature_selection_fit_scope`, `resampling_scope` | Held-out data used to build the model |
| Growth rates | table: `year`, `value`; JSON: `start_year`, `end_year`, `claimed_cagr` | A growth rate that does not follow from the yearly figures |

## What the results mean

| Result | Meaning |
|---|---|
| Contradiction | The records conflict with something that was claimed or reported |
| Needs review | Something a person should judge: a borderline case, or a problem no claim covers |
| Records agree | The check ran and found no conflict. This is not a certificate |
| Could not run | The file is there but cannot be used. The message names the row or field |
| No records | Nothing was imported for this check |

Shared groups, time order and declared settings only count as contradictions when a claim in the project says otherwise,
because not every study promises them. PRISM matches claims to checks by their wording (in English); you can also choose
the checks for a claim yourself, which works for any language.

## How numbers are compared

**Rounding.** A reported value is compared at the precision it was written with, so 0.87 agrees with 0.8676. A last digit
that was cut off instead of rounded is raised for review.

**Percentages.** `87.1`, `"87.1%"` and `0.871` are the same for metrics that cannot exceed 1.

**Averaging.** If the predictions have a `fold` column, the mean over folds is accepted as well as the pooled value. If
they have a `split` column, the held-out rows are used first.

**Several files.** If a project has more than one predictions file, add `"predictions_file": "name.csv"` to the reported
metric (`"values_file"` for growth rates). Without it, any file that matches settles the question, and no match is raised
for review instead of being called a contradiction.

**Metrics.** accuracy, balanced accuracy, F1, precision and recall (binary, macro, weighted), micro-F1, MCC, Cohen's kappa,
ROC AUC, Brier score, MAE, MSE, RMSE, R², MAPE and median absolute error. The test suite compares each with scikit-learn.

**Excluded runs.** List them in `excluded_runs` as `{"id": "...", "reason": "..."}`. Runs with a reason are not counted as
left out.

## Python files

Imported code is read as text and never run. PRISM points at lines worth a second look, such as a scaler fitted before the
split. These notes are questions for the author and do not change the result.
