"""Projects, files, claims and audits."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from typing import Annotated, Any
from urllib.parse import quote

from fastapi import APIRouter, File, Request, Response, UploadFile
from sqlalchemy import func, select
from sqlalchemy.orm import Session, undefer

from prism_studio.api import schemas
from prism_studio.api.deps import Analyst, StateDep, Viewer, find_project, record
from prism_studio.audit.checks import CHECKS, CHECKS_BY_ID, checks_for
from prism_studio.audit.engine import suggest_claims
from prism_studio.audit.ingest import EXTENSIONS, clean_name, parse
from prism_studio.audit.model_review import ModelReviewer
from prism_studio.audit.records import COLUMN_ALIASES, Table, TextFile
from prism_studio.audit.worker import provider_spec
from prism_studio.core.errors import Conflict, Invalid, NotFound, PayloadTooLarge, TooManyRequests
from prism_studio.core.state import State
from prism_studio.db.models import Artifact, Audit, Claim, ModelProvider, Project, utcnow
from prism_studio.providers.client import ModelClient
from prism_studio.reports.pdf import audit_pdf

router = APIRouter()
PROSE = {".md", ".txt", ".pdf"}


def recognise(columns: Sequence[str], column_map: dict[str, str]) -> dict[str, str]:
    """Which of the file's columns PRISM will use for what."""
    table = Table("", "", list(columns), "", ",", column_map)
    return {role: name for role in COLUMN_ALIASES if (name := table.locate(role))}


def artifact_out(a: Artifact) -> schemas.ArtifactOut:
    fields = {k: getattr(a, k) for k in schemas.ArtifactOut.model_fields if k != "recognised"}
    return schemas.ArtifactOut(**fields, recognised=recognise(a.columns, a.column_map))


def claim_out(c: Claim) -> schemas.ClaimOut:
    fields = {k: getattr(c, k) for k in schemas.ClaimOut.model_fields if k != "detected_checks"}
    return schemas.ClaimOut(**fields, detected_checks=checks_for(c.statement))


def store_file(
    session: Session, state: State, project: Project, name: str, content: bytes, actor: str, **origin: Any
) -> Artifact:
    name, extension = clean_name(name)
    if len(content) > state.settings.max_upload_bytes:
        raise PayloadTooLarge(f"The file is larger than {state.settings.max_upload_mb} MB.")
    names = set(session.scalars(select(Artifact.name).where(Artifact.project_id == project.id)))
    if len(names) >= state.settings.max_project_files:
        raise Conflict(f"A project can hold {state.settings.max_project_files} files.")
    if name in names:
        raise Conflict(f"This project already has a file named “{name}”. Delete it first or rename the new one.")
    parsed = parse(extension, content)
    artifact = Artifact(
        project_id=project.id,
        name=name,
        extension=extension,
        size_bytes=len(content),
        sha256=hashlib.sha256(content).hexdigest(),
        content=content,
        text=parsed.text,
        note=parsed.note,
        columns=parsed.columns,
        created_by=actor,
        **origin,
    )
    session.add(artifact)
    project.updated_at = utcnow()
    session.flush()
    return artifact


def find_artifact(session: Session, project_id: str, artifact_id: str, *load: Any) -> Artifact:
    query = select(Artifact).where(Artifact.id == artifact_id, Artifact.project_id == project_id)
    artifact = session.scalar(query.options(*(undefer(c) for c in load)))
    if not artifact:
        raise NotFound("File not found.")
    return artifact


def _download(name: str, content: bytes, media_type: str) -> Response:
    disposition = f"attachment; filename*=UTF-8''{quote(name)}"
    return Response(content, media_type=media_type, headers={"Content-Disposition": disposition})


# --- projects ---------------------------------------------------------------------------------


@router.get("/projects", tags=["Projects"], summary="List projects")
def list_projects(state: StateDep, _me: Viewer) -> list[schemas.ProjectListItem]:
    with state.db.session() as session:
        projects = session.scalars(select(Project).order_by(Project.updated_at.desc())).all()

        def counts(model: Any) -> dict[str, int]:
            rows = session.execute(select(model.project_id, func.count()).group_by(model.project_id))
            return {row[0]: row[1] for row in rows}

        files, claims = counts(Artifact), counts(Claim)
        newest = select(Audit.project_id, func.max(Audit.created_at).label("at")).group_by(Audit.project_id).subquery()
        latest = {
            a.project_id: schemas.AuditOut.model_validate(a)
            for a in session.scalars(
                select(Audit).join(
                    newest, (Audit.project_id == newest.c.project_id) & (Audit.created_at == newest.c.at)
                )
            )
        }
        return [
            schemas.ProjectListItem(
                **schemas.ProjectOut.model_validate(p).model_dump(),
                files=files.get(p.id, 0),
                claims=claims.get(p.id, 0),
                latest_audit=latest.get(p.id),
            )
            for p in projects
        ]


@router.post("/projects", status_code=201, tags=["Projects"], summary="Create a project")
def create_project(body: schemas.ProjectIn, request: Request, state: StateDep, me: Analyst) -> schemas.ProjectOut:
    with state.db.session() as session:
        project = Project(title=body.title, objective=body.objective, created_by=me.email)
        session.add(project)
        session.flush()
        record(session, request, me.email, "project.created", project.id, title=project.title)
        return schemas.ProjectOut.model_validate(project)


@router.get("/projects/{project_id}", tags=["Projects"], summary="Get a project with its files, claims and audits")
def get_project(project_id: str, state: StateDep, _me: Viewer) -> schemas.ProjectDetail:
    with state.db.session() as session:
        project = find_project(session, project_id)

        def rows(model: Any, *order: Any) -> Any:
            return session.scalars(select(model).where(model.project_id == project_id).order_by(*order))

        return schemas.ProjectDetail(
            **schemas.ProjectOut.model_validate(project).model_dump(),
            artifacts=[artifact_out(a) for a in rows(Artifact, Artifact.created_at, Artifact.id)],
            claims=[claim_out(c) for c in rows(Claim, Claim.created_at, Claim.id)],
            audits=[schemas.AuditOut.model_validate(a) for a in rows(Audit, Audit.created_at.desc()).fetchmany(100)],
        )


@router.put("/projects/{project_id}", tags=["Projects"], summary="Rename a project or change its objective")
def update_project(
    project_id: str, body: schemas.ProjectIn, request: Request, state: StateDep, me: Analyst
) -> schemas.ProjectOut:
    with state.db.session() as session:
        project = find_project(session, project_id)
        project.title, project.objective, project.updated_at = body.title, body.objective, utcnow()
        record(session, request, me.email, "project.updated", project.id, title=project.title)
        return schemas.ProjectOut.model_validate(project)


@router.delete("/projects/{project_id}", status_code=204, tags=["Projects"], summary="Delete a project and its data")
def delete_project(project_id: str, request: Request, state: StateDep, me: Analyst) -> None:
    with state.db.session() as session:
        project = find_project(session, project_id)
        record(session, request, me.email, "project.deleted", project.id, title=project.title)
        session.delete(project)


# --- files --------------------------------------------------------------------------------------


@router.post("/projects/{project_id}/files", status_code=201, tags=["Files"], summary="Upload a file")
def upload_file(
    project_id: str, request: Request, state: StateDep, me: Analyst, file: Annotated[UploadFile, File()]
) -> schemas.ArtifactOut:
    """CSV, TSV, JSON, PDF, Markdown, text or Python. Files are read, never executed."""
    content = file.file.read(state.settings.max_upload_bytes + 1)
    with state.db.session() as session:
        project = find_project(session, project_id)
        artifact = store_file(session, state, project, file.filename or "", content, me.email)
        record(session, request, me.email, "file.uploaded", artifact.id, name=artifact.name, sha256=artifact.sha256)
        return artifact_out(artifact)


@router.get("/projects/{project_id}/files/{file_id}/text", tags=["Files"], summary="Preview the text PRISM reads")
def file_text(project_id: str, file_id: str, state: StateDep, _me: Viewer, limit: int = 20_000) -> schemas.ArtifactText:
    limit = max(1, min(limit, 200_000))
    with state.db.session() as session:
        text = find_artifact(session, project_id, file_id, Artifact.text).text
        return schemas.ArtifactText(text=text[:limit], shortened=len(text) > limit)


@router.get("/projects/{project_id}/files/{file_id}/content", tags=["Files"], summary="Download the original file")
def file_content(project_id: str, file_id: str, state: StateDep, _me: Viewer) -> Response:
    with state.db.session() as session:
        artifact = find_artifact(session, project_id, file_id, Artifact.content)
        return _download(artifact.name, artifact.content, EXTENSIONS[artifact.extension])


@router.patch("/projects/{project_id}/files/{file_id}", tags=["Files"], summary="Choose what each column means")
def map_columns(
    project_id: str, file_id: str, body: schemas.ColumnMap, request: Request, state: StateDep, me: Analyst
) -> schemas.ArtifactOut:
    with state.db.session() as session:
        artifact = find_artifact(session, project_id, file_id)
        for role, column in body.column_map.items():
            if role not in COLUMN_ALIASES:
                raise Invalid(f"“{role}” is not a column meaning PRISM knows.")
            if column not in artifact.columns:
                raise Invalid(f"The file has no column “{column}”.")
        artifact.column_map = body.column_map
        record(session, request, me.email, "file.columns_mapped", artifact.id, column_map=body.column_map)
        return artifact_out(artifact)


@router.delete("/projects/{project_id}/files/{file_id}", status_code=204, tags=["Files"], summary="Delete a file")
def delete_file(project_id: str, file_id: str, request: Request, state: StateDep, me: Analyst) -> None:
    with state.db.session() as session:
        artifact = find_artifact(session, project_id, file_id)
        record(session, request, me.email, "file.deleted", artifact.id, name=artifact.name)
        session.delete(artifact)


# --- claims -------------------------------------------------------------------------------------


def _check_claim(session: Session, project_id: str, body: schemas.ClaimIn) -> None:
    unknown = [c for c in body.check_ids if c not in CHECKS_BY_ID]
    if unknown:
        raise Invalid(f"There is no check named “{unknown[0]}”.")
    if body.source_artifact_id:
        find_artifact(session, project_id, body.source_artifact_id)


@router.post("/projects/{project_id}/claims", status_code=201, tags=["Claims"], summary="Add a claim to test")
def create_claim(
    project_id: str, body: schemas.ClaimIn, request: Request, state: StateDep, me: Analyst
) -> schemas.ClaimOut:
    with state.db.session() as session:
        find_project(session, project_id)
        _check_claim(session, project_id, body)
        claim = Claim(
            project_id=project_id,
            created_by=me.email,
            origin="document" if body.source_artifact_id else "manual",
            **body.model_dump(),
        )
        session.add(claim)
        session.flush()
        record(session, request, me.email, "claim.created", claim.id)
        return claim_out(claim)


def _find_claim(session: Session, project_id: str, claim_id: str) -> Claim:
    claim = session.get(Claim, claim_id)
    if not claim or claim.project_id != project_id:
        raise NotFound("Claim not found.")
    return claim


@router.put("/projects/{project_id}/claims/{claim_id}", tags=["Claims"], summary="Edit a claim")
def update_claim(
    project_id: str, claim_id: str, body: schemas.ClaimIn, request: Request, state: StateDep, me: Analyst
) -> schemas.ClaimOut:
    with state.db.session() as session:
        claim = _find_claim(session, project_id, claim_id)
        _check_claim(session, project_id, body)
        claim.statement, claim.check_ids = body.statement, body.check_ids
        record(session, request, me.email, "claim.updated", claim.id)
        return claim_out(claim)


@router.delete("/projects/{project_id}/claims/{claim_id}", status_code=204, tags=["Claims"], summary="Delete a claim")
def delete_claim(project_id: str, claim_id: str, request: Request, state: StateDep, me: Analyst) -> None:
    with state.db.session() as session:
        session.delete(_find_claim(session, project_id, claim_id))
        record(session, request, me.email, "claim.deleted", claim_id)


@router.post("/projects/{project_id}/claims/suggest", tags=["Claims"], summary="Find testable claims in documents")
def suggest(
    project_id: str, body: schemas.SuggestRequest, request: Request, state: StateDep, me: Analyst
) -> schemas.ClaimSuggestions:
    """Quotes sentences from the documents. With ``provider_id`` and ``artifact_id``, a model reads one document
    instead, and any quote that is not in the document word for word is dropped."""
    with state.db.session() as session:
        find_project(session, project_id)
        query = select(Artifact).where(Artifact.project_id == project_id, Artifact.extension.in_(PROSE))
        if body.artifact_id:
            query = query.where(Artifact.id == body.artifact_id)
        documents = session.scalars(query.order_by(Artifact.created_at).options(undefer(Artifact.text))).all()
        existing = {
            s.casefold() for s in session.scalars(select(Claim.statement).where(Claim.project_id == project_id))
        }
        client = None
        if body.provider_id:
            if not body.artifact_id:
                raise Invalid("Choose the document that the model should read.")
            provider = usable_provider(session, state, body.provider_id)
            client = ModelClient(state.outbound, provider_spec(state, provider))
            record(session, request, me.email, "model.document_sent", body.artifact_id, provider=provider.name)
    if not documents:
        raise Invalid("Import a PDF, Markdown or text document first.")
    ids = {d.name: d.id for d in documents}
    texts = [TextFile(d.name, d.sha256, d.extension, d.text) for d in documents]
    rejected = 0
    if client:
        answer = ModelReviewer(client).extract_claims(texts[0])
        found, rejected = answer["claims"], answer["rejected"]
    else:
        found = suggest_claims(texts)
    fresh = [{**s, "artifact_id": ids[s["file"]]} for s in found if s["statement"].casefold() not in existing]
    return schemas.ClaimSuggestions(method="model" if client else "wording", suggestions=fresh, rejected=rejected)


# --- audits ---------------------------------------------------------------------------------------


def usable_provider(session: Session, state: State, provider_id: str) -> ModelProvider:
    if not state.settings.model_features_enabled:
        raise Conflict("Model features are turned off on this server.")
    provider = session.get(ModelProvider, provider_id)
    if not provider or not provider.is_enabled:
        raise NotFound("This model connection does not exist or is turned off.")
    return provider


@router.post("/projects/{project_id}/audits", status_code=202, tags=["Audits"], summary="Start an audit")
def start_audit(
    project_id: str, body: schemas.AuditCreate, request: Request, state: StateDep, me: Analyst
) -> schemas.AuditOut:
    """Runs in the background. Poll ``GET /audits/{audit_id}`` until ``status`` is completed, failed or cancelled."""
    with state.db.session() as session:
        project = find_project(session, project_id)
        if not session.scalar(select(Artifact.id).where(Artifact.project_id == project_id).limit(1)):
            raise Invalid("Import at least one file before starting an audit.")
        waiting = session.scalar(select(func.count()).select_from(Audit).where(Audit.status == "queued")) or 0
        if waiting >= state.settings.max_queued_audits:
            raise TooManyRequests("The audit queue is full. Try again in a few minutes.")
        audit = Audit(project_id=project_id, created_by=me.email)
        if body.provider_id:
            provider = usable_provider(session, state, body.provider_id)
            audit.provider_id, audit.provider_name, audit.model = provider.id, provider.name, provider.model
        session.add(audit)
        project.updated_at = utcnow()
        session.flush()
        record(session, request, me.email, "audit.started", audit.id, project=project_id, provider=audit.provider_name)
        out = schemas.AuditOut.model_validate(audit)
    request.app.state.worker.wake()
    return out


def _find_audit(session: Session, audit_id: str) -> Audit:
    audit = session.scalar(select(Audit).where(Audit.id == audit_id).options(undefer(Audit.result)))
    if not audit:
        raise NotFound("Audit not found.")
    return audit


@router.get("/audits/{audit_id}", tags=["Audits"], summary="Get an audit and its result")
def get_audit(audit_id: str, state: StateDep, _me: Viewer) -> schemas.AuditDetail:
    with state.db.session() as session:
        return schemas.AuditDetail.model_validate(_find_audit(session, audit_id))


@router.post("/audits/{audit_id}/cancel", tags=["Audits"], summary="Stop a waiting or running audit")
def cancel_audit(audit_id: str, request: Request, state: StateDep, me: Analyst) -> schemas.AuditOut:
    with state.db.session() as session:
        audit = _find_audit(session, audit_id)
        if audit.status not in {"queued", "running"}:
            raise Conflict("This audit has already finished.")
        audit.cancel_requested = True
        if audit.status == "queued":
            audit.status, audit.stage, audit.finished_at = "cancelled", "cancelled", utcnow()
        record(session, request, me.email, "audit.cancelled", audit.id)
        return schemas.AuditOut.model_validate(audit)


@router.delete("/audits/{audit_id}", status_code=204, tags=["Audits"], summary="Delete an audit")
def delete_audit(audit_id: str, request: Request, state: StateDep, me: Analyst) -> None:
    with state.db.session() as session:
        audit = _find_audit(session, audit_id)
        if audit.status in {"queued", "running"}:
            raise Conflict("Stop the audit before deleting it.")
        record(session, request, me.email, "audit.deleted", audit.id, project=audit.project_id)
        session.delete(audit)


def _finished(state: State, audit_id: str) -> tuple[Audit, dict[str, Any]]:
    with state.db.session() as session:
        audit = _find_audit(session, audit_id)
        if audit.status != "completed" or not audit.result:
            raise Conflict("Only a completed audit has a report.")
        return audit, audit.result


@router.get("/audits/{audit_id}/report.pdf", tags=["Audits"], summary="Download the PDF report")
def report_pdf(audit_id: str, state: StateDep, _me: Viewer) -> Response:
    audit, result = _finished(state, audit_id)
    return _download(f"PRISM audit {audit_id}.pdf", audit_pdf(audit, result), "application/pdf")


@router.get("/audits/{audit_id}/report.json", tags=["Audits"], summary="Download the full result as JSON")
def report_json(audit_id: str, state: StateDep, _me: Viewer) -> Response:
    audit, result = _finished(state, audit_id)
    header = schemas.AuditOut.model_validate(audit).model_dump(mode="json")
    body = json.dumps({"audit": header, "result": result}, indent=2, ensure_ascii=False)
    return _download(f"PRISM audit {audit_id}.json", body.encode(), "application/json")


# --- reference ------------------------------------------------------------------------------------


@router.get("/checks", tags=["Checks"], summary="What PRISM can check and which records it needs")
def list_checks(_me: Viewer) -> dict[str, Any]:
    return {
        "checks": [
            {
                "id": c.id,
                "title": c.title,
                "question": c.question,
                "records": c.records,
                "needs_claim": c.needs_claim,
                "templates": [t.file for t in c.templates],
            }
            for c in CHECKS
        ],
        "columns": {role: list(names) for role, names in COLUMN_ALIASES.items()},
        "file_types": sorted(EXTENSIONS),
    }


@router.get("/checks/templates/{file_name}", tags=["Checks"], summary="Download an empty file with the right headings")
def template(file_name: str, _me: Viewer) -> Response:
    for check in CHECKS:
        for item in check.templates:
            if item.file == file_name:
                return _download(item.file, item.content.encode(), "text/plain; charset=utf-8")
    raise NotFound("Template not found.")
