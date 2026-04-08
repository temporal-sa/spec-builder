"""Typed models for the Codex-backed spec implementation workflow."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

SdkTarget = Literal["python", "typescript", "go", "java"]
RepoVisibility = Literal["private", "internal", "public"]
ValidationCheckStatus = Literal["passed", "failed", "skipped"]
ImplementationPhase = Literal[
    "resolving_template",
    "creating_repository",
    "preparing_workspace",
    "writing_context_files",
    "running_codex",
    "running_validation",
    "publishing_branch",
    "awaiting_review",
    "succeeded",
    "failed",
    "cancelled",
]
ImplementationStatus = Literal["succeeded", "needs_review", "failed", "cancelled"]


class StrictModel(BaseModel):
    """Shared strict Pydantic base model."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class ValidationCommand(StrictModel):
    """One named validation command resolved from template config."""

    name: str
    command: str


class ImplementationInput(StrictModel):
    """Public child workflow input built from an approved frozen spec."""

    spec_id: str
    spec_version: str
    sdk: SdkTarget
    objective: str
    acceptance_criteria: list[str] = Field(default_factory=list)
    constraints: list[str] = Field(default_factory=list)
    validation_plan: list[str] = Field(default_factory=list)
    non_goals: list[str] = Field(default_factory=list)
    implementation_notes: list[str] = Field(default_factory=list)
    markdown_spec: str
    structured_spec: dict[str, Any] = Field(default_factory=dict)
    repo_owner: str
    repo_name: str
    repo_visibility: RepoVisibility
    default_branch: str
    working_branch: str | None = None
    template_override: str | None = None
    additional_context: dict[str, str] = Field(default_factory=dict)


class TemplateSelection(StrictModel):
    """Resolved starter template configuration."""

    sdk: SdkTarget
    template_id: str
    template_repo_full_name: str
    template_repo_url: str
    template_version: str | None = None
    validation_commands: list[ValidationCommand] = Field(default_factory=list)


class RepoDescriptor(StrictModel):
    """Remote repository metadata for the generated project."""

    repo_owner: str
    repo_name: str
    repo_url: str
    clone_url: str
    default_branch: str
    working_branch: str


class CreateRepoFromTemplateInput(StrictModel):
    """Activity input for repository creation."""

    implementation: ImplementationInput
    template: TemplateSelection


class PrepareWorkspaceInput(StrictModel):
    """Activity input for preparing a local workspace."""

    implementation: ImplementationInput
    repo: RepoDescriptor
    template: TemplateSelection


class PrepareWorkspaceOutput(StrictModel):
    """Prepared workspace metadata."""

    workspace_path: str
    artifact_uris: dict[str, str] = Field(default_factory=dict)


class WriteSpecArtifactsInput(StrictModel):
    """Activity input for writing implementation context files."""

    implementation: ImplementationInput
    workspace_path: str


class WriteSpecArtifactsOutput(StrictModel):
    """Context file output metadata."""

    artifact_uris: dict[str, str] = Field(default_factory=dict)


class RunCodexInWorkspaceInput(StrictModel):
    """Activity input for invoking Codex."""

    implementation: ImplementationInput
    workspace_path: str


class CodexRunResult(StrictModel):
    """Result of one Codex execution."""

    success: bool
    summary: str
    changed_files: list[str] = Field(default_factory=list)
    commit_sha: str | None = None
    raw_logs_uri: str | None = None
    artifact_uris: dict[str, str] = Field(default_factory=dict)


class RunValidationInput(StrictModel):
    """Activity input for validation execution."""

    implementation: ImplementationInput
    workspace_path: str
    template: TemplateSelection


class ValidationResult(StrictModel):
    """Structured validation outcome."""

    passed: bool
    checks: dict[str, ValidationCheckStatus] = Field(default_factory=dict)
    summary: str
    raw_logs_uri: str | None = None
    artifact_uris: dict[str, str] = Field(default_factory=dict)


class PublishBranchInput(StrictModel):
    """Activity input for staging, committing, and pushing the implementation branch."""

    implementation: ImplementationInput
    workspace_path: str
    repo: RepoDescriptor


class PublishBranchOutput(StrictModel):
    """Publish result metadata."""

    publish_status: str
    commit_sha: str | None = None
    changed_files: list[str] = Field(default_factory=list)
    artifact_uris: dict[str, str] = Field(default_factory=dict)


class ImplementationResult(StrictModel):
    """Child workflow result returned to the parent and GUI."""

    status: ImplementationStatus
    template_id: str
    template_repo_url: str
    repo_url: str
    default_branch: str
    working_branch: str
    commit_sha: str | None = None
    changed_files: list[str] = Field(default_factory=list)
    codex_summary: str
    validation: ValidationResult
    publish_status: str
    failure_reason: str | None = None
    artifact_uris: dict[str, str] = Field(default_factory=dict)


class ImplementationWorkflowState(StrictModel):
    """Durable child workflow state."""

    spec_id: str
    phase: ImplementationPhase = "resolving_template"
    template: TemplateSelection | None = None
    repo: RepoDescriptor | None = None
    workspace_path: str | None = None
    codex_result: CodexRunResult | None = None
    validation_result: ValidationResult | None = None
    publish_status: str | None = None
    commit_sha: str | None = None
    changed_files: list[str] = Field(default_factory=list)
    artifact_uris: dict[str, str] = Field(default_factory=dict)
    failure_reason: str | None = None
    final_result: ImplementationResult | None = None


class ImplementationWorkflowStatus(StrictModel):
    """Query response used by the GUI while the child workflow is running."""

    spec_id: str
    phase: ImplementationPhase
    template_id: str | None = None
    repo_url: str | None = None
    default_branch: str | None = None
    working_branch: str | None = None
    commit_sha: str | None = None
    changed_files: list[str] = Field(default_factory=list)
    codex_summary: str | None = None
    validation: ValidationResult | None = None
    publish_status: str | None = None
    failure_reason: str | None = None
    artifact_uris: dict[str, str] = Field(default_factory=dict)
    final_status: ImplementationStatus | None = None
