# Architecture

```
browser / scripts ──► api ──► database (SQLite or PostgreSQL)
                       │            ▲
                       │            │ queue, files, results
                       │         audit worker ──► checks (on this server)
                       │            │
                       └────────────┴──► outbound client ──► model APIs, data APIs
```

| Package | Responsibility |
|---|---|
| `core` | Settings, errors, logs, metrics |
| `db` | Tables, migrations, sessions |
| `security` | Accounts, sessions, tokens, password hashing, credential encryption |
| `net` | The one outbound HTTP client, and `{{placeholder}}` templates |
| `providers` | One adapter per model API format, and the client that validates answers |
| `sources` | Reading and paging through data APIs |
| `audit` | Reading records, the checks, code notes, the engine, the worker |
| `reports` | PDF reports |
| `api` | Routes, access control, security headers |
| `web` | The interface: plain JavaScript modules, no build step |

## Decisions

**Checks decide, models explain.** The verdict comes only from deterministic checks. A model is called after they finish,
gets no rows of data, and its output is filtered against the evidence.

**The database is the queue.** A worker claims an audit with one conditional update and renews a lease while it runs. This
needs no message broker and survives crashes.

**Files live in the database.** They are small (25 MB by default), and it makes the application stateless.

**Results are snapshots.** A finished audit stores its inputs' hashes and all findings, and never changes afterwards.

**No metric library at run time.** Metrics are a few lines each and are compared with scikit-learn in the tests. This keeps
SciPy, NumPy and scikit-learn out of the image.

## Adding a check

1. Write a function in `audit/checks.py` that takes a `Dataset` and returns findings, and add it to `CHECKS` with its
   question, required records, remedy, claim wording and empty template.
2. Add cases to `tests/unit/test_checks.py`, and faulty, sound and near-miss cases to `evaluation/cases.py`.

The interface, reference page, templates and reports pick it up from there. Stored results do not change, but the coloured
strip gets one more band.

## Adding a model API format

Most APIs need only a connection in Settings. For a new format, add an `Adapter` to `providers/adapters.py` that builds the
request and reads the reply, and add its reply to `tests/upstream.py`.
