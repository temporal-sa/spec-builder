"""Ollama OpenAI-compatible adapter for spec builder stage execution."""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Protocol, TypeVar
from urllib.parse import urlparse

from dotenv import find_dotenv, load_dotenv
from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)
JsonDict = dict[str, Any]


class RequestJsonHook(Protocol):
    """Callable interface for injecting HTTP responses in tests."""

    def __call__(self, method: str, url: str, payload: JsonDict | None) -> JsonDict:
        """Return a decoded JSON payload for the requested Ollama endpoint."""


class OllamaExecutorError(RuntimeError):
    """Raised when an Ollama-backed request fails or returns invalid output."""


class OllamaExecutor:
    """Small wrapper around Ollama's OpenAI-compatible endpoints."""

    DEFAULT_BASE_URL = "http://127.0.0.1:11434"
    DEFAULT_MODEL_PATTERN = "gemma4:e2b"
    MAX_EMBED_BATCH_SIZE = 100

    @staticmethod
    def _candidate_dotenv_paths() -> list[Path]:
        """Return likely `.env` paths from the cwd and this module's ancestry."""
        candidates: list[Path] = []
        seen: set[Path] = set()
        roots = [Path.cwd().resolve(), Path(__file__).resolve().parent]
        for root in roots:
            for directory in (root, *root.parents):
                candidate = directory / ".env"
                if candidate not in seen:
                    seen.add(candidate)
                    candidates.append(candidate)
        return candidates

    @staticmethod
    def _load_project_dotenv() -> Path | None:
        """Load the nearest project `.env` without overriding exported variables."""
        dotenv_path = find_dotenv(usecwd=True)
        if dotenv_path:
            load_dotenv(dotenv_path=dotenv_path, override=False)
            return Path(dotenv_path)
        for candidate in OllamaExecutor._candidate_dotenv_paths():
            if candidate.exists() and candidate.is_file():
                load_dotenv(dotenv_path=candidate, override=False)
                return candidate
        return None

    def __init__(
        self,
        *,
        request_timeout_seconds: int | None = None,
        max_attempts: int | None = None,
        request_json: RequestJsonHook | None = None,
    ) -> None:
        """Load Ollama configuration and an optional request hook for tests."""
        self._dotenv_path = self._load_project_dotenv()
        self._request_timeout_seconds = request_timeout_seconds or int(
            os.getenv("SPEC_BUILDER_OLLAMA_REQUEST_TIMEOUT_SECONDS", "600")
        )
        self._max_attempts = max_attempts or int(os.getenv("SPEC_BUILDER_OLLAMA_MAX_ATTEMPTS", "3"))
        self._api_key = os.getenv("SPEC_BUILDER_OLLAMA_API_KEY")
        self._base_url = self._normalize_base_url(
            os.getenv("SPEC_BUILDER_OLLAMA_BASE_URL", self.DEFAULT_BASE_URL)
        )
        self._model_pattern = os.getenv(
            "SPEC_BUILDER_OLLAMA_MODEL_PATTERN",
            self.DEFAULT_MODEL_PATTERN,
        )
        self._request_json = request_json or self._default_request_json
        self._selected_default_model: str | None = None

    @staticmethod
    def _normalize_base_url(url: str) -> str:
        normalized = url.strip().rstrip("/")
        if not normalized:
            message = "Ollama base URL is empty."
            raise OllamaExecutorError(message)
        if normalized.endswith("/v1"):
            return normalized
        return f"{normalized}/v1"

    def _default_request_json(
        self,
        method: str,
        url: str,
        payload: JsonDict | None,
    ) -> JsonDict:
        parsed_url = urlparse(url)
        if parsed_url.scheme not in {"http", "https"}:
            message = f"Unsupported Ollama URL scheme for {url}."
            raise OllamaExecutorError(message)
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        request_body = json.dumps(payload).encode("utf-8") if payload is not None else None
        request = urllib.request.Request(  # noqa: S310
            url=url,
            data=request_body,
            headers=headers,
            method=method,
        )
        try:
            with urllib.request.urlopen(  # noqa: S310
                request,
                timeout=self._request_timeout_seconds,
            ) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace").strip()
            message = detail or f"HTTP {exc.code}"
            error_message = f"Ollama request failed for {url}: {message}"
            raise OllamaExecutorError(error_message) from None
        except urllib.error.URLError as exc:
            error_message = f"Ollama endpoint is unreachable at {url}: {exc.reason}"
            raise OllamaExecutorError(error_message) from None

    @staticmethod
    def _model_env_var(stage_name: str) -> str:
        normalized = stage_name.upper().replace("-", "_")
        return f"SPEC_BUILDER_OLLAMA_{normalized}_MODEL"

    @staticmethod
    def _normalize_model_id(model_id: str) -> str:
        return re.sub(r"[^a-z0-9]+", " ", model_id.lower()).strip()

    def _matches_target_model(self, model_id: str) -> bool:
        normalized_model = self._normalize_model_id(model_id)
        normalized_target = self._normalize_model_id(self._model_pattern)
        return all(token in normalized_model for token in normalized_target.split())

    @staticmethod
    def _quantization_score(model_id: str) -> int:
        normalized = model_id.lower()
        score_by_tokens = (
            (("bf16", "fp16", "f16"), 80),
            (("q8",), 70),
            (("q6",), 60),
            (("q5",), 50),
            (("q4",), 40),
            (("q3",), 30),
            (("q2",), 20),
        )
        for tokens, score in score_by_tokens:
            if any(token in normalized for token in tokens):
                return score
        return 65

    def _model_score(self, model_id: str) -> tuple[int, int, str]:
        normalized = self._normalize_model_id(model_id)
        target = self._normalize_model_id(self._model_pattern)
        score = 0
        if normalized == target:
            score += 200
        elif normalized.startswith(target):
            score += 120
        if any(token in normalized for token in ("vision", "vl", "multimodal", "mm")):
            score += 40
        score += self._quantization_score(model_id)
        return (score, -len(model_id), model_id)

    def _list_available_model_ids(self) -> list[str]:
        payload = self._request_json("GET", f"{self._base_url}/models", None)
        return [
            model_id
            for item in payload.get("data", [])
            if isinstance(item, dict)
            and isinstance(model_id := item.get("id"), str)
            and model_id
        ]

    def _resolve_default_model(self) -> str:
        if self._selected_default_model is not None:
            return self._selected_default_model

        try:
            model_ids = self._list_available_model_ids()
        except Exception as exc:  # noqa: BLE001
            message = (
                "Unable to discover an Ollama model matching "
                f"'{self._model_pattern}': {self._summarize_error(exc)}"
            )
            raise OllamaExecutorError(message) from None

        matching_model_ids = [
            model_id for model_id in model_ids if self._matches_target_model(model_id)
        ]
        if matching_model_ids:
            selected_model = max(matching_model_ids, key=self._model_score)
            self._selected_default_model = selected_model
            return selected_model

        message = (
            f"No Ollama model matching '{self._model_pattern}' was found at {self._base_url}."
        )
        raise OllamaExecutorError(message)

    def resolve_generation_model(self, stage_name: str) -> str:
        """Resolve the configured generation model for a stage."""
        return (
            os.getenv(self._model_env_var(stage_name))
            or os.getenv("SPEC_BUILDER_OLLAMA_GENERATION_MODEL")
            or self._resolve_default_model()
        )

    def resolve_embedding_model(self) -> str:
        """Resolve the configured embedding model."""
        return (
            os.getenv("SPEC_BUILDER_OLLAMA_EMBEDDING_MODEL")
            or os.getenv("SPEC_BUILDER_OLLAMA_GENERATION_MODEL")
            or self._resolve_default_model()
        )

    @staticmethod
    def _summarize_error(error: Exception | None, *, max_length: int = 1_200) -> str:
        """Return a compact error summary suitable for Temporal failure payloads."""
        if error is None:
            return "unknown error"
        message = " ".join(str(error).split()) or error.__class__.__name__
        if len(message) <= max_length:
            return message
        return f"{message[: max_length - 1]}…"

    @staticmethod
    def _extract_response_text(payload: JsonDict) -> str:
        try:
            content = payload["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            message = "Ollama returned an unexpected chat-completions payload."
            raise OllamaExecutorError(message) from exc

        if isinstance(content, str):
            return content
        if isinstance(content, list):
            text_parts = [
                part["text"]
                for part in content
                if isinstance(part, dict)
                and part.get("type") == "text"
                and isinstance(part.get("text"), str)
            ]
            if text_parts:
                return "\n".join(text_parts)
        message = "Ollama response did not contain text content."
        raise OllamaExecutorError(message)

    @staticmethod
    def _extract_json_text(text: str) -> str:
        stripped = text.strip()
        if stripped.startswith("```"):
            stripped = re.sub(r"^```(?:json)?\s*", "", stripped, count=1)
            stripped = re.sub(r"\s*```$", "", stripped, count=1)
        if stripped.startswith("{") and stripped.endswith("}"):
            return stripped
        start = stripped.find("{")
        end = stripped.rfind("}")
        if start != -1 and end != -1 and start < end:
            return stripped[start : end + 1]
        message = "Ollama response did not contain a JSON object."
        raise OllamaExecutorError(message)

    @staticmethod
    def _build_schema_prompt(prompt: str, response_model: type[T]) -> str:
        schema = response_model.model_json_schema(by_alias=True)
        return (
            f"{prompt}\n\nReturn only valid JSON for this schema:\n{json.dumps(schema, indent=2)}"
        )

    def generate_structured(
        self,
        *,
        stage_name: str,
        prompt: str,
        response_model: type[T],
        system_instruction: str,
    ) -> T:
        """Run a structured generation request and parse it into `response_model`."""
        payload = {
            "model": self.resolve_generation_model(stage_name),
            "messages": [
                {"role": "system", "content": system_instruction},
                {
                    "role": "user",
                    "content": self._build_schema_prompt(prompt, response_model),
                },
            ],
            "temperature": 0.1,
            "max_tokens": 8_192,
            "response_format": {"type": "json_object"},
        }
        url = f"{self._base_url}/chat/completions"

        last_error: Exception | None = None
        for attempt in range(1, self._max_attempts + 1):
            try:
                response_payload = self._request_json("POST", url, payload)
                response_text = self._extract_response_text(response_payload)
                parsed_payload = json.loads(self._extract_json_text(response_text))
                return response_model.model_validate(parsed_payload)
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                if attempt == self._max_attempts:
                    break
                time.sleep(min(attempt, 3))
        message = (
            f"Ollama structured generation failed for stage '{stage_name}': "
            f"{self._summarize_error(last_error)}"
        )
        raise OllamaExecutorError(message) from None

    @staticmethod
    def _extract_embedding_vectors(
        response_payload: JsonDict,
        expected_count: int,
    ) -> list[list[float]]:
        payload_vectors = [
            item["embedding"]
            for item in response_payload.get("data", [])
            if isinstance(item, dict) and isinstance(item.get("embedding"), list)
        ]
        if len(payload_vectors) != expected_count:
            message = "Ollama embedding response did not contain one vector per input."
            raise OllamaExecutorError(message)
        return payload_vectors

    def embed_texts(
        self,
        texts: list[str],
        *,
        task_type: str,
        title: str | None = None,
    ) -> list[list[float]]:
        """Return embeddings for the supplied texts."""
        _ = task_type
        _ = title
        if not texts:
            return []

        model = self.resolve_embedding_model()
        url = f"{self._base_url}/embeddings"
        vectors: list[list[float]] = []

        try:
            for batch_start in range(0, len(texts), self.MAX_EMBED_BATCH_SIZE):
                batch = texts[batch_start : batch_start + self.MAX_EMBED_BATCH_SIZE]
                response_payload = self._request_json(
                    "POST",
                    url,
                    {"model": model, "input": batch},
                )
                payload_vectors = self._extract_embedding_vectors(response_payload, len(batch))
                vectors.extend(payload_vectors)
        except Exception as exc:  # noqa: BLE001
            message = f"Ollama embedding failed: {self._summarize_error(exc)}"
            raise OllamaExecutorError(message) from None
        return vectors
