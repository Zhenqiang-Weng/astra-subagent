"""Configuration, JSON config file persistence, and codex binary discovery for astra-subagent.

Precedence (highest to lowest):
1. Explicit CLI flags / programmatic overrides
2. `ASTRA_*` environment variables
3. JSON config file (`$ASTRA_CONFIG_FILE` or `~/.config/astra-subagent/config.json`)
4. `AstraConfig` built-in defaults
"""

from __future__ import annotations

import json
import math
import os
import shutil
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

ReasoningEffort = Literal["low", "medium", "high", "xhigh", "max", "ultra", "persistent"]
SpeedTier = Literal["default", "fast", "priority"]
SandboxMode = Literal["read-only", "workspace-write", "danger-full-access"]

DEFAULT_CONFIG_PATH = Path.home() / ".config" / "astra-subagent" / "config.json"

FALLBACK_CODEX_PATHS: tuple[str, ...] = (
    "/opt/homebrew/bin/codex",
    "/usr/local/bin/codex",
    "/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex",
)

CONFIG_SCHEMA: dict[str, dict[str, Any]] = {
    "model": {
        "type": "str",
        "env": "ASTRA_MODEL",
        "description": "Codex model identifier (default: gpt-6.3-astra).",
    },
    "reasoning_effort": {
        "type": "enum(low|medium|high|xhigh|max|ultra|persistent)",
        "env": "ASTRA_REASONING_EFFORT",
        "description": "Codex model_reasoning_effort setting (default: max).",
    },
    "speed_tier": {
        "type": "enum(default|fast|priority)",
        "env": "ASTRA_SPEED_TIER",
        "description": "Codex service_tier setting (default: default).",
    },
    "sandbox": {
        "type": "enum(read-only|workspace-write|danger-full-access)",
        "env": "ASTRA_SANDBOX",
        "description": "Codex sandbox policy (default: read-only).",
    },
    "timeout_s": {
        "type": "optional_float",
        "env": "ASTRA_TIMEOUT_S",
        "description": (
            "Optional default execution timeout in seconds "
            "(null = no timeout cap; numeric values must be finite and > 0)."
        ),
    },
    "ephemeral": {
        "type": "bool",
        "env": "ASTRA_EPHEMERAL",
        "description": "Pass --ephemeral to codex exec (default: true).",
    },
    "ignore_user_config": {
        "type": "bool",
        "env": "ASTRA_IGNORE_USER_CONFIG",
        "description": "Pass --ignore-user-config to codex exec (default: true).",
    },
    "ignore_rules": {
        "type": "bool",
        "env": "ASTRA_IGNORE_RULES",
        "description": "Pass --ignore-rules to codex exec (default: true).",
    },
    "skip_git_repo_check": {
        "type": "bool",
        "env": "ASTRA_SKIP_GIT_REPO_CHECK",
        "description": "Pass --skip-git-repo-check to codex exec (default: true).",
    },
    "codex_bin": {
        "type": "optional_path",
        "env": "ASTRA_CODEX_BIN",
        "description": "Optional explicit path to the codex binary (auto-discovered if null).",
    },
}


class AstraConfig(BaseModel):
    """Runtime configuration for invoking astra 6.3 max via codex CLI."""

    model: str = "gpt-6.3-astra"
    reasoning_effort: ReasoningEffort = "max"
    speed_tier: SpeedTier = "default"
    sandbox: SandboxMode = "read-only"
    timeout_s: float | None = Field(default=None, gt=0.0, allow_inf_nan=False)
    ephemeral: bool = True
    ignore_user_config: bool = True
    ignore_rules: bool = True
    skip_git_repo_check: bool = True
    codex_bin: str | None = None

    @field_validator("model")
    @classmethod
    def _validate_model(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("model must not be empty")
        return stripped

    @field_validator("codex_bin")
    @classmethod
    def _normalize_codex_bin(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped if stripped else None


def resolve_config_path(config_path: str | Path | None = None) -> Path:
    """Resolve the active JSON config file path."""
    if config_path is not None and str(config_path).strip():
        return Path(config_path).expanduser()
    env_cfg = os.environ.get("ASTRA_CONFIG_FILE", "").strip()
    if env_cfg:
        return Path(env_cfg).expanduser()
    return Path.home() / ".config" / "astra-subagent" / "config.json"


def _read_config_file(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Config file {path} must contain a JSON object")
    return raw


def _is_executable_file(path: str) -> bool:
    return os.path.isfile(path) and os.access(path, os.X_OK)


def _validate_explicit_codex_bin(candidate: str, source: str) -> str:
    expanded = os.path.expanduser(candidate)
    has_sep = (
        os.path.sep in expanded
        or (os.path.altsep is not None and os.path.altsep in expanded)
        or expanded.startswith(".")
    )
    if has_sep:
        if _is_executable_file(expanded):
            return os.path.abspath(expanded)
        raise FileNotFoundError(
            f"Configured codex binary from {source} is not an executable file: {candidate}"
        )
    resolved = shutil.which(expanded)
    if resolved and _is_executable_file(resolved):
        return resolved
    raise FileNotFoundError(
        f"Configured codex binary from {source} was not found on PATH: {candidate}"
    )


def resolve_codex_bin(explicit: str | None = None) -> str:
    """Resolve the local codex executable path.

    Precedence:
    1. Non-empty ``explicit`` argument (raises FileNotFoundError if invalid)
    2. Non-empty ``ASTRA_CODEX_BIN`` env var (raises FileNotFoundError if invalid)
    3. ``shutil.which("codex")``
    4. ``FALLBACK_CODEX_PATHS``
    """
    if explicit is not None and explicit.strip():
        return _validate_explicit_codex_bin(explicit.strip(), "explicit config")

    env_bin = os.environ.get("ASTRA_CODEX_BIN", "")
    if env_bin.strip():
        return _validate_explicit_codex_bin(env_bin.strip(), "ASTRA_CODEX_BIN")

    which_codex = shutil.which("codex")
    if which_codex and _is_executable_file(which_codex):
        return which_codex

    for candidate in FALLBACK_CODEX_PATHS:
        if _is_executable_file(candidate):
            return candidate

    raise FileNotFoundError(
        "Unable to locate an executable 'codex' binary. "
        "Checked ASTRA_CODEX_BIN, PATH, and fallback paths: "
        + ", ".join(FALLBACK_CODEX_PATHS)
    )


def _parse_env_bool(value: str, env_name: str) -> bool:
    normalized = value.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"Invalid boolean value for {env_name}: {value!r}")


def config_from_env(
    base: AstraConfig | None = None,
    *,
    config_path: str | Path | None = None,
    **overrides: Any,
) -> AstraConfig:
    """Construct AstraConfig from base/defaults, config.json, ASTRA_* env vars, and overrides."""
    data: dict[str, Any] = (base or AstraConfig()).model_dump()

    if base is None or config_path is not None:
        cfg_file = resolve_config_path(config_path)
        file_data = _read_config_file(cfg_file)
        for field_name in CONFIG_SCHEMA:
            if field_name in file_data:
                val = file_data[field_name]
                if val is not None or field_name in {"timeout_s", "codex_bin"}:
                    data[field_name] = val

    env_str_map = {
        "ASTRA_CODEX_BIN": "codex_bin",
        "ASTRA_MODEL": "model",
        "ASTRA_REASONING_EFFORT": "reasoning_effort",
        "ASTRA_SPEED_TIER": "speed_tier",
        "ASTRA_SANDBOX": "sandbox",
    }
    for env_name, field_name in env_str_map.items():
        raw = os.environ.get(env_name)
        if raw is not None and raw.strip():
            data[field_name] = raw.strip()

    raw_timeout = os.environ.get("ASTRA_TIMEOUT_S")
    if raw_timeout is not None and raw_timeout.strip():
        stripped_timeout = raw_timeout.strip()
        if stripped_timeout.lower() in {"none", "null", "unlimited", "off"}:
            data["timeout_s"] = None
        else:
            try:
                parsed_timeout = float(stripped_timeout)
            except ValueError as exc:
                raise ValueError(f"Invalid float for ASTRA_TIMEOUT_S: {raw_timeout!r}") from exc
            if not math.isfinite(parsed_timeout) or parsed_timeout <= 0:
                raise ValueError(f"ASTRA_TIMEOUT_S must be finite and > 0: {raw_timeout!r}")
            data["timeout_s"] = parsed_timeout

    env_bool_map = {
        "ASTRA_EPHEMERAL": "ephemeral",
        "ASTRA_IGNORE_USER_CONFIG": "ignore_user_config",
        "ASTRA_IGNORE_RULES": "ignore_rules",
        "ASTRA_SKIP_GIT_REPO_CHECK": "skip_git_repo_check",
    }
    for env_name, field_name in env_bool_map.items():
        raw_bool = os.environ.get(env_name)
        if raw_bool is not None and raw_bool.strip():
            data[field_name] = _parse_env_bool(raw_bool, env_name)

    for key, value in overrides.items():
        if value is not None:
            data[key] = value

    return AstraConfig.model_validate(data)


def save_config_dict(data: dict[str, Any], config_path: str | Path | None = None) -> Path:
    """Atomically write an AstraConfig JSON file."""
    path = resolve_config_path(config_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return path


def init_config(config_path: str | Path | None = None, *, force: bool = False) -> Path:
    """Create a starter ~/.config/astra-subagent/config.json file."""
    path = resolve_config_path(config_path)
    if path.exists() and not force:
        raise FileExistsError(f"Config file already exists at {path} (pass --force to overwrite)")
    return save_config_dict(AstraConfig().model_dump(), path)


def parse_config_value(key: str, raw_value: str) -> Any:
    """Parse and validate a string setting for a known AstraConfig field."""
    if key not in CONFIG_SCHEMA:
        valid = ", ".join(sorted(CONFIG_SCHEMA))
        raise ValueError(f"Unknown config key {key!r}. Valid keys: {valid}")
    kind = CONFIG_SCHEMA[key]["type"]
    stripped = raw_value.strip()
    if kind == "optional_path" and stripped.lower() in ("", "null", "none"):
        return None
    if kind == "optional_float":
        if stripped.lower() in ("", "null", "none", "unlimited", "off"):
            return None
        try:
            val = float(stripped)
        except ValueError as exc:
            raise ValueError(
                f"{key} must be a positive float or 'none', got {raw_value!r}"
            ) from exc
        if not math.isfinite(val) or val <= 0:
            raise ValueError(f"{key} must be finite and > 0, got {raw_value!r}")
        return val
    if kind == "bool":
        return _parse_env_bool(stripped, key)
    if kind == "float":
        try:
            val = float(stripped)
        except ValueError as exc:
            raise ValueError(f"{key} must be a positive float, got {raw_value!r}") from exc
        if not math.isfinite(val) or val <= 0:
            raise ValueError(f"{key} must be finite and > 0, got {raw_value!r}")
        return val
    if not stripped:
        raise ValueError(f"{key!r} cannot be empty")
    return stripped


def set_config_value(
    key: str, raw_value: str, config_path: str | Path | None = None
) -> tuple[Path, Any]:
    """Validate and persist one configuration key in config.json."""
    parsed = parse_config_value(key, raw_value)
    path = resolve_config_path(config_path)
    data = _read_config_file(path) if path.is_file() else AstraConfig().model_dump()
    data[key] = parsed
    # Validate full config via Pydantic before persisting
    validated = AstraConfig.model_validate(data)
    save_config_dict(validated.model_dump(), path)
    return path, getattr(validated, key)


def unset_config_value(key: str, config_path: str | Path | None = None) -> Path:
    """Remove a single key override from config.json."""
    if key not in CONFIG_SCHEMA:
        valid = ", ".join(sorted(CONFIG_SCHEMA))
        raise ValueError(f"Unknown config key {key!r}. Valid keys: {valid}")
    path = resolve_config_path(config_path)
    data = _read_config_file(path) if path.is_file() else {}
    data.pop(key, None)
    return save_config_dict(data, path)
