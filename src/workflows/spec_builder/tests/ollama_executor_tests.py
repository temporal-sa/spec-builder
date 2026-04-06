"""Tests for the Ollama executor."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pydantic import BaseModel

from src.workflows.spec_builder.ollama_executor import OllamaExecutor

if TYPE_CHECKING:
    import pytest


class ExampleResponse(BaseModel):
    """Simple response schema for Ollama executor tests."""

    message: str


def _clear_ollama_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SPEC_BUILDER_OLLAMA_BASE_URL", raising=False)
    monkeypatch.delenv("SPEC_BUILDER_OLLAMA_API_KEY", raising=False)
    monkeypatch.delenv("SPEC_BUILDER_OLLAMA_MAX_ATTEMPTS", raising=False)
    monkeypatch.delenv("SPEC_BUILDER_OLLAMA_REQUEST_TIMEOUT_SECONDS", raising=False)
    monkeypatch.delenv("SPEC_BUILDER_OLLAMA_MODEL_PATTERN", raising=False)
    monkeypatch.delenv("SPEC_BUILDER_OLLAMA_GENERATION_MODEL", raising=False)
    monkeypatch.delenv("SPEC_BUILDER_OLLAMA_EMBEDDING_MODEL", raising=False)
    monkeypatch.delenv("SPEC_BUILDER_OLLAMA_DRAFT_SPEC_MODEL", raising=False)


class TestOllamaExecutor:
    """Behavior tests for the Ollama executor."""

    EMBED_REQUEST_COUNT = 3

    def test_generate_structured_should_use_stage_override_and_parse_json(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Use the configured stage override for structured generation."""
        _clear_ollama_env(monkeypatch)
        monkeypatch.setenv("SPEC_BUILDER_OLLAMA_BASE_URL", "http://127.0.0.1:11434/v1")
        monkeypatch.setenv("SPEC_BUILDER_OLLAMA_DRAFT_SPEC_MODEL", "gemma-4-31b-it-q8_0")
        requests: list[tuple[str, str, dict[str, object] | None]] = []

        def fake_request_json(
            method: str,
            url: str,
            payload: dict[str, object] | None,
        ) -> dict[str, object]:
            requests.append((method, url, payload))
            return {"choices": [{"message": {"content": '```json\n{"message":"ok"}\n```'}}]}

        executor = OllamaExecutor(request_json=fake_request_json)

        result = executor.generate_structured(
            stage_name="draft_spec",
            prompt="Draft the spec",
            response_model=ExampleResponse,
            system_instruction="Return JSON.",
        )

        assert result.message == "ok"
        assert requests[0][0] == "POST"
        assert requests[0][1] == "http://127.0.0.1:11434/v1/chat/completions"
        assert requests[0][2]["model"] == "gemma-4-31b-it-q8_0"

    def test_generate_structured_should_auto_select_the_best_matching_gemma_model(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Discover and use the strongest matching Gemma model when unpinned."""
        _clear_ollama_env(monkeypatch)
        monkeypatch.setenv("SPEC_BUILDER_OLLAMA_BASE_URL", "http://127.0.0.1:11434/v1")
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
                        {"id": "llama3.2"},
                    ]
                }
            return {"choices": [{"message": {"content": '{"message":"ok"}'}}]}

        executor = OllamaExecutor(request_json=fake_request_json)

        result = executor.generate_structured(
            stage_name="draft_spec",
            prompt="Draft the spec",
            response_model=ExampleResponse,
            system_instruction="Return JSON.",
        )

        assert result.message == "ok"
        assert requests[0] == ("GET", "http://127.0.0.1:11434/v1/models", None)
        assert requests[1][0] == "POST"
        assert requests[1][1] == "http://127.0.0.1:11434/v1/chat/completions"
        assert requests[1][2]["model"] == "gemma-4-31b-it"

    def test_embed_texts_should_batch_requests_with_the_selected_gemma_model_and_preserve_order(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Split embedding calls into API-sized batches and preserve ordering."""
        _clear_ollama_env(monkeypatch)
        monkeypatch.setenv("SPEC_BUILDER_OLLAMA_BASE_URL", "http://127.0.0.1:11434/v1")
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
            batch = payload["input"]
            return {
                "data": [{"embedding": [float(int(str(text).rsplit("-", 1)[1]))]} for text in batch]
            }

        executor = OllamaExecutor(request_json=fake_request_json)
        texts = [f"text-{index}" for index in range(205)]

        vectors = executor.embed_texts(texts, task_type="RETRIEVAL_DOCUMENT")

        assert len(requests) == self.EMBED_REQUEST_COUNT + 1
        assert requests[0] == ("GET", "http://127.0.0.1:11434/v1/models", None)
        assert [len(request[2]["input"]) for request in requests[1:]] == [100, 100, 5]
        assert requests[1][1] == "http://127.0.0.1:11434/v1/embeddings"
        assert requests[1][2]["model"] == "gemma-4-31b-it"
        assert vectors == [[float(index)] for index in range(205)]
