# Contributing

You need Python 3.11 or newer.

```bash
make install    # development environment in .venv
make run        # start PRISM on this computer
make check      # formatting, lint, types
make test       # unit and API tests
make e2e        # browser tests
make evaluate   # accuracy on cases with a known answer
```

To run the API tests on PostgreSQL as well, point `PRISM_TEST_DATABASE_URL` at an **empty** database. Its contents are
deleted before every test.

**Changing a table.** Edit `db/models.py`, then create a migration and read it before committing. A test compares the
migrations with the models.

**Changing a check.** See [Architecture](docs/ARCHITECTURE.md#adding-a-check). A wrong accusation costs a user more than a
missed one, so add near-miss cases, not only faults.

**Test data.** Tests build their records in code. Do not commit data files, and never real personal data.

**Releasing.** Update the version in `pyproject.toml` and `CHANGELOG.md`, merge, then push a tag such as `v6.1.0`.
