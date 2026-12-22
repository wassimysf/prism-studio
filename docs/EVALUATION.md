# Evaluation

Measured on 22 December 2026 with version 6.0.0. Commands are given so you can repeat each part.

## Accuracy on cases with a known answer

`python -m evaluation.run` builds 1,072 seeded cases in different sizes and formats, and audits them through the
real engine. It includes near misses: sound records that look suspicious.

| Check | Faults found | Faults missed | Sound cleared | False alarms |
|---|---|---|---|---|
| Groups kept apart | 84 | 0 | 44 | 0 |
| Samples used once | 40 | 0 | 80 | 0 |
| Training before testing | 40 | 0 | 80 | 0 |
| Reported metrics | 40 | 0 | 184 | 0 |
| All runs reported | 80 | 0 | 40 | 0 |
| No answer in the features | 40 | 0 | 80 | 0 |
| Declared settings | 80 | 0 | 40 | 0 |
| Growth rates | 40 | 0 | 80 | 0 |

**Compared with version 5.** Five of these checks existed in version 5. On their 712 cases:

| | Faults found | Faults missed | False alarms |
|---|---|---|---|
| Version 5 | 120 of 284 | 164 | 68 of 428 |
| Version 6 | 284 of 284 | 0 | 0 of 428 |

120 of the 284 faulty cases use column names or delimiters that version 5 did not document as supported. On the other 164,
version 5 found 120.

**What this does not show.** We wrote both the cases and the rules, so a perfect score means that the engine applies its
rules correctly. It does not predict accuracy on studies nobody has seen. That needs a set of real studies, labelled
independently, which does not exist yet.

## Correctness of the metrics

All 22 metrics are compared with scikit-learn on random data, including ties, unused classes and imbalance
(`tests/unit/test_metrics.py`).

## Tests

| Suite | Result |
|---|---|
| Unit and API tests on SQLite, Python 3.11, 3.12 and 3.13 | 555 passed |
| API tests on PostgreSQL 16 | 80 passed |
| Interface in Chrome, against a running server | 7 passed |
| Line and branch coverage | 93% |
| Lint, types, workflow files, Kubernetes 1.37 schemas, Compose file | no findings |
| Known vulnerabilities in 44 locked dependencies | 1, in a Pillow function that PRISM never calls; no fixed version yet |

## Behaviour under production conditions

- Four processes started at the same moment on an empty PostgreSQL database: one migration, one administrator, no errors.
- Two containers without root, on a read-only disk: a session opened on one worked on the other. One was killed while 16
  audits of 300,000 rows were queued or running. All 16 completed; the interrupted ones were taken over after the
  60-second lease.
- 96,504 audits of random and damaged files: no crash. An earlier round found one, which was fixed; a smaller version of
  this test runs with every change.
- 2,500 mixed requests from 30 parallel clients: no server error on SQLite or PostgreSQL. Median reply 0.2 seconds on two
  CPU cores. New audits were refused while 100 were waiting, as configured.
- One audit of a table with one million rows: 2.1 seconds and 491 MB of memory on two CPU cores.

## Not tested

- **Real model providers.** No API keys were available. Each request format follows the provider's published
  documentation and was tested against a local server that answers in that format. Press **Test** on a connection to check
  it with your key.
- **The official Python base image, Caddy and a Kubernetes cluster.** Docker Hub was not reachable. The Dockerfile was
  built on an equivalent local Python 3.13 image instead. CI builds and starts the real one.
- **Safari and Firefox**, and use with a screen reader.
- **An independent security review.** Have one done before storing regulated data, such as patient records.
