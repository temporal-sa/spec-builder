"""Shared runtime configuration for deployable spec builder components."""

from __future__ import annotations

import os
from pathlib import Path

DEFAULT_RUNTIME_ROOT = Path(".spec_builder_runtime")
DEFAULT_TEMPORAL_ADDRESS = "localhost:7233"
DEFAULT_GUI_HOST = "127.0.0.1"
DEFAULT_GUI_PORT = 8080


def _resolve_path_env(name: str, default: Path) -> Path:
    raw_value = os.getenv(name)
    if raw_value:
        return Path(raw_value).expanduser().resolve()
    return default.expanduser().resolve()


def _resolve_int_env(name: str, default: int) -> int:
    raw_value = os.getenv(name)
    if raw_value is None:
        return default
    try:
        return int(raw_value)
    except ValueError as exc:
        message = f"Environment variable {name} must be an integer. Received: {raw_value!r}"
        raise ValueError(message) from exc


def temporal_address() -> str:
    """Return the Temporal frontend address for the GUI backend and worker."""
    return os.getenv("SPEC_BUILDER_TEMPORAL_ADDRESS", DEFAULT_TEMPORAL_ADDRESS)


def runtime_root() -> Path:
    """Return the shared runtime root used by the GUI and worker."""
    return _resolve_path_env("SPEC_BUILDER_RUNTIME_ROOT", DEFAULT_RUNTIME_ROOT)


def gui_runtime_root() -> Path:
    """Return the GUI metadata and upload storage root."""
    return _resolve_path_env("SPEC_BUILDER_GUI_RUNTIME_ROOT", runtime_root() / "gui")


def managed_outputs_root() -> Path:
    """Return the server-managed export root for completed specs."""
    return _resolve_path_env("SPEC_BUILDER_OUTPUT_ROOT", runtime_root() / "exports")


def frontend_dist_dir(default: Path) -> Path:
    """Return the compiled frontend directory served by the backend."""
    return _resolve_path_env("SPEC_BUILDER_FRONTEND_DIST_DIR", default)


def gui_bind_host() -> str:
    """Return the GUI backend bind host."""
    return os.getenv("SPEC_BUILDER_GUI_HOST", DEFAULT_GUI_HOST)


def gui_bind_port() -> int:
    """Return the GUI backend bind port."""
    return _resolve_int_env("SPEC_BUILDER_GUI_PORT", DEFAULT_GUI_PORT)
