"""Request and response bodies."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

Text200 = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=200)]
Name100 = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
LongText = Annotated[str, StringConstraints(strip_whitespace=True, max_length=5000)]
Statement = Annotated[str, StringConstraints(strip_whitespace=True, min_length=8, max_length=3000)]
RoleName = Literal["viewer", "analyst", "admin"]
Kind = Literal["openai", "openai_responses", "anthropic", "gemini", "http"]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Output(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# --- accounts ---


class SignIn(Input):
    email: Annotated[str, StringConstraints(max_length=254)]
    password: Annotated[str, StringConstraints(max_length=256)]


class Me(BaseModel):
    signed_in: bool
    auth_mode: str
    email: str = ""
    name: str = ""
    role: str = ""
    can_edit: bool = False
    is_admin: bool = False
    version: str
    model_features: bool = True
    max_upload_mb: int = 0


class PasswordChange(Input):
    current_password: Annotated[str, StringConstraints(max_length=256)]
    new_password: Annotated[str, StringConstraints(max_length=256)]


class UserCreate(Input):
    email: Annotated[str, StringConstraints(max_length=254)]
    name: Annotated[str, StringConstraints(strip_whitespace=True, max_length=150)] = ""
    role: RoleName = "analyst"
    password: Annotated[str, StringConstraints(max_length=256)]


class UserUpdate(Input):
    name: Annotated[str, StringConstraints(strip_whitespace=True, max_length=150)] | None = None
    role: RoleName | None = None
    is_active: bool | None = None
    new_password: Annotated[str, StringConstraints(max_length=256)] | None = None


class UserOut(Output):
    id: str
    email: str
    name: str
    role: str
    origin: str
    is_active: bool
    created_at: datetime
    last_seen_at: datetime | None


class TokenCreate(Input):
    name: Name100
    expires_in_days: int | None = Field(default=90, ge=1, le=3650)


class TokenOut(Output):
    id: str
    name: str
    hint: str
    created_at: datetime
    expires_at: datetime | None
    last_used_at: datetime | None


class TokenCreated(TokenOut):
    token: str


# --- projects ---


class ProjectIn(Input):
    title: Text200
    objective: LongText = ""


class ProjectOut(Output):
    id: str
    title: str
    objective: str
    created_by: str
    created_at: datetime
    updated_at: datetime


class AuditOut(Output):
    id: str
    project_id: str
    status: str
    stage: str
    verdict: str
    strip: list[str]
    provider_name: str
    model: str
    error: str
    created_by: str
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class AuditDetail(AuditOut):
    result: dict[str, Any] | None


class ProjectListItem(ProjectOut):
    files: int
    claims: int
    latest_audit: AuditOut | None


class ArtifactOut(Output):
    id: str
    name: str
    extension: str
    size_bytes: int
    sha256: str
    note: str
    columns: list[str]
    column_map: dict[str, str]
    recognised: dict[str, str]
    origin: str
    origin_detail: dict[str, Any]
    created_by: str
    created_at: datetime


class ArtifactText(BaseModel):
    text: str
    shortened: bool


class ColumnMap(Input):
    column_map: dict[str, str]


class ClaimIn(Input):
    statement: Statement
    check_ids: list[str] = Field(default_factory=list, max_length=20)
    source_artifact_id: str | None = None
    source_excerpt: LongText = ""


class ClaimOut(Output):
    id: str
    statement: str
    check_ids: list[str]
    detected_checks: list[str]
    source_artifact_id: str | None
    source_excerpt: str
    origin: str
    created_by: str
    created_at: datetime


class ClaimSuggestions(BaseModel):
    method: Literal["wording", "model"]
    suggestions: list[dict[str, Any]]
    rejected: int = 0


class SuggestRequest(Input):
    artifact_id: str | None = None
    provider_id: str | None = None


class AuditCreate(Input):
    provider_id: str | None = Field(
        default=None,
        description="A model connection that explains the result. Omit it to keep everything on this server.",
    )


class ProjectDetail(ProjectOut):
    artifacts: list[ArtifactOut]
    claims: list[ClaimOut]
    audits: list[AuditOut]


# --- connections ---


class ProviderIn(Input):
    name: Name100
    kind: Kind
    base_url: Annotated[str, StringConstraints(strip_whitespace=True, min_length=8, max_length=500)]
    model: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    options: dict[str, Any] = Field(default_factory=dict)
    api_key: Annotated[str, StringConstraints(strip_whitespace=True, max_length=4000)] | None = Field(
        default=None, description="Stored encrypted and never returned. Omit when updating to keep the current key."
    )
    api_key_env: Annotated[str, StringConstraints(strip_whitespace=True, max_length=120)] = ""
    is_enabled: bool = True
    is_default: bool = False


class ProviderOut(Output):
    id: str
    name: str
    kind: str
    base_url: str
    model: str
    options: dict[str, Any]
    has_key: bool
    api_key_env: str
    is_enabled: bool
    is_default: bool
    updated_at: datetime


class ProviderChoice(Output):
    """What people without the admin role see."""

    id: str
    name: str
    host: str
    model: str
    is_default: bool


class ModelList(BaseModel):
    models: list[str]


class SourceIn(Input):
    name: Name100
    description: LongText = ""
    url: Annotated[str, StringConstraints(strip_whitespace=True, min_length=8, max_length=1000)]
    options: dict[str, Any] = Field(default_factory=dict)
    credential: Annotated[str, StringConstraints(strip_whitespace=True, max_length=4000)] | None = None
    credential_env: Annotated[str, StringConstraints(strip_whitespace=True, max_length=120)] = ""


class SourceOut(Output):
    id: str
    name: str
    description: str
    host: str
    inputs: list[str]
    updated_at: datetime


class SourceAdminOut(SourceOut):
    url: str
    options: dict[str, Any]
    has_credential: bool
    credential_env: str


class SourceInputs(Input):
    inputs: dict[str, Annotated[str, StringConstraints(max_length=500)]] = Field(default_factory=dict)


class SourcePreview(BaseModel):
    kind: str
    fields: list[str]
    recognised: dict[str, str]
    records: int | None
    sample: str


class SourceImport(SourceInputs):
    source_id: str
    file_name: Annotated[str, StringConstraints(strip_whitespace=True, max_length=150)] = ""


class ActivityOut(Output):
    id: int
    at: datetime
    actor: str
    action: str
    target: str
    ip: str
    detail: dict[str, Any]
