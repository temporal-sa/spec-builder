"""Tests for the implementation workflow activities."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from temporalio.testing import ActivityEnvironment

from src.workflows.spec_implementation.custom_types import (
    CreateRepoFromTemplateInput,
    ImplementationInput,
    PrepareWorkspaceInput,
    PublishBranchInput,
    TemplateSelection,
    ValidationCommand,
    WriteSpecArtifactsInput,
)
from src.workflows.spec_implementation.implementation_activities import (
    CommandResult,
    create_repo_from_template,
    prepare_workspace,
    publish_branch,
    resolve_template,
    run_codex_in_workspace,
    run_validation,
    write_spec_artifacts,
)


def build_input(**overrides: object) -> ImplementationInput:
    """Return a compact implementation input fixture."""
    payload: dict[str, object] = {
        "spec_id": "spec-001",
        "spec_version": "1",
        "sdk": "python",
        "objective": "Ship a working implementation.",
        "acceptance_criteria": ["Tests pass."],
        "constraints": ["Keep workflow logic deterministic."],
        "validation_plan": ["uv run poe test"],
        "non_goals": ["No deployment automation."],
        "implementation_notes": ["Prefer existing repo conventions."],
        "markdown_spec": "# SPEC\n\nImplement the workflow.\n",
        "structured_spec": {"objective": "Ship a working implementation."},
        "repo_owner": "acme",
        "repo_name": "workflow-repo",
        "repo_visibility": "private",
        "default_branch": "main",
        "working_branch": "codex/spec-001",
        "template_override": None,
        "additional_context": {"priority": "high"},
    }
    payload.update(overrides)
    return ImplementationInput.model_validate(payload)


def build_template(**overrides: object) -> TemplateSelection:
    """Return a compact template selection fixture."""
    payload: dict[str, object] = {
        "sdk": "python",
        "template_id": "python-temporal-template",
        "template_repo_full_name": "kawofong/temporal-python-template",
        "template_repo_url": "https://github.com/kawofong/temporal-python-template",
        "template_version": "main",
        "validation_commands": [
            ValidationCommand(name="tests", command="python3 -c 'print(\"ok\")'"),
        ],
    }
    payload.update(overrides)
    return TemplateSelection.model_validate(payload)


def git(command: list[str], *, cwd: Path) -> subprocess.CompletedProcess[str]:
    """Run one git command for test setup."""
    return subprocess.run(
        ["git", *command],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )


def seed_remote_repo(tmp_path: Path, *, branch_name: str = "main") -> tuple[Path, Path]:
    """Create a bare remote plus a working repo with one pushed commit."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    remote = tmp_path / "remote.git"
    working = tmp_path / "seed"
    subprocess.run(["git", "init", "--bare", str(remote)], check=True, capture_output=True, text=True)
    subprocess.run(["git", "init", str(working)], check=True, capture_output=True, text=True)
    git(["checkout", "-b", branch_name], cwd=working)
    git(["config", "user.name", "Test User"], cwd=working)
    git(["config", "user.email", "test@example.com"], cwd=working)
    (working / "README.md").write_text("# Seed\n", encoding="utf-8")
    git(["add", "README.md"], cwd=working)
    git(["commit", "-m", "seed"], cwd=working)
    git(["remote", "add", "origin", str(remote)], cwd=working)
    git(["push", "--set-upstream", "origin", branch_name], cwd=working)
    return remote, working


class TestImplementationActivities:
    """Behavior tests for implementation activities."""

    @pytest.mark.asyncio
    async def test_resolve_template_should_return_default_sdk_mapping(self) -> None:
        activity_environment = ActivityEnvironment()
        result = await activity_environment.run(resolve_template, build_input(sdk="python"))

        assert result.template_id == "python-temporal-template"
        assert result.sdk == "python"

    @pytest.mark.asyncio
    async def test_create_repo_from_template_should_return_existing_repo_without_mutation(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        async def fake_fetch_repo(owner: str, name: str) -> dict[str, str]:
            return {
                "html_url": f"https://github.com/{owner}/{name}",
                "clone_url": f"https://github.com/{owner}/{name}.git",
            }

        monkeypatch.setattr(
            "src.workflows.spec_implementation.implementation_activities._github_fetch_repo",
            fake_fetch_repo,
        )

        activity_environment = ActivityEnvironment()
        result = await activity_environment.run(
            create_repo_from_template,
            CreateRepoFromTemplateInput(
                implementation=build_input(),
                template=build_template(),
            ),
        )

        assert result.repo_url == "https://github.com/acme/workflow-repo"
        assert result.working_branch == "codex/spec-001"

    @pytest.mark.asyncio
    async def test_write_spec_artifacts_should_materialize_context_files(self, tmp_path: Path) -> None:
        workspace = tmp_path / "workspace"
        workspace.mkdir()

        activity_environment = ActivityEnvironment()
        result = await activity_environment.run(
            write_spec_artifacts,
            WriteSpecArtifactsInput(
                implementation=build_input(),
                workspace_path=str(workspace),
            ),
        )

        assert (workspace / "SPEC.md").exists()
        assert (workspace / ".spec_builder" / "implementation_spec.json").exists()
        assert (workspace / ".spec_builder" / "CODEX_TASK.md").exists()
        assert "spec_markdown" in result.artifact_uris

    @pytest.mark.asyncio
    async def test_run_codex_in_workspace_should_capture_logs_and_changed_files(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        workspace = tmp_path / "workspace"
        workspace.mkdir()
        subprocess.run(["git", "init", str(workspace)], check=True, capture_output=True, text=True)
        subprocess.run(["git", "-C", str(workspace), "checkout", "-b", "main"], check=True, capture_output=True, text=True)
        (workspace / ".spec_builder").mkdir()
        (workspace / ".spec_builder" / "CODEX_TASK.md").write_text("Implement SPEC.md", encoding="utf-8")

        async def fake_run_command(
            command: list[str],
            *,
            cwd: Path,
            env: dict[str, str] | None = None,
            input_text: str | None = None,
            timeout_seconds: int = 0,
        ) -> CommandResult:
            _ = env, timeout_seconds
            assert command[:2] == ["codex", "exec"]
            assert input_text == "Implement SPEC.md"
            last_message_path = Path(command[command.index("--output-last-message") + 1])
            last_message_path.write_text("Codex updated the workflow files.", encoding="utf-8")
            (cwd / "README.md").write_text("# Updated\n", encoding="utf-8")
            return CommandResult(exit_code=0, stdout='{"event":"done"}\n', stderr="")

        monkeypatch.setattr(
            "src.workflows.spec_implementation.implementation_activities._run_command",
            fake_run_command,
        )

        activity_environment = ActivityEnvironment()
        result = await activity_environment.run(
            run_codex_in_workspace,
            {
                "implementation": build_input(),
                "workspace_path": str(workspace),
            },
        )

        assert result.success is True
        assert result.summary == "Codex updated the workflow files."
        assert "README.md" in result.changed_files
        assert "codex_stdout" in result.artifact_uris

    @pytest.mark.asyncio
    async def test_run_validation_should_record_pass_and_fail_checks(self, tmp_path: Path) -> None:
        workspace = tmp_path / "workspace"
        workspace.mkdir()

        activity_environment = ActivityEnvironment()
        result = await activity_environment.run(
            run_validation,
            {
                "implementation": build_input(),
                "workspace_path": str(workspace),
                "template": build_template(
                    validation_commands=[
                        ValidationCommand(name="pass", command="python3 -c 'print(\"ok\")'"),
                        ValidationCommand(name="fail", command="python3 -c 'import sys; sys.exit(1)'"),
                    ]
                ),
            },
        )

        assert result.passed is False
        assert result.checks == {"pass": "passed", "fail": "failed"}
        assert "validation_summary" in result.artifact_uris

    @pytest.mark.asyncio
    async def test_publish_branch_should_commit_dirty_tree_and_push(self, tmp_path: Path) -> None:
        remote, seed = seed_remote_repo(tmp_path)
        workspace = tmp_path / "workspace"
        subprocess.run(["git", "clone", str(remote), str(workspace)], check=True, capture_output=True, text=True)
        git(["checkout", "-b", "codex/spec-001"], cwd=workspace)
        (workspace / "feature.txt").write_text("new feature\n", encoding="utf-8")

        activity_environment = ActivityEnvironment()
        result = await activity_environment.run(
            publish_branch,
            PublishBranchInput(
                implementation=build_input(),
                workspace_path=str(workspace),
                repo={
                    "repo_owner": "acme",
                    "repo_name": "workflow-repo",
                    "repo_url": "https://github.com/acme/workflow-repo",
                    "clone_url": str(remote),
                    "default_branch": "main",
                    "working_branch": "codex/spec-001",
                },
            ),
        )

        remote_refs = git(["ls-remote", "--heads", "origin", "codex/spec-001"], cwd=workspace).stdout

        assert result.publish_status == "pushed"
        assert result.commit_sha is not None
        assert "feature.txt" in result.changed_files
        assert "codex/spec-001" in remote_refs
        _ = seed

    @pytest.mark.asyncio
    async def test_prepare_workspace_should_seed_empty_repo_from_template(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        remote = tmp_path / "remote.git"
        template_remote, _ = seed_remote_repo(tmp_path / "template-root")
        subprocess.run(["git", "init", "--bare", str(remote)], check=True, capture_output=True, text=True)
        monkeypatch.setattr(
            "src.workflows.spec_implementation.implementation_activities._github_token",
            lambda: "token",
        )

        activity_environment = ActivityEnvironment()
        result = await activity_environment.run(
            prepare_workspace,
            PrepareWorkspaceInput(
                implementation=build_input(
                    repo_owner="acme",
                    repo_name="workflow-repo",
                    default_branch="main",
                    working_branch="codex/spec-001",
                ),
                repo={
                    "repo_owner": "acme",
                    "repo_name": "workflow-repo",
                    "repo_url": "https://github.com/acme/workflow-repo",
                    "clone_url": str(remote),
                    "default_branch": "main",
                    "working_branch": "codex/spec-001",
                },
                template=build_template(template_repo_url=str(template_remote).removesuffix(".git")),
            ),
        )

        workspace_path = Path(result.workspace_path)
        assert (workspace_path / "README.md").exists()
        assert git(["branch", "--show-current"], cwd=workspace_path).stdout.strip() == "codex/spec-001"
