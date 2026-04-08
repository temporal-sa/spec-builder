"""Checked-in template configuration for the implementation workflow."""

from __future__ import annotations

from src.workflows.spec_implementation.custom_types import (
    SdkTarget,
    TemplateSelection,
    ValidationCommand,
)


DEFAULT_TEMPLATE_REPOSITORIES: dict[SdkTarget, TemplateSelection] = {
    "python": TemplateSelection(
        sdk="python",
        template_id="python-temporal-template",
        template_repo_full_name="kawofong/temporal-python-template",
        template_repo_url="https://github.com/kawofong/temporal-python-template",
        template_version="main",
        validation_commands=[
            ValidationCommand(name="tests", command="uv run poe test"),
        ],
    ),
    "typescript": TemplateSelection(
        sdk="typescript",
        template_id="typescript-temporal-template",
        template_repo_full_name="temporalio/samples-typescript",
        template_repo_url="https://github.com/temporalio/samples-typescript",
        template_version="main",
        validation_commands=[
            ValidationCommand(name="tests", command="npm test"),
        ],
    ),
    "go": TemplateSelection(
        sdk="go",
        template_id="go-temporal-template",
        template_repo_full_name="temporalio/samples-go",
        template_repo_url="https://github.com/temporalio/samples-go",
        template_version="main",
        validation_commands=[
            ValidationCommand(name="tests", command="go test ./..."),
        ],
    ),
    "java": TemplateSelection(
        sdk="java",
        template_id="java-temporal-template",
        template_repo_full_name="temporalio/samples-java",
        template_repo_url="https://github.com/temporalio/samples-java",
        template_version="main",
        validation_commands=[
            ValidationCommand(name="tests", command="./gradlew test"),
        ],
    ),
}


def resolve_template_selection(sdk: SdkTarget, template_override: str | None) -> TemplateSelection:
    """Return the deterministic template configuration for one SDK."""
    default = DEFAULT_TEMPLATE_REPOSITORIES[sdk]
    if not template_override:
        return default
    if template_override == default.template_id:
        return default
    if "/" in template_override:
        return default.model_copy(
            update={
                "template_id": template_override.replace("/", "-"),
                "template_repo_full_name": template_override,
                "template_repo_url": f"https://github.com/{template_override}",
            }
        )
    for template in DEFAULT_TEMPLATE_REPOSITORIES.values():
        if template.template_id == template_override:
            return template
    message = f"Unsupported template override '{template_override}' for SDK '{sdk}'."
    raise ValueError(message)
