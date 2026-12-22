"""The queue: crashes, several workers and cancellation."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from collections import Counter
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from prism_studio.audit import worker as worker_module
from prism_studio.audit.worker import Worker
from prism_studio.core.state import State
from prism_studio.db.models import Artifact, Audit, Project, User, utcnow
from tests.api.conftest import KEY, make_settings


@pytest.fixture
def state(tmp_path: Path):
    built = State.build(make_settings(tmp_path))
    built.db.migrate()
    yield built
    built.close()


def queue(state: State, count: int = 1) -> list[str]:
    with state.db.session() as session:
        project = Project(title="Queue")
        session.add(project)
        session.flush()
        text = "group_id,split\na,train\nb,test\n"
        session.add(
            Artifact(project_id=project.id, name="s.csv", extension=".csv", size_bytes=1, sha256="0" * 64,
                     content=text.encode(), text=text, columns=["group_id", "split"])
        )  # fmt: skip
        audits = [Audit(project_id=project.id) for _ in range(count)]
        session.add_all(audits)
        session.flush()
        return [a.id for a in audits]


def load(state: State, audit_id: str) -> Audit:
    with state.db.session() as session:
        return session.get_one(Audit, audit_id)


def test_several_workers_never_run_an_audit_twice(state: State, monkeypatch: pytest.MonkeyPatch) -> None:
    ids = queue(state, 20)
    executed: Counter[str] = Counter()
    lock = threading.Lock()
    original = Worker._execute

    def counting(self: Worker, audit_id: str) -> None:
        with lock:
            executed[audit_id] += 1
        original(self, audit_id)

    monkeypatch.setattr(Worker, "_execute", counting)

    def drain() -> None:
        runner = Worker(state, 0)
        while runner.run_one():
            pass

    threads = [threading.Thread(target=drain) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert executed == Counter(dict.fromkeys(ids, 1))
    assert {load(state, i).status for i in ids} == {"completed"}


def test_an_audit_is_resumed_after_a_crash_and_then_given_up(state: State) -> None:
    (audit_id,) = queue(state)
    crashed = Worker(state, 0)
    assert crashed._claim() == audit_id
    assert Worker(state, 0).run_one() is False  # the lease still holds
    past = utcnow() - timedelta(seconds=1)
    with state.db.session() as session:
        session.execute(update(Audit).values(lease_expires_at=past))
    assert Worker(state, 0).run_one() is True
    assert load(state, audit_id).status == "completed"
    crashed._finish(audit_id, "failed", "late", None)  # the first worker wakes up again: ignored
    assert load(state, audit_id).status == "completed"

    (second,) = queue(state)
    for _ in range(worker_module.MAX_ATTEMPTS):
        assert Worker(state, 0)._claim() == second
        with state.db.session() as session:
            session.execute(update(Audit).where(Audit.id == second).values(lease_expires_at=past))
    assert Worker(state, 0).run_one() is False
    assert load(state, second).status == "failed"
    assert "stopped" in load(state, second).error


def test_cancelling_a_running_audit(state: State, monkeypatch: pytest.MonkeyPatch) -> None:
    (audit_id,) = queue(state)
    original = Worker._progress

    def cancel_midway(self: Worker, running: str, stage: str) -> None:
        if stage == "check:time_order":
            with state.db.session() as session:
                session.execute(update(Audit).values(cancel_requested=True))
        original(self, running, stage)

    monkeypatch.setattr(Worker, "_progress", cancel_midway)
    Worker(state, 0).run_one()
    audit = load(state, audit_id)
    assert (audit.status, audit.verdict) == ("cancelled", "")


def test_an_internal_error_is_not_shown_to_users(state: State, monkeypatch: pytest.MonkeyPatch) -> None:
    (audit_id,) = queue(state)

    def explode(*args: object, **kwargs: object) -> None:
        raise RuntimeError("secret detail")

    monkeypatch.setattr(worker_module, "run_audit", explode)
    Worker(state, 0).run_one()
    audit = load(state, audit_id)
    assert audit.status == "failed"
    assert "secret detail" not in audit.error
    assert audit_id in audit.error


def test_leases_are_renewed_while_an_audit_runs(tmp_path: Path) -> None:
    state = State.build(make_settings(tmp_path, job_lease_seconds=10))
    state.settings.job_lease_seconds = 1
    state.db.migrate()
    (audit_id,) = queue(state)
    runner = Worker(state, 1)
    assert runner._claim() == audit_id
    runner._running.add(audit_id)
    before = load(state, audit_id).lease_expires_at
    keeper = threading.Thread(target=runner._keep_leases, daemon=True)
    keeper.start()
    keeper.join(0.8)
    after = load(state, audit_id).lease_expires_at
    assert before is not None
    assert after is not None
    assert after > before
    runner._running.clear()
    runner._stop.set()
    keeper.join(5)
    state.close()


START = """
import sys, time
from prism_studio.core.config import Settings
from prism_studio.core.state import State
from prism_studio.security.accounts import bootstrap_admin
state = State.build(Settings(_env_file=None))
time.sleep(max(0, float(sys.argv[1]) - time.time()))
state.db.migrate()
with state.db.session() as session:
    print(bootstrap_admin(session, state.settings))
"""


@pytest.mark.skipif("PRISM_TEST_DATABASE_URL" not in os.environ, reason="replicas need PostgreSQL")
def test_replicas_that_start_together(tmp_path: Path) -> None:
    """Separate processes migrate an empty database and create the first administrator at the same moment."""
    env = os.environ | {
        "PRISM_DATA_DIR": str(tmp_path), "PRISM_DATABASE_URL": os.environ["PRISM_TEST_DATABASE_URL"],
        "PRISM_SECRET_KEY": KEY, "PRISM_AUTH_MODE": "password",
        "PRISM_BOOTSTRAP_ADMIN_EMAIL": "a@example.org", "PRISM_BOOTSTRAP_ADMIN_PASSWORD": "a long enough password",
    }  # fmt: skip
    command = [sys.executable, "-c", START, str(time.time() + 3)]
    pipe = subprocess.PIPE
    replicas = [subprocess.Popen(command, env=env, stdout=pipe, stderr=pipe, text=True) for _ in range(4)]
    results = [(*r.communicate(timeout=60), r.returncode) for r in replicas]
    assert [code for _, _, code in results] == [0, 0, 0, 0], results
    assert sorted(out.strip() for out, _, _ in results) == ["None", "None", "None", "a@example.org"]


def test_database_errors_do_not_print_values(state: State) -> None:
    def add_twice() -> None:
        with state.db.session() as session:
            session.add_all([User(email="same@example.org", password_hash="hash-to-hide") for _ in range(2)])

    with pytest.raises(IntegrityError) as caught:
        add_twice()
    assert "hash-to-hide" not in str(caught.value)


def test_migrations_match_the_models(state: State) -> None:
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext

    from prism_studio.db.models import Base

    with state.db.engine.connect() as connection:
        context = MigrationContext.configure(connection)
        assert compare_metadata(context, Base.metadata) == []
    with state.db.session() as session:
        assert session.scalars(select(Project)).all() == []
