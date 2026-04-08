"""Tests for worker registration."""

from __future__ import annotations

from src.workflows.spec_builder.worker import (
    REGISTERED_ACTIVITIES,
    SPEC_BUILDER_WORKFLOWS,
    build_worker,
)


class TestSpecBuilderWorker:
    """Behavior tests for worker registration."""

    def test_worker_module_should_expose_all_workflows_and_activities_for_future_gui_use(
        self,
    ) -> None:
        """
        Scenario: Worker registration surface
        Given the future GUI will start or share a worker process
        When the worker module is imported
        Then it should expose the full workflow and activity registration surface
        """
        workflow_names = {workflow_class.__name__ for workflow_class in SPEC_BUILDER_WORKFLOWS}
        activity_names = {activity.__name__ for activity in REGISTERED_ACTIVITIES}

        assert "SpecBuilderWorkflow" in workflow_names
        assert "TemporalBestPracticesReviewWorkflow" in workflow_names
        assert "ImplementSpecWithCodexWorkflow" in workflow_names
        assert len(workflow_names) == 3
        assert "persist_final_outputs" in activity_names
        assert "run_codex_in_workspace" in activity_names
        assert callable(build_worker)
