"""Child workflow that turns an approved spec into a GitHub-backed implementation run."""

from __future__ import annotations

from datetime import timedelta

from temporalio import workflow

with workflow.unsafe.imports_passed_through():
    from src.workflows.spec_implementation.custom_types import (
        CodexRunResult,
        CreateRepoFromTemplateInput,
        ImplementationInput,
        ImplementationResult,
        ImplementationStatus,
        ImplementationWorkflowState,
        ImplementationWorkflowStatus,
        PrepareWorkspaceInput,
        PublishBranchInput,
        RepoDescriptor,
        RunCodexInWorkspaceInput,
        RunValidationInput,
        TemplateSelection,
        ValidationResult,
        WriteSpecArtifactsInput,
    )
    from src.workflows.spec_implementation.implementation_activities import (
        create_repo_from_template,
        prepare_workspace,
        publish_branch,
        resolve_template,
        run_codex_in_workspace,
        run_validation,
        write_spec_artifacts,
    )


SHORT_TIMEOUT = timedelta(minutes=5)
MEDIUM_TIMEOUT = timedelta(minutes=15)
LONG_TIMEOUT = timedelta(minutes=60)


@workflow.defn
class ImplementSpecWithCodexWorkflow:
    """Execute the fixed implementation workflow against a target repository."""

    def __init__(self) -> None:
        self.state: ImplementationWorkflowState | None = None

    def _ensure_state(self) -> ImplementationWorkflowState:
        if self.state is None:
            raise RuntimeError("Implementation workflow state has not been initialized.")
        return self.state

    def _validation_fallback(self, summary: str) -> ValidationResult:
        return ValidationResult(
            passed=False,
            checks={},
            summary=summary,
        )

    def _status(self) -> ImplementationWorkflowStatus:
        state = self._ensure_state()
        return ImplementationWorkflowStatus(
            spec_id=state.spec_id,
            phase=state.phase,
            template_id=state.template.template_id if state.template else None,
            repo_url=state.repo.repo_url if state.repo else None,
            default_branch=state.repo.default_branch if state.repo else None,
            working_branch=state.repo.working_branch if state.repo else None,
            commit_sha=state.commit_sha,
            changed_files=state.changed_files,
            codex_summary=state.codex_result.summary if state.codex_result else None,
            validation=state.validation_result,
            publish_status=state.publish_status,
            failure_reason=state.failure_reason,
            artifact_uris=state.artifact_uris,
            final_status=state.final_result.status if state.final_result else None,
        )

    def _finalize_result(
        self,
        *,
        input: ImplementationInput,
        status: ImplementationStatus,
        validation_result: ValidationResult,
        failure_reason: str | None = None,
    ) -> ImplementationResult:
        state = self._ensure_state()
        template_id = state.template.template_id if state.template else input.template_override or input.sdk
        template_repo_url = state.template.template_repo_url if state.template else ""
        repo_url = (
            state.repo.repo_url
            if state.repo
            else f"https://github.com/{input.repo_owner}/{input.repo_name}"
        )
        default_branch = state.repo.default_branch if state.repo else input.default_branch
        working_branch = state.repo.working_branch if state.repo else (input.working_branch or input.default_branch)
        codex_summary = state.codex_result.summary if state.codex_result else "Codex did not run."
        result = ImplementationResult(
            status=status,
            template_id=template_id,
            template_repo_url=template_repo_url,
            repo_url=repo_url,
            default_branch=default_branch,
            working_branch=working_branch,
            commit_sha=state.commit_sha,
            changed_files=state.changed_files,
            codex_summary=codex_summary,
            validation=validation_result,
            publish_status=state.publish_status or "not_published",
            failure_reason=failure_reason,
            artifact_uris=state.artifact_uris,
        )
        state.final_result = result
        if status == "succeeded":
            state.phase = "succeeded"
        elif status == "needs_review":
            state.phase = "awaiting_review"
        elif status == "cancelled":
            state.phase = "cancelled"
        else:
            state.phase = "failed"
        return result

    @workflow.query
    def get_status(self) -> ImplementationWorkflowStatus:
        """Return the live child workflow status used by the GUI."""
        return self._status()

    @workflow.run
    async def run(self, input: ImplementationInput) -> ImplementationResult:
        """Execute the end-to-end implementation flow."""
        self.state = ImplementationWorkflowState(spec_id=input.spec_id)
        try:
            self.state.phase = "resolving_template"
            self.state.template = await workflow.execute_activity(
                resolve_template,
                input,
                start_to_close_timeout=SHORT_TIMEOUT,
            )

            self.state.phase = "creating_repository"
            self.state.repo = await workflow.execute_activity(
                create_repo_from_template,
                CreateRepoFromTemplateInput(
                    implementation=input,
                    template=self.state.template,
                ),
                start_to_close_timeout=SHORT_TIMEOUT,
            )

            self.state.phase = "preparing_workspace"
            workspace_output = await workflow.execute_activity(
                prepare_workspace,
                PrepareWorkspaceInput(
                    implementation=input,
                    repo=self.state.repo,
                    template=self.state.template,
                ),
                start_to_close_timeout=MEDIUM_TIMEOUT,
            )
            self.state.workspace_path = workspace_output.workspace_path
            self.state.artifact_uris.update(workspace_output.artifact_uris)

            self.state.phase = "writing_context_files"
            context_output = await workflow.execute_activity(
                write_spec_artifacts,
                WriteSpecArtifactsInput(
                    implementation=input,
                    workspace_path=self.state.workspace_path,
                ),
                start_to_close_timeout=SHORT_TIMEOUT,
            )
            self.state.artifact_uris.update(context_output.artifact_uris)

            self.state.phase = "running_codex"
            self.state.codex_result = await workflow.execute_activity(
                run_codex_in_workspace,
                RunCodexInWorkspaceInput(
                    implementation=input,
                    workspace_path=self.state.workspace_path,
                ),
                start_to_close_timeout=LONG_TIMEOUT,
            )
            self.state.changed_files = self.state.codex_result.changed_files
            self.state.artifact_uris.update(self.state.codex_result.artifact_uris)
            if not self.state.codex_result.success:
                self.state.failure_reason = self.state.codex_result.summary
                return self._finalize_result(
                    input=input,
                    status="failed",
                    validation_result=self._validation_fallback(
                        "Validation did not run because Codex execution failed."
                    ),
                    failure_reason=self.state.failure_reason,
                )

            self.state.phase = "running_validation"
            self.state.validation_result = await workflow.execute_activity(
                run_validation,
                RunValidationInput(
                    implementation=input,
                    workspace_path=self.state.workspace_path,
                    template=self.state.template,
                ),
                start_to_close_timeout=MEDIUM_TIMEOUT,
            )
            self.state.artifact_uris.update(self.state.validation_result.artifact_uris)

            self.state.phase = "publishing_branch"
            publish_output = await workflow.execute_activity(
                publish_branch,
                PublishBranchInput(
                    implementation=input,
                    workspace_path=self.state.workspace_path,
                    repo=self.state.repo,
                ),
                start_to_close_timeout=MEDIUM_TIMEOUT,
            )
            self.state.publish_status = publish_output.publish_status
            self.state.commit_sha = publish_output.commit_sha
            self.state.changed_files = publish_output.changed_files or self.state.changed_files
            self.state.artifact_uris.update(publish_output.artifact_uris)

            if self.state.validation_result.passed:
                return self._finalize_result(
                    input=input,
                    status="succeeded",
                    validation_result=self.state.validation_result,
                )

            return self._finalize_result(
                input=input,
                status="needs_review",
                validation_result=self.state.validation_result,
            )
        except Exception as exc:  # noqa: BLE001
            workflow.logger.exception("Implementation workflow failed for spec %s: %s", input.spec_id, exc)
            self.state.failure_reason = str(exc)
            return self._finalize_result(
                input=input,
                status="failed",
                validation_result=self.state.validation_result
                or self._validation_fallback("Validation did not complete."),
                failure_reason=str(exc),
            )
