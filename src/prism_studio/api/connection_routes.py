"""Model providers and data sources."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, Request
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from prism_studio.api import schemas
from prism_studio.api.deps import Admin, Analyst, StateDep, Viewer, find_project, record
from prism_studio.api.project_routes import artifact_out, recognise, store_file
from prism_studio.audit.ingest import EXTENSIONS
from prism_studio.audit.worker import provider_spec
from prism_studio.core.errors import Conflict, Invalid, NotFound
from prism_studio.core.state import State
from prism_studio.db.models import DataSource, ModelProvider, utcnow
from prism_studio.net.templates import fill_url, placeholders
from prism_studio.providers.adapters import KIND_LABELS, PRESETS, STRUCTURED_MODES
from prism_studio.providers.client import ModelClient
from prism_studio.security.secrets import check_env_reference
from prism_studio.sources.fetch import SourceSpec, fetch, validate_options

router = APIRouter()

_TEXT_OPTIONS = {
    "auth_header",
    "auth_scheme",
    "token_limit_field",
    "api_version",
    "response_path",
    "usage_path",
    "method",
}
_MAP_OPTIONS = {"headers", "query", "extra_body", "body_template"}
_SECRET_HEADERS = {"authorization", "x-api-key", "api-key", "x-goog-api-key", "cookie", "proxy-authorization"}


def _no_secret_headers(headers: Any) -> None:
    for name, value in (headers or {}).items():
        if str(name).lower() in _SECRET_HEADERS and "{{" not in str(value):
            raise Invalid(f"Put the value of “{name}” in the credential field, where it is encrypted.")


def _provider_options(options: Mapping[str, Any]) -> dict[str, Any]:
    known = _TEXT_OPTIONS | _MAP_OPTIONS | {"max_output_tokens", "structured_output"}
    for name, value in options.items():
        if name not in known:
            raise Invalid(f"“{name}” is not a setting PRISM knows.")
        if value is None:
            continue
        if name in _TEXT_OPTIONS and not isinstance(value, str):
            raise Invalid(f"{name} must be text.")
        if name in _MAP_OPTIONS and not isinstance(value, Mapping):
            raise Invalid(f"{name} must be a JSON object.")
    tokens = options.get("max_output_tokens")
    if tokens is not None and (not isinstance(tokens, int) or not 256 <= tokens <= 200_000):
        raise Invalid("Max output tokens must be between 256 and 200,000.")
    if options.get("structured_output") not in {None, "", "auto", *STRUCTURED_MODES}:
        raise Invalid(f"structured_output must be auto or one of: {', '.join(STRUCTURED_MODES)}.")
    _no_secret_headers(options.get("headers"))
    return {k: v for k, v in options.items() if v is not None and (v != "" or k == "auth_scheme")}


def _store_secret(state: State, row: ModelProvider | DataSource, plain: str | None, env: str) -> None:
    if env:
        check_env_reference(env)
        row.secret, row.secret_env = None, env
    else:
        row.secret_env = ""
        if plain:
            row.secret = state.vault.seal(plain)


def _host_changed(old: str, new: str) -> bool:
    return urlsplit(old)[:2] != urlsplit(new)[:2]


def _provider_out(p: ModelProvider) -> schemas.ProviderOut:
    skip = {"has_key", "api_key_env"}
    fields = {k: getattr(p, k) for k in schemas.ProviderOut.model_fields if k not in skip}
    return schemas.ProviderOut(**fields, has_key=bool(p.secret or p.secret_env), api_key_env=p.secret_env)


def _find_provider(session: Session, provider_id: str) -> ModelProvider:
    provider = session.get(ModelProvider, provider_id)
    if not provider:
        raise NotFound("Model connection not found.")
    return provider


def _apply_provider(session: Session, state: State, row: ModelProvider, body: schemas.ProviderIn) -> None:
    taken = select(ModelProvider.id).where(ModelProvider.name == body.name, ModelProvider.id != (row.id or ""))
    if session.scalar(taken):
        raise Conflict(f"There is already a connection named “{body.name}”.")
    checked_url = fill_url(body.base_url, {"model": "m"}) if body.kind == "http" else body.base_url
    state.outbound.policy.check_url(checked_url)
    if row.base_url and row.secret and not body.api_key and _host_changed(row.base_url, body.base_url):
        raise Invalid("Enter the API key again. A saved key is never sent to a different server.")
    if body.kind == "http" and not body.options.get("body_template"):
        raise Invalid("A custom API needs a JSON body template.")
    row.name, row.kind, row.model = body.name, body.kind, body.model
    row.base_url = body.base_url if body.kind == "http" else body.base_url.rstrip("/")
    row.options, row.is_enabled = _provider_options(body.options), body.is_enabled
    _store_secret(state, row, body.api_key, body.api_key_env)
    row.updated_at = utcnow()
    if body.is_default:
        session.execute(update(ModelProvider).values(is_default=False))
    row.is_default = body.is_default


@router.get("/providers/presets", tags=["Model connections"], summary="Starting points for well-known APIs")
def presets(_me: Admin) -> dict[str, Any]:
    return {"presets": PRESETS, "kinds": KIND_LABELS}


@router.get("/providers/available", tags=["Model connections"], summary="Connections an audit can use")
def available(state: StateDep, _me: Viewer) -> list[schemas.ProviderChoice]:
    if not state.settings.model_features_enabled:
        return []
    with state.db.session() as session:
        rows = session.scalars(
            select(ModelProvider)
            .where(ModelProvider.is_enabled.is_(True))
            .order_by(ModelProvider.is_default.desc(), ModelProvider.name)
        )
        return [
            schemas.ProviderChoice(
                id=p.id, name=p.name, model=p.model, is_default=p.is_default, host=urlsplit(p.base_url).hostname or ""
            )
            for p in rows
        ]


@router.get("/providers", tags=["Model connections"], summary="List model connections")
def list_providers(state: StateDep, _me: Admin) -> list[schemas.ProviderOut]:
    with state.db.session() as session:
        return [_provider_out(p) for p in session.scalars(select(ModelProvider).order_by(ModelProvider.name))]


@router.post("/providers", status_code=201, tags=["Model connections"], summary="Connect a model API")
def create_provider(body: schemas.ProviderIn, request: Request, state: StateDep, me: Admin) -> schemas.ProviderOut:
    with state.db.session() as session:
        provider = ModelProvider(base_url="", options={})
        _apply_provider(session, state, provider, body)
        session.add(provider)
        session.flush()
        record(session, request, me.email, "provider.created", provider.id, name=body.name, url=body.base_url)
        return _provider_out(provider)


@router.put("/providers/{provider_id}", tags=["Model connections"], summary="Change a model connection")
def update_provider(
    provider_id: str, body: schemas.ProviderIn, request: Request, state: StateDep, me: Admin
) -> schemas.ProviderOut:
    with state.db.session() as session:
        provider = _find_provider(session, provider_id)
        _apply_provider(session, state, provider, body)
        record(session, request, me.email, "provider.updated", provider.id, name=body.name, url=body.base_url)
        return _provider_out(provider)


@router.delete(
    "/providers/{provider_id}", status_code=204, tags=["Model connections"], summary="Delete a model connection"
)
def delete_provider(provider_id: str, request: Request, state: StateDep, me: Admin) -> None:
    with state.db.session() as session:
        provider = _find_provider(session, provider_id)
        record(session, request, me.email, "provider.deleted", provider.id, name=provider.name)
        session.delete(provider)


def _client(state: State, provider_id: str) -> ModelClient:
    with state.db.session() as session:
        return ModelClient(state.outbound, provider_spec(state, _find_provider(session, provider_id)), max_attempts=1)


@router.post("/providers/{provider_id}/test", tags=["Model connections"], summary="Send one small real request")
def try_provider(provider_id: str, state: StateDep, _me: Admin) -> dict[str, Any]:
    return _client(state, provider_id).test()


@router.get("/providers/{provider_id}/models", tags=["Model connections"], summary="Ask the API which models it has")
def provider_models(provider_id: str, state: StateDep, _me: Admin) -> schemas.ModelList:
    return schemas.ModelList(models=_client(state, provider_id).list_models())


# --- data sources ---------------------------------------------------------------------------------


def source_spec(state: State, source: DataSource) -> SourceSpec:
    return SourceSpec(source.url, state.vault.resolve(source.secret, source.secret_env), source.options)


def _inputs(source: DataSource) -> list[str]:
    return SourceSpec(source.url, "", source.options).inputs


def _source_base(s: DataSource) -> dict[str, Any]:
    fields = {k: getattr(s, k) for k in ("id", "name", "description", "updated_at")}
    return {**fields, "host": urlsplit(s.url).hostname or "", "inputs": _inputs(s)}


def _source_admin(s: DataSource) -> schemas.SourceAdminOut:
    return schemas.SourceAdminOut(
        **_source_base(s),
        url=s.url,
        options=s.options,
        has_credential=bool(s.secret or s.secret_env),
        credential_env=s.secret_env,
    )


def _find_source(session: Session, source_id: str) -> DataSource:
    source = session.get(DataSource, source_id)
    if not source:
        raise NotFound("Data source not found.")
    return source


def _apply_source(session: Session, state: State, row: DataSource, body: schemas.SourceIn) -> None:
    if session.scalar(select(DataSource.id).where(DataSource.name == body.name, DataSource.id != (row.id or ""))):
        raise Conflict(f"There is already a data source named “{body.name}”.")
    validate_options(body.url, body.options)
    _no_secret_headers(body.options.get("headers"))
    state.outbound.policy.check_url(fill_url(body.url, dict.fromkeys(placeholders(body.url), "x")))
    if row.url and row.secret and not body.credential and _host_changed(row.url, body.url):
        raise Invalid("Enter the credential again. A saved credential is never sent to a different server.")
    row.name, row.description, row.url, row.options = body.name, body.description, body.url, body.options
    _store_secret(state, row, body.credential, body.credential_env)
    row.updated_at = utcnow()


@router.get("/sources", tags=["Data sources"], summary="List data sources")
def list_sources(state: StateDep, _me: Viewer) -> list[schemas.SourceOut]:
    with state.db.session() as session:
        rows = session.scalars(select(DataSource).order_by(DataSource.name))
        return [schemas.SourceOut(**_source_base(s)) for s in rows]


@router.post("/sources", status_code=201, tags=["Data sources"], summary="Connect an API that holds records")
def create_source(body: schemas.SourceIn, request: Request, state: StateDep, me: Admin) -> schemas.SourceAdminOut:
    with state.db.session() as session:
        source = DataSource(url="", options={})
        _apply_source(session, state, source, body)
        session.add(source)
        session.flush()
        record(session, request, me.email, "source.created", source.id, name=body.name, url=body.url)
        return _source_admin(source)


@router.get("/sources/{source_id}", tags=["Data sources"], summary="Get a data source's settings")
def get_source(source_id: str, state: StateDep, _me: Admin) -> schemas.SourceAdminOut:
    with state.db.session() as session:
        return _source_admin(_find_source(session, source_id))


@router.put("/sources/{source_id}", tags=["Data sources"], summary="Change a data source")
def update_source(
    source_id: str, body: schemas.SourceIn, request: Request, state: StateDep, me: Admin
) -> schemas.SourceAdminOut:
    with state.db.session() as session:
        source = _find_source(session, source_id)
        _apply_source(session, state, source, body)
        record(session, request, me.email, "source.updated", source.id, name=body.name, url=body.url)
        return _source_admin(source)


@router.delete("/sources/{source_id}", status_code=204, tags=["Data sources"], summary="Delete a data source")
def delete_source(source_id: str, request: Request, state: StateDep, me: Admin) -> None:
    with state.db.session() as session:
        source = _find_source(session, source_id)
        record(session, request, me.email, "source.deleted", source.id, name=source.name)
        session.delete(source)


@router.post("/sources/{source_id}/preview", tags=["Data sources"], summary="Read the first page without saving it")
def preview_source(source_id: str, body: schemas.SourceInputs, state: StateDep, _me: Analyst) -> schemas.SourcePreview:
    with state.db.session() as session:
        spec = source_spec(state, _find_source(session, source_id))
    found = fetch(state.outbound, spec, body.inputs, max_bytes=state.settings.max_upload_bytes, preview=True)
    text = found.content.decode()
    sample = "\n".join(text.splitlines()[:6]) if found.extension == ".csv" else text[:2000]
    return schemas.SourcePreview(
        kind=found.extension.lstrip("."),
        fields=found.fields,
        recognised=recognise(found.fields, {}) if found.extension == ".csv" else {},
        records=found.record_count,
        sample=sample[:4000],
    )


@router.post("/projects/{project_id}/import", status_code=201, tags=["Files"], summary="Import records from an API")
def import_from_source(
    project_id: str, body: schemas.SourceImport, request: Request, state: StateDep, me: Analyst
) -> schemas.ArtifactOut:
    with state.db.session() as session:
        find_project(session, project_id)
        source = _find_source(session, body.source_id)
        spec, source_name, host = source_spec(state, source), source.name, urlsplit(source.url).hostname
    found = fetch(state.outbound, spec, body.inputs, max_bytes=state.settings.max_upload_bytes)
    stem = body.file_name or " ".join([source_name, *body.inputs.values()])[:120]
    for extension in EXTENSIONS:
        stem = stem.removesuffix(extension)
    detail = {
        "source": source_name,
        "host": host,
        "inputs": body.inputs,
        "retrieved_at": utcnow().isoformat(timespec="seconds"),
        "records": found.record_count,
        "pages": found.pages,
        "complete": found.complete,
    }
    with state.db.session() as session:
        project = find_project(session, project_id)
        name = stem.replace("/", "-").replace("\\", "-") + found.extension
        artifact = store_file(
            session, state, project, name, found.content, me.email, origin="api", origin_detail=detail
        )
        if not found.complete:
            artifact.note = f"Only the first {found.pages} pages were read. Raise “Most pages to read” to get the rest."
        record(session, request, me.email, "file.imported", artifact.id, name=artifact.name, source=source_name)
        return artifact_out(artifact)
