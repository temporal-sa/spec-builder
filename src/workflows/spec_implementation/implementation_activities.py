"""Activities for the Codex-backed implementation workflow."""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import TypeVar
from urllib.parse import quote, urlparse

import aiohttp
from temporalio import activity

from src.workflows.spec_implementation.config import resolve_template_selection
from src.workflows.spec_implementation.custom_types import (
    CodexRunResult,
    CreateRepoFromTemplateInput,
    ImplementationInput,
    PrepareWorkspaceInput,
    PrepareWorkspaceOutput,
    PublishBranchInput,
    PublishBranchOutput,
    RepoDescriptor,
    RunCodexInWorkspaceInput,
    RunValidationInput,
    StrictModel,
    TemplateSelection,
    ValidationResult,
    ValidationCheckStatus,
    WriteSpecArtifactsInput,
    WriteSpecArtifactsOutput,
)

RUNTIME_ROOT = Path(".spec_builder_runtime/implementation")
DEFAULT_GITHUB_API_URL = "https://api.github.com"
DEFAULT_GITHUB_WEB_URL = "https://github.com"
DEFAULT_COMMAND_TIMEOUT_SECONDS = 30 * 60
COMMIT_AUTHOR_NAME = "Codex Workflow"
COMMIT_AUTHOR_EMAIL = "codex-workflow@example.com"
ModelT = TypeVar("ModelT", bound=StrictModel)


@dataclass(slots=True)
class CommandResult:
    """Subprocess output container."""

    exit_code: int
    stdout: str
    stderr: str


def _runtime_dir(spec_id: str) -> Path:
    path = (RUNTIME_ROOT / _slug(spec_id)).resolve()
    path.mkdir(parents=True, exist_ok=True)
    return path


def _stage_dir(spec_id: str, name: str) -> Path:
    path = (_runtime_dir(spec_id) / name).resolve()
    path.mkdir(parents=True, exist_ok=True)
    return path


def _slug(value: str) -> str:
    normalized = re.sub(r"[^a-zA-Z0-9]+", "-", value).strip("-").lower()
    return normalized or "implementation"


def _uri_for_path(path: Path) -> str:
    return path.resolve().as_uri()


def _json_write(path: Path, payload: object) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        if hasattr(payload, "model_dump"):
            json.dump(payload.model_dump(mode="json", by_alias=True), handle, indent=2)
        else:
            json.dump(payload, handle, indent=2)
    return _uri_for_path(path)


def _text_write(path: Path, text: str) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return _uri_for_path(path)


def _dedupe_strings(values: list[str]) -> list[str]:
    deduped: list[str] = []
    seen: set[str] = set()
    for value in values:
        if value and value not in seen:
            seen.add(value)
            deduped.append(value)
    return deduped


def _normalize_input(value: ModelT | dict[str, object], model_type: type[ModelT]) -> ModelT:
    if isinstance(value, model_type):
        return value
    return model_type.model_validate(value)


def _github_token() -> str:
    token = os.getenv("GITHUB_TOKEN") or os.getenv("GH_TOKEN")
    if token:
        return token
    message = "GITHUB_TOKEN or GH_TOKEN must be set for implementation workflow activities."
    raise RuntimeError(message)


def _github_api_url() -> str:
    return os.getenv("GITHUB_API_URL", DEFAULT_GITHUB_API_URL).rstrip("/")


def _github_web_url() -> str:
    return os.getenv("GITHUB_WEB_URL", DEFAULT_GITHUB_WEB_URL).rstrip("/")


def _auth_clone_url(clone_url: str, token: str) -> str:
    parsed = urlparse(clone_url)
    if parsed.scheme != "https":
        return clone_url
    return f"https://x-access-token:{quote(token, safe='')}@{parsed.netloc}{parsed.path}"


def _working_branch(input: ImplementationInput) -> str:
    if input.working_branch:
        return input.working_branch
    return f"codex/{_slug(input.spec_id)}-v{_slug(input.spec_version)}"


def _repo_payload(name: str, visibility: str) -> dict[str, object]:
    payload: dict[str, object] = {
        "name": name,
        "private": visibility != "public",
        "auto_init": False,
    }
    if visibility == "internal":
        payload["visibility"] = "internal"
    return payload


async def _run_command(
    command: list[str],
    *,
    cwd: Path,
    env: dict[str, str] | None = None,
    input_text: str | None = None,
    timeout_seconds: int = DEFAULT_COMMAND_TIMEOUT_SECONDS,
) -> CommandResult:
    merged_env = os.environ.copy()
    if env:
        merged_env.update(env)
    process = await asyncio.create_subprocess_exec(
        *command,
        cwd=str(cwd),
        env=merged_env,
        stdin=asyncio.subprocess.PIPE if input_text is not None else None,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(
            process.communicate(input_text.encode("utf-8") if input_text is not None else None),
            timeout=timeout_seconds,
        )
    except TimeoutError as exc:
        process.kill()
        await process.communicate()
        message = f"Command timed out after {timeout_seconds} seconds: {' '.join(command)}"
        raise RuntimeError(message) from exc
    return CommandResult(
        exit_code=process.returncode,
        stdout=stdout.decode("utf-8", errors="replace"),
        stderr=stderr.decode("utf-8", errors="replace"),
    )


async def _run_shell_command(
    command: str,
    *,
    cwd: Path,
    env: dict[str, str] | None = None,
    timeout_seconds: int = DEFAULT_COMMAND_TIMEOUT_SECONDS,
) -> CommandResult:
    return await _run_command(
        ["/bin/zsh", "-lc", command],
        cwd=cwd,
        env=env,
        timeout_seconds=timeout_seconds,
    )


def _git_env() -> dict[str, str]:
    return {
        "GIT_AUTHOR_NAME": COMMIT_AUTHOR_NAME,
        "GIT_AUTHOR_EMAIL": COMMIT_AUTHOR_EMAIL,
        "GIT_COMMITTER_NAME": COMMIT_AUTHOR_NAME,
        "GIT_COMMITTER_EMAIL": COMMIT_AUTHOR_EMAIL,
    }


async def _git(command: list[str], *, cwd: Path, env: dict[str, str] | None = None) -> CommandResult:
    git_command = ["git", *command]
    result = await _run_command(git_command, cwd=cwd, env=env)
    if result.exit_code != 0:
        message = result.stderr.strip() or result.stdout.strip() or "Git command failed."
        raise RuntimeError(f"{' '.join(git_command)}: {message}")
    return result


async def _git_allow_failure(command: list[str], *, cwd: Path) -> CommandResult:
    return await _run_command(["git", *command], cwd=cwd)


async def _git_current_head(cwd: Path) -> str | None:
    result = await _git_allow_failure(["rev-parse", "HEAD"], cwd=cwd)
    if result.exit_code != 0:
        return None
    return result.stdout.strip() or None


async def _git_has_head(cwd: Path) -> bool:
    return await _git_current_head(cwd) is not None


async def _git_changed_files(cwd: Path) -> list[str]:
    process = await asyncio.create_subprocess_exec(
        "git",
        "status",
        "--short",
        cwd=str(cwd),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await process.communicate()
    if process.returncode != 0:
        message = stderr.decode("utf-8", errors="replace").strip() or "git status --short failed."
        raise RuntimeError(message)
    changed: list[str] = []
    for line in stdout.decode("utf-8", errors="replace").splitlines():
        if not line:
            continue
        parts = line.split(maxsplit=1)
        if len(parts) == 2:
            changed.append(parts[1].strip())
    return _dedupe_strings(changed)


async def _git_remote_branch_exists(cwd: Path, branch_name: str) -> bool:
    result = await _git_allow_failure(["ls-remote", "--heads", "origin", branch_name], cwd=cwd)
    return result.exit_code == 0 and bool(result.stdout.strip())


async def _github_request(
    method: str,
    path: str,
    *,
    payload: dict[str, object] | None = None,
    expected_statuses: set[int] | None = None,
) -> dict[str, object] | None:
    token = _github_token()
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    url = f"{_github_api_url()}{path}"
    async with aiohttp.ClientSession(headers=headers) as session:
        async with session.request(method, url, json=payload) as response:
            if expected_statuses is None:
                expected_statuses = {200}
            if response.status not in expected_statuses:
                body = await response.text()
                raise RuntimeError(
                    f"GitHub API {method} {path} failed with {response.status}: {body}"
                )
            if response.status == 204:
                return None
            return await response.json()


async def _github_fetch_repo(owner: str, name: str) -> dict[str, object] | None:
    token = _github_token()
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    url = f"{_github_api_url()}/repos/{owner}/{name}"
    async with aiohttp.ClientSession(headers=headers) as session:
        async with session.get(url) as response:
            if response.status == 404:
                return None
            if response.status != 200:
                body = await response.text()
                raise RuntimeError(f"GitHub API GET /repos/{owner}/{name} failed: {body}")
            return await response.json()


async def _github_owner_type(owner: str) -> str:
    payload = await _github_request("GET", f"/users/{owner}", expected_statuses={200})
    owner_type = str(payload["type"]).lower()
    return owner_type


async def _create_empty_repo(owner: str, name: str, visibility: str) -> dict[str, object]:
    owner_type = await _github_owner_type(owner)
    payload = _repo_payload(name, visibility)
    if owner_type == "organization":
        return await _github_request(
            "POST",
            f"/orgs/{owner}/repos",
            payload=payload,
            expected_statuses={201},
        ) or {}
    created = await _github_request(
        "POST",
        "/user/repos",
        payload=payload,
        expected_statuses={201},
    ) or {}
    if str(created.get("owner", {}).get("login", "")).lower() != owner.lower():
        message = (
            f"Repository was created under '{created.get('owner', {}).get('login')}', "
            f"but '{owner}' was requested."
        )
        raise RuntimeError(message)
    return created


async def _try_generate_repo_from_template(
    template: TemplateSelection,
    implementation: ImplementationInput,
) -> dict[str, object] | None:
    template_owner, template_name = template.template_repo_full_name.split("/", maxsplit=1)
    payload = {
        "owner": implementation.repo_owner,
        "name": implementation.repo_name,
        "include_all_branches": False,
        "private": implementation.repo_visibility != "public",
    }
    if implementation.repo_visibility == "internal":
        payload["visibility"] = "internal"
    token = _github_token()
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    url = f"{_github_api_url()}/repos/{template_owner}/{template_name}/generate"
    async with aiohttp.ClientSession(headers=headers) as session:
        async with session.post(url, json=payload) as response:
            if response.status in {201, 202}:
                return await response.json()
            if response.status in {404, 422}:
                return None
            body = await response.text()
            raise RuntimeError(
                f"GitHub template generation failed with {response.status}: {body}"
            )


def _repo_descriptor_from_payload(
    payload: dict[str, object],
    implementation: ImplementationInput,
) -> RepoDescriptor:
    repo_url = str(payload.get("html_url") or f"{_github_web_url()}/{implementation.repo_owner}/{implementation.repo_name}")
    clone_url = str(payload.get("clone_url") or f"{repo_url}.git")
    return RepoDescriptor(
        repo_owner=implementation.repo_owner,
        repo_name=implementation.repo_name,
        repo_url=repo_url,
        clone_url=clone_url,
        default_branch=implementation.default_branch,
        working_branch=_working_branch(implementation),
    )


def _render_spec_markdown(implementation: ImplementationInput) -> str:
    return implementation.markdown_spec.strip() + "\n"


def _render_implementation_task(implementation: ImplementationInput) -> str:
    additional_context = "\n".join(
        f"- {key}: {value}" for key, value in sorted(implementation.additional_context.items())
    ) or "- none"
    return f"""
Implement the approved solution in the current repository.

Rules:
- Use `SPEC.md` as the primary source of truth.
- Use `implementation_spec.json` for machine-readable details.
- Keep the repository structure coherent with the starter template.
- Do not create commits or push changes; the workflow will handle publishing.
- Run straightforward local verification when it helps you complete the task.
- End with a concise summary of the changes and any remaining risks.

Spec id: {implementation.spec_id}
Spec version: {implementation.spec_version}
SDK target: {implementation.sdk}

Additional context:
{additional_context}
""".strip()


@activity.defn
async def resolve_template(input: ImplementationInput) -> TemplateSelection:
    """Resolve the starter template for the approved implementation spec."""
    input = _normalize_input(input, ImplementationInput)
    activity.logger.info("Resolving template for spec %s", input.spec_id)
    return resolve_template_selection(input.sdk, input.template_override)


@activity.defn
async def create_repo_from_template(
    input: CreateRepoFromTemplateInput,
) -> RepoDescriptor:
    """Create or reconcile the target GitHub repository."""
    input = _normalize_input(input, CreateRepoFromTemplateInput)
    activity.logger.info(
        "Creating or reconciling repo %s/%s for spec %s",
        input.implementation.repo_owner,
        input.implementation.repo_name,
        input.implementation.spec_id,
    )
    existing = await _github_fetch_repo(
        input.implementation.repo_owner,
        input.implementation.repo_name,
    )
    if existing is not None:
        return _repo_descriptor_from_payload(existing, input.implementation)

    generated = await _try_generate_repo_from_template(input.template, input.implementation)
    if generated is not None:
        return _repo_descriptor_from_payload(generated, input.implementation)

    created = await _create_empty_repo(
        input.implementation.repo_owner,
        input.implementation.repo_name,
        input.implementation.repo_visibility,
    )
    return _repo_descriptor_from_payload(created, input.implementation)


@activity.defn
async def prepare_workspace(input: PrepareWorkspaceInput) -> PrepareWorkspaceOutput:
    """Clone or refresh the target repo and prepare the working branch."""
    input = _normalize_input(input, PrepareWorkspaceInput)
    activity.logger.info("Preparing workspace for spec %s", input.implementation.spec_id)
    workspace_root = _stage_dir(input.implementation.spec_id, "workspace")
    workspace_path = workspace_root / _slug(input.repo.repo_name)
    token = _github_token()
    auth_repo_url = _auth_clone_url(input.repo.clone_url, token)
    auth_template_url = _auth_clone_url(f"{input.template.template_repo_url}.git", token)

    if workspace_path.exists():
        shutil.rmtree(workspace_path)

    clone_result = await _run_command(
        ["git", "clone", auth_repo_url, str(workspace_path)],
        cwd=workspace_root,
    )
    if clone_result.exit_code != 0:
        message = clone_result.stderr.strip() or clone_result.stdout.strip()
        raise RuntimeError(f"Unable to clone target repository: {message}")

    if not await _git_has_head(workspace_path):
        shutil.rmtree(workspace_path)
        template_clone = await _run_command(
            ["git", "clone", auth_template_url, str(workspace_path)],
            cwd=workspace_root,
        )
        if template_clone.exit_code != 0:
            message = template_clone.stderr.strip() or template_clone.stdout.strip()
            raise RuntimeError(f"Unable to clone template repository: {message}")
        await _git(["remote", "set-url", "origin", auth_repo_url], cwd=workspace_path)
        await _git(["checkout", "-B", input.repo.default_branch], cwd=workspace_path)
        await _git(["push", "--set-upstream", "origin", f"HEAD:{input.repo.default_branch}"], cwd=workspace_path)
    else:
        await _git(["remote", "set-url", "origin", auth_repo_url], cwd=workspace_path)
        await _git(["fetch", "--all", "--prune"], cwd=workspace_path)
        if await _git_remote_branch_exists(workspace_path, input.repo.default_branch):
            await _git(["checkout", input.repo.default_branch], cwd=workspace_path)
            await _git(["pull", "--ff-only", "origin", input.repo.default_branch], cwd=workspace_path)

    if input.repo.working_branch == input.repo.default_branch:
        await _git(["checkout", input.repo.default_branch], cwd=workspace_path)
    else:
        await _git(["checkout", "-B", input.repo.working_branch, input.repo.default_branch], cwd=workspace_path)

    manifest_uri = _json_write(
        workspace_root / "workspace-manifest.json",
        {
            "workspace_path": str(workspace_path),
            "repo_url": input.repo.repo_url,
            "default_branch": input.repo.default_branch,
            "working_branch": input.repo.working_branch,
        },
    )
    return PrepareWorkspaceOutput(
        workspace_path=str(workspace_path),
        artifact_uris={"workspace_manifest": manifest_uri},
    )


@activity.defn
async def write_spec_artifacts(input: WriteSpecArtifactsInput) -> WriteSpecArtifactsOutput:
    """Write human- and machine-readable spec context into the workspace."""
    input = _normalize_input(input, WriteSpecArtifactsInput)
    activity.logger.info("Writing spec artifacts for spec %s", input.implementation.spec_id)
    workspace = Path(input.workspace_path).expanduser().resolve()
    codex_dir = workspace / ".spec_builder"
    codex_dir.mkdir(parents=True, exist_ok=True)

    spec_uri = _text_write(workspace / "SPEC.md", _render_spec_markdown(input.implementation))
    spec_json_uri = _json_write(codex_dir / "implementation_spec.json", input.implementation)
    task_uri = _text_write(codex_dir / "CODEX_TASK.md", _render_implementation_task(input.implementation))
    return WriteSpecArtifactsOutput(
        artifact_uris={
            "spec_markdown": spec_uri,
            "implementation_spec_json": spec_json_uri,
            "codex_task_markdown": task_uri,
        }
    )


@activity.defn
async def run_codex_in_workspace(input: RunCodexInWorkspaceInput) -> CodexRunResult:
    """Invoke Codex in the prepared workspace."""
    input = _normalize_input(input, RunCodexInWorkspaceInput)
    activity.logger.info("Running Codex for spec %s", input.implementation.spec_id)
    workspace = Path(input.workspace_path).expanduser().resolve()
    logs_dir = _stage_dir(input.implementation.spec_id, "codex")
    stdout_path = logs_dir / "codex.jsonl"
    stderr_path = logs_dir / "codex.stderr.log"
    last_message_path = logs_dir / "codex.last-message.txt"
    prompt_path = workspace / ".spec_builder" / "CODEX_TASK.md"
    prompt_text = prompt_path.read_text(encoding="utf-8")

    result = await _run_command(
        [
            "codex",
            "exec",
            "--full-auto",
            "-C",
            str(workspace),
            "--json",
            "--output-last-message",
            str(last_message_path),
            "-",
        ],
        cwd=workspace,
        input_text=prompt_text,
    )

    stdout_path.write_text(result.stdout, encoding="utf-8")
    stderr_path.write_text(result.stderr, encoding="utf-8")
    changed_files = await _git_changed_files(workspace)
    summary = (
        last_message_path.read_text(encoding="utf-8").strip()
        if last_message_path.exists()
        else ""
    )
    if not summary:
        summary = (
            result.stderr.strip().splitlines()[-1]
            if result.stderr.strip()
            else "Codex execution finished without a final summary."
        )

    return CodexRunResult(
        success=result.exit_code == 0,
        summary=summary,
        changed_files=changed_files,
        raw_logs_uri=_uri_for_path(stdout_path),
        artifact_uris={
            "codex_stdout": _uri_for_path(stdout_path),
            "codex_stderr": _uri_for_path(stderr_path),
            "codex_last_message": _uri_for_path(last_message_path),
        },
    )


@activity.defn
async def run_validation(input: RunValidationInput) -> ValidationResult:
    """Execute the configured validation commands inside the workspace."""
    input = _normalize_input(input, RunValidationInput)
    activity.logger.info("Running validation for spec %s", input.implementation.spec_id)
    workspace = Path(input.workspace_path).expanduser().resolve()
    validation_dir = _stage_dir(input.implementation.spec_id, "validation")
    checks: dict[str, ValidationCheckStatus] = {}
    log_uris: dict[str, str] = {}

    if not input.template.validation_commands:
        summary = "No validation commands are configured for this template."
        summary_uri = _text_write(validation_dir / "summary.log", summary)
        return ValidationResult(
            passed=True,
            checks={},
            summary=summary,
            raw_logs_uri=summary_uri,
            artifact_uris={"validation_summary": summary_uri},
        )

    for validation_command in input.template.validation_commands:
        result = await _run_shell_command(validation_command.command, cwd=workspace)
        status: ValidationCheckStatus = "passed" if result.exit_code == 0 else "failed"
        checks[validation_command.name] = status
        log_uri = _text_write(
            validation_dir / f"{_slug(validation_command.name)}.log",
            f"$ {validation_command.command}\n\nSTDOUT:\n{result.stdout}\n\nSTDERR:\n{result.stderr}",
        )
        log_uris[f"validation_{_slug(validation_command.name)}"] = log_uri

    passed = all(status != "failed" for status in checks.values())
    summary_lines = [
        "Validation passed." if passed else "Validation failed.",
        *[f"- {name}: {status}" for name, status in checks.items()],
    ]
    summary = "\n".join(summary_lines)
    summary_uri = _text_write(validation_dir / "summary.log", summary)
    log_uris["validation_summary"] = summary_uri
    return ValidationResult(
        passed=passed,
        checks=checks,
        summary=summary,
        raw_logs_uri=summary_uri,
        artifact_uris=log_uris,
    )


@activity.defn
async def publish_branch(input: PublishBranchInput) -> PublishBranchOutput:
    """Commit any generated changes and push the implementation branch."""
    input = _normalize_input(input, PublishBranchInput)
    activity.logger.info("Publishing implementation branch for spec %s", input.implementation.spec_id)
    workspace = Path(input.workspace_path).expanduser().resolve()
    publish_dir = _stage_dir(input.implementation.spec_id, "publish")
    changed_files = await _git_changed_files(workspace)
    current_head = await _git_current_head(workspace)

    if changed_files:
        await _git(["add", "-A"], cwd=workspace)
        commit_message = f"Implement {input.implementation.spec_id} with Codex"
        await _git(["commit", "-m", commit_message], cwd=workspace, env=_git_env())
        current_head = await _git_current_head(workspace)
        publish_status = "pushed"
    else:
        publish_status = "pushed_without_new_commit"

    push_result = await _run_command(
        ["git", "push", "--set-upstream", "origin", f"HEAD:{input.repo.working_branch}"],
        cwd=workspace,
    )
    stdout_uri = _text_write(publish_dir / "push.stdout.log", push_result.stdout)
    stderr_uri = _text_write(publish_dir / "push.stderr.log", push_result.stderr)
    if push_result.exit_code != 0:
        message = push_result.stderr.strip() or push_result.stdout.strip() or "Push failed."
        raise RuntimeError(message)

    return PublishBranchOutput(
        publish_status=publish_status,
        commit_sha=current_head,
        changed_files=changed_files,
        artifact_uris={
            "publish_stdout": stdout_uri,
            "publish_stderr": stderr_uri,
        },
    )


SPEC_IMPLEMENTATION_ACTIVITIES = [
    resolve_template,
    create_repo_from_template,
    prepare_workspace,
    write_spec_artifacts,
    run_codex_in_workspace,
    run_validation,
    publish_branch,
]
