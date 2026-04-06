"""Tests for the local OCR executor."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pydantic import BaseModel

from src.workflows.spec_builder.gemini_executor import GeminiAttachment
from src.workflows.spec_builder.local_ocr_executor import LocalOcrExecutor

if TYPE_CHECKING:
    import pytest


class ExampleResponse(BaseModel):
    """Simple response schema for local OCR executor tests."""

    message: str


def _clear_local_ocr_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SPEC_BUILDER_LOCAL_OCR_BASE_URL", raising=False)
    monkeypatch.delenv("SPEC_BUILDER_LOCAL_OCR_API_KEY", raising=False)
    monkeypatch.delenv("SPEC_BUILDER_LOCAL_OCR_MODEL", raising=False)
    monkeypatch.delenv("SPEC_BUILDER_LOCAL_OCR_MODEL_PATTERN", raising=False)
    monkeypatch.delenv("SPEC_BUILDER_LOCAL_OCR_TIMEOUT_SECONDS", raising=False)


class TestLocalOcrExecutor:
    """Behavior tests for local OCR model discovery and invocation."""

    def test_generate_structured_should_pick_the_best_matching_local_gemma_model(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Auto-select the strongest matching local `gemma-4-31b-it` model."""
        _clear_local_ocr_env(monkeypatch)
        monkeypatch.setenv("SPEC_BUILDER_LOCAL_OCR_BASE_URL", "http://127.0.0.1:11434/v1")
        requests: list[tuple[str, str, dict[str, object] | None]] = []

        def fake_request_json(
            method: str,
            url: str,
            payload: dict[str, object] | None,
        ) -> dict[str, object]:
            requests.append((method, url, payload))
            if method == "GET":
                return {
                    "data": [
                        {"id": "gemma-4-31b-it-q4_k_m"},
                        {"id": "gemma-4-31b-it-q8_0"},
                        {"id": "gemma-4-31b-it"},
                    ]
                }
            return {"choices": [{"message": {"content": '```json\n{"message":"ok"}\n```'}}]}

        executor = LocalOcrExecutor(request_json=fake_request_json)

        result = executor.generate_structured(
            prompt="Summarize the image",
            response_model=ExampleResponse,
            system_instruction="Return JSON.",
            attachments=[
                GeminiAttachment(
                    data=b"fake-image",
                    mime_type="image/png",
                    filename="diagram.png",
                )
            ],
        )

        assert result.message == "ok"
        assert requests[0] == ("GET", "http://127.0.0.1:11434/v1/models", None)
        assert requests[1][0] == "POST"
        assert requests[1][1] == "http://127.0.0.1:11434/v1/chat/completions"
        assert requests[1][2]["model"] == "gemma-4-31b-it"

    def test_generate_structured_should_honor_an_explicit_model_override(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Honor an explicit local OCR model override instead of auto-selection."""
        _clear_local_ocr_env(monkeypatch)
        monkeypatch.setenv("SPEC_BUILDER_LOCAL_OCR_BASE_URL", "http://127.0.0.1:11434/v1")
        monkeypatch.setenv("SPEC_BUILDER_LOCAL_OCR_MODEL", "gemma-4-31b-it-q4_k_m")
        requests: list[tuple[str, str, dict[str, object] | None]] = []

        def fake_request_json(
            method: str,
            url: str,
            payload: dict[str, object] | None,
        ) -> dict[str, object]:
            requests.append((method, url, payload))
            if method == "GET":
                return {
                    "data": [
                        {"id": "gemma-4-31b-it-q4_k_m"},
                        {"id": "gemma-4-31b-it"},
                    ]
                }
            return {"choices": [{"message": {"content": '{"message":"override"}'}}]}

        executor = LocalOcrExecutor(request_json=fake_request_json)

        result = executor.generate_structured(
            prompt="Summarize the image",
            response_model=ExampleResponse,
            system_instruction="Return JSON.",
            attachments=[
                GeminiAttachment(
                    data=b"fake-image",
                    mime_type="image/png",
                    filename="diagram.png",
                )
            ],
        )

        assert result.message == "override"
        assert requests[1][2]["model"] == "gemma-4-31b-it-q4_k_m"
