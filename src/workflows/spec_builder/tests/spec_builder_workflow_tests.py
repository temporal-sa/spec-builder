"""Workflow tests for the spec builder."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable, Sequence
from contextlib import asynccontextmanager

import pytest
from temporalio import activity
from temporalio.client import Client
from temporalio.worker import (
    Interceptor,
    Worker,
    WorkflowInboundInterceptor,
    WorkflowInterceptorClassInput,
    WorkflowOutboundInterceptor,
)

from src.workflows.spec_builder.custom_types import (
    AcquireContentInput,
    AcquisitionOutput,
    AcquiredArtifact,
    ApproveDraftInput,
    ArtifactInput,
    BestPracticesPassage,
    BestPracticesReviewOutput,
    BestPracticesViolation,
    CancelJobInput,
    CriticOutput,
    DraftSpecInput,
    DraftSpecOutput,
    ForceFinalizeDraftInput,
    ImplementationRequestConfig,
    IntentClassificationOutput,
    PersistFinalOutputsInput,
    PersistFinalOutputsOutput,
    RejectDraftInput,
    RunBestPracticesReviewActivityInput,
    SPEC_BUILDER_TASK_QUEUE,
    SpecBuilderInput,
    SpecBuilderOptions,
    SpecBuilderResult,
    SpecBuilderStatus,
    StructuredExtractionInput,
    StructuredExtractionOutput,
    StructuredEntity,
    StructuredFact,
    StructuredRelationship,
    StructuredSpec,
    StructuredSpecComponent,
    SubmitClarificationInput,
    SupervisorDecision,
    SupervisorDecisionInput,
    TemporalBestPracticesReviewInput,
    TraceabilityEntry,
)
from src.workflows.spec_implementation.custom_types import (
    CodexRunResult,
    CreateRepoFromTemplateInput,
    ImplementationResult,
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
from src.workflows.spec_builder.spec_builder_workflow import SpecBuilderWorkflow
from src.workflows.spec_builder.temporal_best_practices_review_workflow import (
    TemporalBestPracticesReviewWorkflow,
)


class ContinueAsNewSuggestedInfo:
    """Proxy workflow info that forces continue-as-new suggestion."""

    def __init__(self, info: object) -> None:
        self._info = info

    def is_continue_as_new_suggested(self) -> bool:
        """Force the workflow to take its continue-as-new path."""
        return True

    def __getattr__(self, name: str) -> object:
        return getattr(self._info, name)


class ContinueAsNewSuggestedOutboundInterceptor(WorkflowOutboundInterceptor):
    """Workflow outbound interceptor that overrides continue-as-new suggestion."""

    def info(self) -> ContinueAsNewSuggestedInfo:
        return ContinueAsNewSuggestedInfo(self.next.info())


class ContinueAsNewSuggestedInboundInterceptor(WorkflowInboundInterceptor):
    """Workflow inbound interceptor that injects the outbound info override."""

    def init(self, outbound: WorkflowOutboundInterceptor) -> None:
        self.next.init(ContinueAsNewSuggestedOutboundInterceptor(outbound))


class ContinueAsNewSuggestedInterceptor(Interceptor):
    """Worker interceptor that forces Temporal's continue-as-new suggestion hook."""

    def workflow_interceptor_class(
        self,
        _input: WorkflowInterceptorClassInput,
    ) -> type[WorkflowInboundInterceptor] | None:
        return ContinueAsNewSuggestedInboundInterceptor


def build_structured_extraction() -> StructuredExtractionOutput:
    """Return a compact extraction fixture."""
    return StructuredExtractionOutput(
        entities=[
            StructuredEntity(
                id="workflow-parent",
                type="workflow",
                name="SpecBuilderWorkflow",
                source_artifact_ids=["doc-001"],
            )
        ],
        relationships=[
            StructuredRelationship(
                type="contains",
                **{"from": "workflow-parent", "to": "activity-draft"},
                source_artifact_ids=["doc-001"],
            )
        ],
        facts=[
            StructuredFact(
                statement="The workflow must remain deterministic.",
                classification="explicit",
                confidence=0.99,
                source_artifact_ids=["doc-001"],
            )
        ],
        ambiguities=[],
        artifact_uri="file:///tmp/extraction.json",
    )


def build_draft(version: int = 1) -> DraftSpecOutput:
    """Return a compact draft fixture."""
    return DraftSpecOutput(
        markdown_spec=f"# Draft {version}\n\nThe workflow must remain deterministic.\n",
        structured_spec=StructuredSpec(
            title=f"Draft {version}",
            objective="Build an implementation-ready Temporal spec.",
            scope=["Generate markdown and structured JSON output."],
            components=[
                StructuredSpecComponent(
                    name="SpecBuilderWorkflow",
                    responsibilities=["Coordinate fixed workflow stages."],
                )
            ],
            execution_flow=["Acquire", "Extract", "Classify", "Draft", "Review"],
            data_contracts=[{"name": "SpecBuilderInput"}],
            error_handling=["Retry transient activity failures."],
            observability=["Emit stage start and end logs."],
            assumptions=["Artifacts are local files."],
            open_questions=[],
            traceability=[
                TraceabilityEntry(
                    claim="The workflow must remain deterministic.",
                    classification="explicit",
                    source_artifact_ids=["doc-001"],
                )
            ],
        ),
        assumptions=["Artifacts are local files."],
        open_questions=[],
        summary=f"Draft summary {version}",
        draft_version=version,
        markdown_spec_uri=f"file:///tmp/draft-{version}.md",
        structured_spec_uri=f"file:///tmp/draft-{version}.json",
    )


def build_mock_activities(
    scenario: str,
) -> tuple[list[Callable[..., object]], dict[str, int]]:
    """Build mocked activities for a workflow scenario."""
    counters: dict[str, int] = {
        "acquire": 0,
        "extract": 0,
        "classify": 0,
        "critic": 0,
        "draft": 0,
        "review": 0,
        "supervisor": 0,
        "persist": 0,
    }

    if scenario == "happy_path":
        critic_actions = ["proceed"]
        supervisor_actions = ["accept"]
    elif scenario == "revise_from_draft":
        critic_actions = ["proceed", "proceed"]
        supervisor_actions = ["revise_from_draft", "accept"]
    elif scenario == "revise_from_extraction":
        critic_actions = ["proceed", "proceed"]
        supervisor_actions = ["revise_from_extraction", "accept"]
    elif scenario == "ask_human":
        critic_actions = ["proceed", "proceed"]
        supervisor_actions = ["ask_human", "accept"]
    elif scenario == "approval":
        critic_actions = ["proceed"]
        supervisor_actions = ["accept"]
    elif scenario == "reject_draft":
        critic_actions = ["proceed", "proceed"]
        supervisor_actions = ["accept", "accept"]
    elif scenario == "reject_acquire":
        critic_actions = ["proceed", "proceed"]
        supervisor_actions = ["accept", "accept"]
    elif scenario == "continue_as_new":
        critic_actions = ["proceed", "proceed"]
        supervisor_actions = ["revise_from_draft", "accept"]
    elif scenario == "ask_human_twice":
        critic_actions = ["proceed", "proceed", "proceed"]
        supervisor_actions = ["ask_human", "ask_human", "accept"]
    elif scenario == "repair_high_risk":
        critic_actions = ["proceed", "proceed"]
        supervisor_actions = ["revise_from_draft", "accept"]
    elif scenario == "accept_with_warnings":
        critic_actions = ["proceed"]
        supervisor_actions = ["revise_from_draft"]
    elif scenario == "force_finalize":
        critic_actions = ["proceed"]
        supervisor_actions = ["ask_human"]
    elif scenario == "cancel":
        critic_actions = ["proceed"]
        supervisor_actions = ["ask_human"]
    else:
        raise AssertionError(f"Unknown scenario: {scenario}")

    @activity.defn(name="acquire_content")
    async def acquire_content(input: AcquireContentInput) -> AcquisitionOutput:
        counters["acquire"] += 1
        return AcquisitionOutput(
            source_bundle_id=f"bundle-{counters['acquire']}",
            artifacts=[
                AcquiredArtifact(
                    artifact_id=input.artifacts[0].artifact_id,
                    type=input.artifacts[0].type,
                    extracted_text="normalized text",
                    confidence=1.0,
                    source_uri="file:///tmp/source.md",
                    normalized_text_uri="file:///tmp/source-normalized.md",
                )
            ],
            warnings=[],
            source_bundle_uri=f"file:///tmp/bundle-{counters['acquire']}.json",
        )

    @activity.defn(name="run_structured_extraction")
    async def run_structured_extraction(input: StructuredExtractionInput) -> StructuredExtractionOutput:
        counters["extract"] += 1
        if scenario == "revise_from_extraction" and counters["extract"] == 2:
            assert input.previous_extraction is not None
            assert "Source understanding is incomplete." in input.revision_notes
        return build_structured_extraction()

    @activity.defn(name="run_intent_classification")
    async def run_intent_classification(input) -> IntentClassificationOutput:
        counters["classify"] += 1
        return IntentClassificationOutput(
            primary_intent="implementation_spec",
            target_audience="codex",
            expected_output_formats=["markdown", "json"],
            best_practices_profile="temporal_workflow",
            confidence=0.95,
            artifact_uri="file:///tmp/intent.json",
        )

    @activity.defn(name="run_extraction_critic")
    async def run_extraction_critic(input) -> CriticOutput:
        counters["critic"] += 1
        action = critic_actions[min(counters["critic"] - 1, len(critic_actions) - 1)]
        return CriticOutput(
            score=0.95,
            blocking_issues=[],
            non_blocking_issues=[],
            missing_information=["Clarify GUI approval requirements."] if action == "ask_human" else [],
            recommended_action=action,
            artifact_uri=f"file:///tmp/critic-{counters['critic']}.json",
        )

    @activity.defn(name="run_draft_spec")
    async def run_draft_spec(input: DraftSpecInput) -> DraftSpecOutput:
        counters["draft"] += 1
        if scenario == "revise_from_draft" and counters["draft"] == 2:
            assert input.previous_draft is not None
            assert "Tighten the draft wording." in input.revision_notes
        if scenario == "ask_human" and counters["draft"] == 2:
            assert any(
                clarification.clarification == "Keep the approval flow explicit for the GUI."
                for clarification in input.clarifications
            )
        if scenario == "ask_human_twice" and counters["draft"] > 1:
            assert len(input.clarifications) == counters["draft"] - 1
        if scenario == "reject_draft" and counters["draft"] == 2:
            assert "Please revise the draft wording." in input.revision_notes
            assert input.previous_draft is not None
        if scenario == "repair_high_risk" and counters["draft"] == 2:
            assert input.previous_draft is not None
            assert input.previous_best_practices_review is not None
            assert any(
                violation.severity == "high"
                for violation in input.previous_best_practices_review.violations
            )
            return build_draft(counters["draft"]).model_copy(
                update={
                    "markdown_spec": (
                        "# Draft 2\n\n"
                        "Move the callback interaction into an activity boundary.\n"
                    )
                }
            )
        return build_draft(counters["draft"])

    @activity.defn(name="retrieve_best_practices_passages")
    async def retrieve_best_practices_passages(
        input: TemporalBestPracticesReviewInput,
    ) -> list[BestPracticesPassage]:
        return [
            BestPracticesPassage(
                passage_id="passage-001",
                text="Keep workflows deterministic.",
                relevance_score=0.99,
            )
        ]

    @activity.defn(name="run_best_practices_review")
    async def run_best_practices_review(
        input: RunBestPracticesReviewActivityInput,
    ) -> BestPracticesReviewOutput:
        counters["review"] += 1
        violations = []
        verdict = "pass"
        if scenario == "force_finalize":
            violations = [
                BestPracticesViolation(
                    severity="high",
                    issue="Workflow draft relies on a non-deterministic callback path.",
                    suggested_fix="Move the callback interaction into an activity boundary.",
                )
            ]
            verdict = "revise"
        elif scenario == "repair_high_risk" and counters["review"] == 1:
            violations = [
                BestPracticesViolation(
                    severity="high",
                    issue="Workflow draft relies on a non-deterministic callback path.",
                    suggested_fix="Move the callback interaction into an activity boundary.",
                )
            ]
            verdict = "revise"
        elif scenario == "accept_with_warnings":
            violations = [
                BestPracticesViolation(
                    severity="medium",
                    issue="Add a brief note about retry tuning.",
                    suggested_fix="Document why retries use a fixed backoff.",
                )
            ]
            verdict = "pass_with_warnings"
        return BestPracticesReviewOutput(
            retrieved_passages=input.passages,
            violations=violations,
            verdict=verdict,
            artifact_uri=f"file:///tmp/review-{counters['review']}.json",
        )

    @activity.defn(name="run_supervisor_decision")
    async def run_supervisor_decision(input: SupervisorDecisionInput) -> SupervisorDecision:
        counters["supervisor"] += 1
        action = supervisor_actions[min(counters["supervisor"] - 1, len(supervisor_actions) - 1)]
        questions = ["Please clarify the approval behavior."] if action == "ask_human" else []
        reason = None
        if action == "revise_from_draft":
            reason = "Tighten the draft wording."
        elif action == "revise_from_extraction":
            reason = "Source understanding is incomplete."
        return SupervisorDecision(
            action=action,
            reason=reason,
            questions=questions,
            artifact_uri=f"file:///tmp/supervisor-{counters['supervisor']}.json",
        )

    @activity.defn(name="persist_final_outputs")
    async def persist_final_outputs(
        input: PersistFinalOutputsInput,
    ) -> PersistFinalOutputsOutput:
        counters["persist"] += 1
        return PersistFinalOutputsOutput(
            artifact_uris={"spec_md": f"file:///tmp/final-{counters['persist']}.md"},
            output_directory=input.output_directory,
        )

    return [
        acquire_content,
        run_structured_extraction,
        run_intent_classification,
        run_extraction_critic,
        run_draft_spec,
        retrieve_best_practices_passages,
        run_best_practices_review,
        run_supervisor_decision,
        persist_final_outputs,
    ], counters


def build_implementation_mock_activities(
    scenario: str,
) -> tuple[list[Callable[..., object]], dict[str, int]]:
    """Build mocked child workflow activities for parent integration tests."""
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
    async def resolve_template(_input) -> TemplateSelection:
        counters["resolve_template"] += 1
        return TemplateSelection(
            sdk="python",
            template_id="python-template",
            template_repo_full_name="acme/python-template",
            template_repo_url="https://github.com/acme/python-template",
            template_version="main",
            validation_commands=[ValidationCommand(name="tests", command="uv run poe test")],
        )

    @activity.defn(name="create_repo_from_template")
    async def create_repo_from_template(_input: CreateRepoFromTemplateInput) -> RepoDescriptor:
        counters["create_repo_from_template"] += 1
        return RepoDescriptor(
            repo_owner="acme",
            repo_name="workflow-repo",
            repo_url="https://github.com/acme/workflow-repo",
            clone_url="https://github.com/acme/workflow-repo.git",
            default_branch="main",
            working_branch="codex/spec-builder",
        )

    @activity.defn(name="prepare_workspace")
    async def prepare_workspace(_input: PrepareWorkspaceInput) -> PrepareWorkspaceOutput:
        counters["prepare_workspace"] += 1
        return PrepareWorkspaceOutput(workspace_path="/tmp/workspace")

    @activity.defn(name="write_spec_artifacts")
    async def write_spec_artifacts(_input: WriteSpecArtifactsInput) -> WriteSpecArtifactsOutput:
        counters["write_spec_artifacts"] += 1
        return WriteSpecArtifactsOutput(artifact_uris={"spec_markdown": "file:///tmp/SPEC.md"})

    @activity.defn(name="run_codex_in_workspace")
    async def run_codex_in_workspace(_input: RunCodexInWorkspaceInput) -> CodexRunResult:
        counters["run_codex_in_workspace"] += 1
        return CodexRunResult(
            success=True,
            summary="Codex updated the repository.",
            changed_files=["README.md"],
            artifact_uris={"codex_stdout": "file:///tmp/codex.jsonl"},
        )

    @activity.defn(name="run_validation")
    async def run_validation(_input: RunValidationInput) -> ValidationResult:
        counters["run_validation"] += 1
        if scenario == "implementation_needs_review":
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
        return PublishBranchOutput(
            publish_status="pushed",
            commit_sha="abc123",
            changed_files=["README.md"],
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


async def wait_for_status(
    handle,
    predicate: Callable[[SpecBuilderStatus], bool],
    *,
    attempts: int = 40,
) -> SpecBuilderStatus:
    """Poll a workflow query until the predicate matches."""
    latest_status: SpecBuilderStatus | None = None
    for _ in range(attempts):
        latest_status = await handle.query(SpecBuilderWorkflow.get_status)
        if predicate(latest_status):
            return latest_status
        await asyncio.sleep(0.1)
    raise AssertionError(f"Timed out waiting for matching workflow status: {latest_status}")


class TestSpecBuilderWorkflow:
    """Behavior tests for the parent spec builder workflow."""

    @pytest.fixture
    def task_queue(self) -> str:
        """Return a unique task queue for each test."""
        return SPEC_BUILDER_TASK_QUEUE

    def build_input(
        self,
        tmp_path,
        *,
        require_human_approval: bool = False,
        implementation_request: ImplementationRequestConfig | None = None,
    ) -> SpecBuilderInput:
        """Build a workflow input fixture."""
        artifact_path = tmp_path / "input.md"
        artifact_path.write_text("# Input\n\nTemporal workflow notes.\n", encoding="utf-8")
        return SpecBuilderInput(
            job_id=f"job-{uuid.uuid4()}",
            artifacts=[
                ArtifactInput(
                    artifact_id="doc-001",
                    uri=str(artifact_path),
                    type="markdown",
                    title="Input Notes",
                )
            ],
            user_intent="Build a GUI-ready Temporal workflow spec.",
            output_targets=["markdown_spec", "structured_json"],
            output_directory=str(tmp_path / "output"),
            options=SpecBuilderOptions(
                require_human_approval=require_human_approval,
            ),
            implementation_request=implementation_request,
        )

    @asynccontextmanager
    async def run_scenario(
        self,
        client: Client,
        task_queue: str,
        scenario: str,
        input_data: SpecBuilderInput,
        *,
        worker_interceptors: Sequence[Interceptor] = (),
        implementation_scenario: str | None = None,
    ):
        """Start a worker and workflow for one scenario."""
        activities, counters = build_mock_activities(scenario)
        workflows = [
            SpecBuilderWorkflow,
            TemporalBestPracticesReviewWorkflow,
        ]
        if implementation_scenario is not None:
            implementation_activities, _implementation_counters = build_implementation_mock_activities(
                implementation_scenario
            )
            activities = [*activities, *implementation_activities]
            workflows.append(ImplementSpecWithCodexWorkflow)
        async with Worker(
            client,
            task_queue=task_queue,
            workflows=workflows,
            activities=activities,
            interceptors=worker_interceptors,
        ):
            handle = await client.start_workflow(
                SpecBuilderWorkflow.run,
                input_data,
                id=f"spec-builder-{uuid.uuid4()}",
                task_queue=task_queue,
            )
            yield counters, handle

    @pytest.mark.asyncio
    async def test_should_complete_happy_path_when_supervisor_accepts_immediately(
        self,
        client: Client,
        task_queue: str,
        tmp_path,
    ) -> None:
        async with self.run_scenario(
            client,
            task_queue,
            "happy_path",
            self.build_input(tmp_path),
        ) as (counters, handle):
            result = await handle.result()

            assert result.status == "completed"
            assert counters["acquire"] == 1
            assert counters["draft"] == 1
            assert counters["persist"] == 1

    @pytest.mark.asyncio
    async def test_should_restart_from_draft_when_supervisor_requests_draft_revision(
        self,
        client: Client,
        task_queue: str,
        tmp_path,
    ) -> None:
        async with self.run_scenario(
            client,
            task_queue,
            "revise_from_draft",
            self.build_input(tmp_path),
        ) as (counters, handle):
            result = await handle.result()

            assert result.status == "completed"
            assert counters["acquire"] == 1
            assert counters["draft"] == 2

    @pytest.mark.asyncio
    async def test_should_restart_from_extract_when_supervisor_requests_extraction_revision(
        self,
        client: Client,
        task_queue: str,
        tmp_path,
    ) -> None:
        async with self.run_scenario(
            client,
            task_queue,
            "revise_from_extraction",
            self.build_input(tmp_path),
        ) as (counters, handle):
            result = await handle.result()

            assert result.status == "completed"
            assert counters["acquire"] == 1
            assert counters["extract"] == 2
            assert counters["draft"] == 2

    @pytest.mark.asyncio
    async def test_should_pause_and_resume_when_supervisor_requests_human_clarification(
        self,
        client: Client,
        task_queue: str,
        tmp_path,
    ) -> None:
        async with self.run_scenario(
            client,
            task_queue,
            "ask_human",
            self.build_input(tmp_path),
        ) as (counters, handle):
            await wait_for_status(
                handle,
                lambda status: status.pending_human_action == "clarification",
            )

            await handle.signal(
                SpecBuilderWorkflow.submit_clarification,
                SubmitClarificationInput(
                    request_id="clarification-1",
                    clarification="Keep the approval flow explicit for the GUI.",
                ),
            )
            result = await handle.result()

            assert result.status == "completed"
            assert counters["acquire"] == 1
            assert counters["draft"] == 2

    @pytest.mark.asyncio
    async def test_should_wait_for_approval_when_human_approval_is_required(
        self,
        client: Client,
        task_queue: str,
        tmp_path,
    ) -> None:
        async with self.run_scenario(
            client,
            task_queue,
            "approval",
            self.build_input(tmp_path, require_human_approval=True),
        ) as (counters, handle):
            await wait_for_status(handle, lambda status: status.pending_human_action == "approval")

            await handle.signal(
                SpecBuilderWorkflow.approve_draft,
                ApproveDraftInput(request_id="approval-1", reviewer_note="Looks good"),
            )
            result = await handle.result()

            assert result.status == "completed"
            assert counters["persist"] == 1

    @pytest.mark.asyncio
    async def test_should_restart_from_draft_when_human_rejects_draft_with_draft_restart(
        self,
        client: Client,
        task_queue: str,
        tmp_path,
    ) -> None:
        async with self.run_scenario(
            client,
            task_queue,
            "reject_draft",
            self.build_input(tmp_path, require_human_approval=True),
        ) as (counters, handle):
            await wait_for_status(handle, lambda status: status.pending_human_action == "approval")
            await handle.signal(
                SpecBuilderWorkflow.reject_draft,
                RejectDraftInput(
                    request_id="reject-1",
                    reason="Please revise the draft wording.",
                    restart_point="draft",
                ),
            )
            await wait_for_status(handle, lambda status: status.pending_human_action == "approval")
            await handle.signal(
                SpecBuilderWorkflow.approve_draft,
                ApproveDraftInput(request_id="approval-2"),
            )
            result = await handle.result()

            assert result.status == "completed"
            assert counters["acquire"] == 1
            assert counters["draft"] == 2

    @pytest.mark.asyncio
    async def test_should_restart_from_acquire_when_human_rejects_draft_with_acquire_restart(
        self,
        client: Client,
        task_queue: str,
        tmp_path,
    ) -> None:
        async with self.run_scenario(
            client,
            task_queue,
            "reject_acquire",
            self.build_input(tmp_path, require_human_approval=True),
        ) as (counters, handle):
            await wait_for_status(handle, lambda status: status.pending_human_action == "approval")
            await handle.signal(
                SpecBuilderWorkflow.reject_draft,
                RejectDraftInput(
                    request_id="reject-1",
                    reason="Start over from acquisition.",
                    restart_point="acquire",
                ),
            )
            await wait_for_status(handle, lambda status: status.pending_human_action == "approval")
            await handle.signal(
                SpecBuilderWorkflow.approve_draft,
                ApproveDraftInput(request_id="approval-2"),
            )
            result = await handle.result()

            assert result.status == "completed"
            assert counters["acquire"] == 2

    @pytest.mark.asyncio
    async def test_should_continue_as_new_between_iterations_when_temporal_suggests_it(
        self,
        client: Client,
        task_queue: str,
        tmp_path,
    ) -> None:
        async with self.run_scenario(
            client,
            task_queue,
            "continue_as_new",
            self.build_input(tmp_path),
            worker_interceptors=[ContinueAsNewSuggestedInterceptor()],
        ) as (counters, handle):
            workflow_id = handle.id
            current_handle = client.get_workflow_handle(workflow_id)
            status = await wait_for_status(
                current_handle,
                lambda current: current.continuation_count >= 1,
            )
            result = SpecBuilderResult.model_validate(await current_handle.result())

            assert status.continuation_count >= 1
            assert result.status == "completed"
            assert counters["draft"] == 2

    @pytest.mark.asyncio
    async def test_should_wait_for_a_new_clarification_when_a_second_human_pause_occurs(
        self,
        client: Client,
        task_queue: str,
        tmp_path,
    ) -> None:
        async with self.run_scenario(
            client,
            task_queue,
            "ask_human_twice",
            self.build_input(tmp_path),
        ) as (counters, handle):
            await wait_for_status(
                handle,
                lambda status: status.pending_human_action == "clarification",
            )
            await handle.signal(
                SpecBuilderWorkflow.submit_clarification,
                SubmitClarificationInput(
                    request_id="clarification-1",
                    clarification="Keep the approval flow explicit for the GUI.",
                ),
            )
            await wait_for_status(
                handle,
                lambda status: status.pending_human_action == "clarification"
                and status.iteration >= 1,
            )

            await asyncio.sleep(0.2)
            status = await handle.query(SpecBuilderWorkflow.get_status)
            assert status.pending_human_action == "clarification"

            await handle.signal(
                SpecBuilderWorkflow.submit_clarification,
                SubmitClarificationInput(
                    request_id="clarification-2",
                    clarification="Show retries and timeouts in the final spec.",
                ),
            )
            result = await handle.result()

            assert result.status == "completed"
            assert counters["acquire"] == 1
            assert counters["draft"] == 3

    @pytest.mark.asyncio
    async def test_should_clear_high_risk_review_findings_after_a_targeted_draft_revision(
        self,
        client: Client,
        task_queue: str,
        tmp_path,
    ) -> None:
        async with self.run_scenario(
            client,
            task_queue,
            "repair_high_risk",
            self.build_input(tmp_path),
        ) as (counters, handle):
            result = await handle.result()

            assert result.status == "completed"
            assert counters["draft"] == 2
            assert result.best_practices_review is not None
            assert result.best_practices_review.verdict == "pass"
            assert result.best_practices_review.violations == []

    @pytest.mark.asyncio
    async def test_should_auto_accept_when_only_non_blocking_warnings_remain(
        self,
        client: Client,
        task_queue: str,
        tmp_path,
    ) -> None:
        async with self.run_scenario(
            client,
            task_queue,
            "accept_with_warnings",
            self.build_input(tmp_path),
        ) as (counters, handle):
            result = await handle.result()

            assert result.status == "completed"
            assert counters["draft"] == 1
            assert counters["persist"] == 1
            assert result.best_practices_review is not None
            assert result.best_practices_review.verdict == "pass_with_warnings"

    @pytest.mark.asyncio
    async def test_should_force_finalize_reviewed_draft_from_clarification_wait(
        self,
        client: Client,
        task_queue: str,
        tmp_path,
    ) -> None:
        async with self.run_scenario(
            client,
            task_queue,
            "force_finalize",
            self.build_input(tmp_path),
        ) as (counters, handle):
            await wait_for_status(
                handle,
                lambda status: status.pending_human_action == "clarification",
            )
            await handle.signal(
                SpecBuilderWorkflow.force_finalize_draft,
                ForceFinalizeDraftInput(
                    request_id="force-finalize-1",
                    reason="Ship the current draft with known high-risk issues documented.",
                ),
            )
            result = await handle.result()

            assert result.status == "completed"
            assert counters["persist"] == 1
            assert result.best_practices_review is not None
            assert any(
                violation.severity == "high"
                for violation in result.best_practices_review.violations
            )
            assert "Force-finalized from the UI despite high-risk policy violations." in (
                result.warnings
            )

    @pytest.mark.asyncio
    async def test_should_cancel_when_user_cancels_while_waiting_for_human_input(
        self,
        client: Client,
        task_queue: str,
        tmp_path,
    ) -> None:
        async with self.run_scenario(
            client,
            task_queue,
            "cancel",
            self.build_input(tmp_path),
        ) as (counters, handle):
            await wait_for_status(
                handle,
                lambda status: status.pending_human_action == "clarification",
            )
            await handle.signal(
                SpecBuilderWorkflow.cancel_job,
                CancelJobInput(request_id="cancel-1", reason="User canceled from GUI."),
            )
            result = await handle.result()

            assert result.status == "cancelled"
            assert counters["persist"] == 0

    @pytest.mark.asyncio
    async def test_should_launch_implementation_child_and_embed_result_when_requested(
        self,
        client: Client,
        task_queue: str,
        tmp_path,
    ) -> None:
        async with self.run_scenario(
            client,
            task_queue,
            "happy_path",
            self.build_input(
                tmp_path,
                implementation_request=ImplementationRequestConfig(
                    sdk="python",
                    repo_owner="acme",
                    repo_name="workflow-repo",
                    repo_visibility="private",
                    default_branch="main",
                ),
            ),
            implementation_scenario="implementation_success",
        ) as (_counters, handle):
            result = await handle.result()

            assert result.status == "completed"
            assert result.implementation_workflow_id is not None
            assert result.implementation_result is not None
            assert result.implementation_result.status == "succeeded"
            assert result.implementation_result.publish_status == "pushed"

    @pytest.mark.asyncio
    async def test_should_wait_for_approval_before_launching_implementation_child(
        self,
        client: Client,
        task_queue: str,
        tmp_path,
    ) -> None:
        async with self.run_scenario(
            client,
            task_queue,
            "approval",
            self.build_input(
                tmp_path,
                require_human_approval=True,
                implementation_request=ImplementationRequestConfig(
                    sdk="python",
                    repo_owner="acme",
                    repo_name="workflow-repo",
                    repo_visibility="private",
                    default_branch="main",
                ),
            ),
            implementation_scenario="implementation_success",
        ) as (_counters, handle):
            status = await wait_for_status(
                handle,
                lambda current: current.pending_human_action == "approval",
            )
            assert status.implementation_workflow_id is None

            await handle.signal(
                SpecBuilderWorkflow.approve_draft,
                ApproveDraftInput(request_id="approval-implementation", reviewer_note="Ship it."),
            )
            result = await handle.result()

            assert result.status == "completed"
            assert result.implementation_workflow_id is not None

    @pytest.mark.asyncio
    async def test_should_surface_needs_review_when_child_validation_fails(
        self,
        client: Client,
        task_queue: str,
        tmp_path,
    ) -> None:
        async with self.run_scenario(
            client,
            task_queue,
            "happy_path",
            self.build_input(
                tmp_path,
                implementation_request=ImplementationRequestConfig(
                    sdk="python",
                    repo_owner="acme",
                    repo_name="workflow-repo",
                    repo_visibility="private",
                    default_branch="main",
                ),
            ),
            implementation_scenario="implementation_needs_review",
        ) as (_counters, handle):
            result = await handle.result()

            assert result.status == "needs_review"
            assert result.implementation_result is not None
            assert result.implementation_result.status == "needs_review"
