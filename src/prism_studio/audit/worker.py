"""Run queued audits. The database is the queue, so any number of processes can share the work."""

from __future__ import annotations

import logging
import os
import socket
import threading
import time
import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session, undefer

from prism_studio.audit.engine import Cancelled, ClaimInput, FileInput, run_audit
from prism_studio.audit.model_review import ModelReviewer
from prism_studio.core.errors import AppError
from prism_studio.core.logs import request_id
from prism_studio.core.state import State
from prism_studio.db.models import Artifact, Audit, Claim, ModelProvider, Project, utcnow
from prism_studio.providers.adapters import ProviderSpec
from prism_studio.providers.client import ModelClient

log = logging.getLogger(__name__)

MAX_ATTEMPTS = 2
POLL_SECONDS = 2.0


def provider_spec(state: State, provider: ModelProvider) -> ProviderSpec:
    secret = state.vault.resolve(provider.secret, provider.secret_env)
    return ProviderSpec(provider.kind, provider.base_url, provider.model, secret, provider.options)


def snapshot(session: Session, project_id: str) -> tuple[Project, list[FileInput], list[ClaimInput]]:
    project = session.get_one(Project, project_id)
    artifacts = session.scalars(
        select(Artifact)
        .where(Artifact.project_id == project_id)
        .order_by(Artifact.created_at, Artifact.id)
        .options(undefer(Artifact.text))
    )
    files = [FileInput(a.name, a.extension, a.sha256, a.size_bytes, a.origin, a.text, a.column_map) for a in artifacts]
    claims = session.scalars(select(Claim).where(Claim.project_id == project_id).order_by(Claim.created_at, Claim.id))
    return project, files, [ClaimInput(c.id, c.statement, tuple(c.check_ids)) for c in claims]


class Worker:
    def __init__(self, state: State, threads: int) -> None:
        self._state = state
        self._name = f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:6]}"[:80]
        self._stop = threading.Event()
        self._wake = threading.Condition()
        self._running: set[str] = set()
        self._lock = threading.Lock()
        self._threads = [threading.Thread(target=self._loop, name=f"audit-{i}", daemon=True) for i in range(threads)]
        if threads:
            self._threads.append(threading.Thread(target=self._keep_leases, name="audit-leases", daemon=True))

    def start(self) -> None:
        for thread in self._threads:
            thread.start()

    def stop(self, timeout: float = 20) -> None:
        """Let running audits finish. Any that do not are picked up again after their lease expires."""
        self._stop.set()
        self.wake()
        deadline = time.monotonic() + timeout
        for thread in self._threads:
            thread.join(max(0.1, deadline - time.monotonic()))

    def wake(self) -> None:
        with self._wake:
            self._wake.notify_all()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                worked = self.run_one()
            except Exception:
                log.exception("audit worker error")
                worked = False
            if not worked:
                with self._wake:
                    if not self._stop.is_set():
                        self._wake.wait(POLL_SECONDS)

    def _keep_leases(self) -> None:
        interval = self._state.settings.job_lease_seconds / 4
        while not self._stop.wait(interval) or self._running:
            with self._lock:
                held = list(self._running)
            if held:
                try:
                    with self._state.db.session() as session:
                        session.execute(
                            update(Audit)
                            .where(Audit.id.in_(held), Audit.worker_id == self._name)
                            .values(lease_expires_at=self._lease())
                        )
                except Exception:
                    log.exception("could not renew audit leases")
            if self._stop.is_set():
                time.sleep(min(interval, 1))

    def _lease(self) -> Any:
        return utcnow() + timedelta(seconds=self._state.settings.job_lease_seconds)

    def run_one(self) -> bool:
        audit_id = self._claim()
        if not audit_id:
            return False
        with self._lock:
            self._running.add(audit_id)
        token = request_id.set(audit_id)
        try:
            self._execute(audit_id)
        finally:
            request_id.reset(token)
            with self._lock:
                self._running.discard(audit_id)
        return True

    def _claim(self) -> str | None:
        """Take the oldest waiting audit, or one whose worker disappeared."""
        now = utcnow()
        with self._state.db.session() as session:
            session.execute(
                update(Audit)
                .where(Audit.status == "running", Audit.lease_expires_at < now, Audit.attempts >= MAX_ATTEMPTS)
                .values(status="failed", stage="failed", finished_at=now, error="The server stopped during this audit.")
            )
            free = or_(Audit.status == "queued", (Audit.status == "running") & (Audit.lease_expires_at < now))
            candidates = session.scalars(select(Audit.id).where(free).order_by(Audit.created_at).limit(5)).all()
            for candidate in candidates:
                taken = session.execute(
                    update(Audit)
                    .where(Audit.id == candidate, free)
                    .values(
                        status="running",
                        stage="reading",
                        worker_id=self._name,
                        started_at=now,
                        lease_expires_at=self._lease(),
                        attempts=Audit.attempts + 1,
                    )
                    .execution_options(synchronize_session=False)
                )
                if taken.rowcount == 1:  # type: ignore[attr-defined]
                    return candidate
        return None

    def _progress(self, audit_id: str, stage: str) -> None:
        with self._state.db.session() as session:
            audit = session.get(Audit, audit_id)
            if audit is None or audit.cancel_requested or audit.worker_id != self._name:
                raise Cancelled
            audit.stage = stage
            audit.lease_expires_at = self._lease()

    def _execute(self, audit_id: str) -> None:
        started = time.monotonic()
        status, error, result = "completed", "", None
        try:
            with self._state.db.session() as session:
                audit = session.get_one(Audit, audit_id)
                project, files, claims = snapshot(session, audit.project_id)
                reviewer = self._reviewer(session, audit)
            result = run_audit(
                project.title,
                project.objective,
                files,
                claims,
                max_rows=self._state.settings.max_table_rows,
                reviewer=reviewer,
                on_stage=lambda stage: self._progress(audit_id, stage),
            )
        except Cancelled:
            status = "cancelled"
        except AppError as exc:
            status, error = "failed", exc.message
        except Exception:
            log.exception("audit failed")
            status, error = "failed", f"An internal error stopped this audit. Quote {audit_id} to your administrator."
        self._finish(audit_id, status, error, result)
        verdict = result["verdict"] if result else ""
        self._state.telemetry.audits.labels(status, verdict).inc()
        self._state.telemetry.audit_seconds.observe(time.monotonic() - started)
        log.info("audit finished", extra={"status": status, "verdict": verdict})

    def _reviewer(self, session: Session, audit: Audit) -> ModelReviewer | None:
        if not audit.provider_id:
            if audit.provider_name:
                raise AppError(f"The model connection “{audit.provider_name}” was deleted.")
            return None
        provider = session.get_one(ModelProvider, audit.provider_id)
        return ModelReviewer(ModelClient(self._state.outbound, provider_spec(self._state, provider)))

    def _finish(self, audit_id: str, status: str, error: str, result: dict[str, Any] | None) -> None:
        with self._state.db.session() as session:
            session.execute(
                update(Audit)
                .where(Audit.id == audit_id, Audit.worker_id == self._name)  # ignore a job someone else took over
                .values(
                    status=status,
                    stage=status,
                    error=error,
                    result=result,
                    verdict=result["verdict"] if result else "",
                    strip=[c["status"] for c in result["checks"]] if result else [],
                    finished_at=utcnow(),
                    lease_expires_at=None,
                )
            )
