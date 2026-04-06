"""Local OpenAI-compatible OCR adapter for spec builder acquisition."""

from __future__ import annotations

import base64
import json
import os
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, TypeVar
from urllib.parse import urlparse

from dotenv import find_dotenv, load_dotenv
from pydantic import BaseModel

if TYPE_CHECKING:
    from src.workflows.spec_builder.gemini_executor import GeminiAttachment

T = TypeVar("T", bound=BaseModel)
DEFAULT_MODEL_PATTERN = "gemma4:e4b"
JsonDict = dict[str, Any]


class RequestJsonHook(Protocol):
    """Callable interface for injecting HTTP responses in tests."""

    def __call__(self, method: str, url: str, payload: JsonDict | None) -> JsonDict:
        """Return a decoded JSON payload for the requested local OCR endpoint."""


class LocalOcrExecutorError(RuntimeError):
    """Raised when the local OCR runtime is unavailable or returns invalid output."""


@dataclass(frozen=True, slots=True)
class _DiscoveredModel:
    """One candidate model discovered on a local OpenAI-compatible endpoint."""

    base_url: str
    model_id: str


class LocalOcrExecutor:
    """Resolve and call a local `gemma4:31b` OCR model via chat completions."""

    DEFAULT_BASE_URLS = (
        "http://127.0.0.1:11434",
        "http://127.0.0.1:1234/v1",
        "http://127.0.0.1:8000/v1",
    )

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
        for candidate in LocalOcrExecutor._candidate_dotenv_paths():
            if candidate.exists() and candidate.is_file():
                load_dotenv(dotenv_path=candidate, override=False)
                return candidate
        return None

    def __init__(
        self,
        *,
        request_timeout_seconds: int | None = None,
        request_json: RequestJsonHook | None = None,
    ) -> None:
        """Load local OCR configuration and an optional request hook for tests."""
        self._dotenv_path = self._load_project_dotenv()
        self._request_timeout_seconds = request_timeout_seconds or int(
            os.getenv("SPEC_BUILDER_LOCAL_OCR_TIMEOUT_SECONDS", "300")
        )
        self._api_key = os.getenv("SPEC_BUILDER_LOCAL_OCR_API_KEY")
        self._explicit_model = os.getenv("SPEC_BUILDER_LOCAL_OCR_MODEL")
        self._model_pattern = os.getenv(
            "SPEC_BUILDER_LOCAL_OCR_MODEL_PATTERN",
            DEFAULT_MODEL_PATTERN,
        )
        self._request_json = request_json or self._default_request_json
        self._selected_model: _DiscoveredModel | None = None

    def _default_request_json(
        self,
        method: str,
        url: str,
        payload: JsonDict | None,
    ) -> JsonDict:
        parsed_url = urlparse(url)
        if parsed_url.scheme not in {"http", "https"}:
            message = f"Unsupported local OCR URL scheme for {url}."
            raise LocalOcrExecutorError(message)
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
            error_message = f"Local OCR request failed for {url}: {message}"
            raise LocalOcrExecutorError(error_message) from None
        except urllib.error.URLError as exc:
            error_message = f"Local OCR endpoint is unreachable at {url}: {exc.reason}"
            raise LocalOcrExecutorError(error_message) from None

    @staticmethod
    def _normalize_base_url(url: str) -> str:
        normalized = url.strip().rstrip("/")
        if not normalized:
            message = "Local OCR base URL is empty."
            raise LocalOcrExecutorError(message)
        if normalized.endswith("/v1"):
            return normalized
        return f"{normalized}/v1"

    def _candidate_base_urls(self) -> list[str]:
        configured = os.getenv("SPEC_BUILDER_LOCAL_OCR_BASE_URL")
        if configured:
            return [
                self._normalize_base_url(value) for value in configured.split(",") if value.strip()
            ]
        return [self._normalize_base_url(value) for value in self.DEFAULT_BASE_URLS]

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

    def _list_discovered_models(self) -> tuple[list[_DiscoveredModel], list[str]]:
        discovered_models: list[_DiscoveredModel] = []
        errors: list[str] = []
        for base_url in self._candidate_base_urls():
            models_url = f"{base_url}/models"
            try:
                payload = self._request_json("GET", models_url, None)
            except LocalOcrExecutorError as exc:
                errors.append(str(exc))
                continue
            for item in payload.get("data", []):
                model_id = item.get("id")
                if isinstance(model_id, str) and model_id:
                    discovered_models.append(_DiscoveredModel(base_url=base_url, model_id=model_id))
        return discovered_models, errors

    def _resolve_explicit_model(
        self,
        discovered_models: list[_DiscoveredModel],
    ) -> _DiscoveredModel | None:
        explicit_model = self._explicit_model
        if not explicit_model:
            return None

        for candidate in discovered_models:
            if candidate.model_id == explicit_model:
                return candidate
        message = (
            f"Configured local OCR model '{explicit_model}' is not available "
            "on the discovered endpoints."
        )
        raise LocalOcrExecutorError(message)

    def _resolve_auto_model(
        self,
        discovered_models: list[_DiscoveredModel],
    ) -> _DiscoveredModel | None:
        matching_models = [
            candidate
            for candidate in discovered_models
            if self._matches_target_model(candidate.model_id)
        ]
        if matching_models:
            return max(matching_models, key=lambda candidate: self._model_score(candidate.model_id))
        return None

    def _discover_model(self) -> _DiscoveredModel:
        if self._selected_model is not None:
            return self._selected_model

        discovered_models, errors = self._list_discovered_models()
        selected_model = self._resolve_explicit_model(discovered_models)
        if selected_model is None:
            selected_model = self._resolve_auto_model(discovered_models)
        if selected_model is not None:
            self._selected_model = selected_model
            return selected_model

        if errors:
            error_summary = "; ".join(errors)
            message = (
                "Unable to discover a local OpenAI-compatible OCR endpoint for "
                f"'{self._model_pattern}'. {error_summary}"
            )
            raise LocalOcrExecutorError(message)
        message = (
            f"No local model matching '{self._model_pattern}' was found "
            "on the discovered endpoints."
        )
        raise LocalOcrExecutorError(message)

    @staticmethod
    def _encode_image_attachment(attachment: GeminiAttachment) -> JsonDict:
        if not attachment.mime_type.startswith("image/"):
            message = f"Local OCR only supports image attachments. Received {attachment.mime_type}."
            raise LocalOcrExecutorError(message)
        encoded = base64.b64encode(attachment.data).decode("ascii")
        return {
            "type": "image_url",
            "image_url": {
                "url": f"data:{attachment.mime_type};base64,{encoded}",
            },
        }

    @staticmethod
    def _extract_response_text(payload: JsonDict) -> str:
        try:
            content = payload["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            message = "Local OCR returned an unexpected chat-completions payload."
            raise LocalOcrExecutorError(message) from exc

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
        message = "Local OCR response did not contain text content."
        raise LocalOcrExecutorError(message)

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
        message = "Local OCR response did not contain a JSON object."
        raise LocalOcrExecutorError(message)

    def generate_structured(
        self,
        *,
        prompt: str,
        response_model: type[T],
        system_instruction: str,
        attachments: list[GeminiAttachment],
    ) -> T:
        """Run OCR against the selected local model and parse JSON into `response_model`."""
        selected_model = self._discover_model()
        schema = response_model.model_json_schema(by_alias=True)
        user_content: list[JsonDict] = [
            {
                "type": "text",
                "text": (
                    f"{prompt}\n\n"
                    "Return only valid JSON for this schema:\n"
                    f"{json.dumps(schema, indent=2)}"
                ),
            }
        ]
        user_content.extend(self._encode_image_attachment(attachment) for attachment in attachments)
        payload = {
            "model": selected_model.model_id,
            "messages": [
                {"role": "system", "content": system_instruction},
                {"role": "user", "content": user_content},
            ],
            "temperature": 0.0,
            "max_tokens": 8_192,
            "response_format": {"type": "json_object"},
        }
        response_payload = self._request_json(
            "POST",
            f"{selected_model.base_url}/chat/completions",
            payload,
        )
        response_text = self._extract_response_text(response_payload)
        parsed_payload = json.loads(self._extract_json_text(response_text))
        return response_model.model_validate(parsed_payload)
