"""Workflow tests for the implementation child workflow."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from contextlib import asynccontextmanager

import pytest
from temporalio import activity
from temporalio.client import Client
from temporalio.worker import Worker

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
    TemplateSelection,
    ValidationCommand,
    ValidationResult,
    WriteSpecArtifactsInput,
    WriteSpecArtifactsOutput,
)
from src.workflows.spec_implementation.implementation_workflow import (
    ImplementSpecWithCodexWorkflow,
)


def build_input() -> ImplementationInput:
    """Return a compact child workflow input."""
    return ImplementationInput(
        spec_id="spec-001",
        spec_version="2",
        sdk="python",
        objective="Ship the generated repo.",
        acceptance_criteria=["Tests pass."],
        constraints=["Do not add custom agent loops."],
        validation_plan=["uv run poe test"],
        non_goals=["No deployment."],
        implementation_notes=["Follow template conventions."],
        markdown_spec="# SPEC\n\nImplement the workflow.\n",
        structured_spec={"objective": "Ship the generated repo."},
        repo_owner="acme",
        repo_name="workflow-repo",
        repo_visibility="private",
        default_branch="main",
        working_branch="codex/spec-001",
        additional_context={},
    )


def build_template() -> TemplateSelection:
    """Return a compact template selection."""
    return TemplateSelection(
        sdk="python",
        template_id="python-template",
        template_repo_full_name="acme/python-template",
        template_repo_url="https://github.com/acme/python-template",
        template_version="main",
        validation_commands=[ValidationCommand(name="tests", command="uv run poe test")],
    )


def build_repo() -> RepoDescriptor:
    """Return a compact repo descriptor."""
    return RepoDescriptor(
        repo_owner="acme",
        repo_name="workflow-repo",
        repo_url="https://github.com/acme/workflow-repo",
        clone_url="https://github.com/acme/workflow-repo.git",
        default_branch="main",
        working_branch="codex/spec-001",
    )


def build_mock_activities(scenario: str) -> tuple[list[Callable[..., object]], dict[str, int]]:
    """Build mocked child workflow activities for one scenario."""
    counters = {
        "resolve_template": 0,
        "create_repo_from_template": 0,
        "prepare_workspace": 0,
        "write_spec_artifacts": 0,
        "run_codex_in_workspace": 0,
        "run_validation": 0,
        "publish_branch": 0,
    }

    @activity.defn(name="resolve_template")
    async def resolve_template(input: ImplementationInput) -> TemplateSelection:
        counters["resolve_template"] += 1
        assert input.spec_id == "spec-001"
        return build_template()

    @activity.defn(name="create_repo_from_template")
    async def create_repo_from_template(_input: CreateRepoFromTemplateInput) -> RepoDescriptor:
        counters["create_repo_from_template"] += 1
        return build_repo()

    @activity.defn(name="prepare_workspace")
    async def prepare_workspace(_input: PrepareWorkspaceInput) -> PrepareWorkspaceOutput:
        counters["prepare_workspace"] += 1
        return PrepareWorkspaceOutput(
            workspace_path="/tmp/workspace",
            artifact_uris={"workspace_manifest": "file:///tmp/workspace-manifest.json"},
        )

    @activity.defn(name="write_spec_artifacts")
    async def write_spec_artifacts(_input: WriteSpecArtifactsInput) -> WriteSpecArtifactsOutput:
        counters["write_spec_artifacts"] += 1
        return WriteSpecArtifactsOutput(
            artifact_uris={"spec_markdown": "file:///tmp/SPEC.md"},
        )

    @activity.defn(name="run_codex_in_workspace")
    async def run_codex_in_workspace(_input: RunCodexInWorkspaceInput) -> CodexRunResult:
        counters["run_codex_in_workspace"] += 1
        if scenario == "codex_failure":
            return CodexRunResult(
                success=False,
                summary="Codex transport failed.",
                changed_files=[],
                artifact_uris={"codex_stdout": "file:///tmp/codex.jsonl"},
            )
        return CodexRunResult(
            success=True,
            summary="Codex updated the repository.",
            changed_files=["README.md", "worker.py"],
            artifact_uris={"codex_stdout": "file:///tmp/codex.jsonl"},
        )

    @activity.defn(name="run_validation")
    async def run_validation(_input: RunValidationInput) -> ValidationResult:
        counters["run_validation"] += 1
        if scenario == "validation_failure":
            return ValidationResult(
                passed=False,
                checks={"tests": "failed"},
                summary="Validation failed.",
                artifact_uris={"validation_summary": "file:///tmp/validation.log"},
            )
        return ValidationResult(
            passed=True,
            checks={"tests": "passed"},
            summary="Validation passed.",
            artifact_uris={"validation_summary": "file:///tmp/validation.log"},
        )

    @activity.defn(name="publish_branch")
    async def publish_branch(_input: PublishBranchInput) -> PublishBranchOutput:
        counters["publish_branch"] += 1
        if scenario == "publish_failure":
            raise RuntimeError("Push failed")
        return PublishBranchOutput(
            publish_status="pushed",
            commit_sha="abc123",
            changed_files=["README.md", "worker.py"],
            artifact_uris={"publish_stdout": "file:///tmp/publish.log"},
        )

    return [
        resolve_template,
        create_repo_from_template,
        prepare_workspace,
        write_spec_artifacts,
        run_codex_in_workspace,
        run_validation,
        publish_branch,
    ], counters


class TestImplementSpecWithCodexWorkflow:
    """Behavior tests for the child implementation workflow."""

    @pytest.fixture
    def task_queue(self) -> str:
        return f"implementation-test-{uuid.uuid4()}"

    @asynccontextmanager
    async def run_scenario(
        self,
        client: Client,
        task_queue: str,
        scenario: str,
    ):
        activities, counters = build_mock_activities(scenario)
        async with Worker(
            client,
            task_queue=task_queue,
            workflows=[ImplementSpecWithCodexWorkflow],
            activities=activities,
        ):
            handle = await client.start_workflow(
                ImplementSpecWithCodexWorkflow.run,
                build_input(),
                id=f"implementation-{uuid.uuid4()}",
                task_queue=task_queue,
            )
            yield counters, handle

    @pytest.mark.asyncio
    async def test_should_complete_happy_path(self, client: Client, task_queue: str) -> None:
        async with self.run_scenario(client, task_queue, "happy_path") as (counters, handle):
            result = await handle.result()

            assert result.status == "succeeded"
            assert result.publish_status == "pushed"
            assert result.commit_sha == "abc123"
            assert counters["publish_branch"] == 1

    @pytest.mark.asyncio
    async def test_should_return_needs_review_when_validation_fails(
        self,
        client: Client,
        task_queue: str,
    ) -> None:
        async with self.run_scenario(client, task_queue, "validation_failure") as (counters, handle):
            result = await handle.result()

            assert result.status == "needs_review"
            assert result.validation.passed is False
            assert result.publish_status == "pushed"
            assert counters["publish_branch"] == 1

    @pytest.mark.asyncio
    async def test_should_fail_when_codex_execution_fails(
        self,
        client: Client,
        task_queue: str,
    ) -> None:
        async with self.run_scenario(client, task_queue, "codex_failure") as (counters, handle):
            result = await handle.result()

            assert result.status == "failed"
            assert result.publish_status == "not_published"
            assert result.failure_reason == "Codex transport failed."
            assert counters["run_validation"] == 0
            assert counters["publish_branch"] == 0

    @pytest.mark.asyncio
    async def test_should_fail_when_publish_errors(
        self,
        client: Client,
        task_queue: str,
    ) -> None:
        async with self.run_scenario(client, task_queue, "publish_failure") as (_counters, handle):
            result = await handle.result()

            assert result.status == "failed"
            assert result.publish_status == "not_published"
            assert result.failure_reason == "Push failed"
