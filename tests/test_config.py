"""Tests for astra_subagent.config."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from astra_subagent import config as config_mod
from astra_subagent.config import AstraConfig, config_from_env, resolve_codex_bin


def test_astra_config_defaults() -> None:
    cfg = AstraConfig()
    assert cfg.model == "gpt-6.3-astra"
    assert cfg.reasoning_effort == "max"
    assert cfg.speed_tier == "default"
    assert cfg.sandbox == "read-only"
    assert cfg.timeout_s is None
    assert cfg.ephemeral is True
    assert cfg.ignore_user_config is True
    assert cfg.ignore_rules is True
    assert cfg.skip_git_repo_check is True
    assert cfg.codex_bin is None


def test_astra_config_validation_rejections() -> None:
    with pytest.raises(ValidationError):
        AstraConfig(timeout_s=0)
    with pytest.raises(ValidationError):
        AstraConfig(timeout_s=-5.0)
    with pytest.raises(ValidationError):
        AstraConfig(model="   ")
    with pytest.raises(ValidationError):
        AstraConfig(speed_tier="ultrafast")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        AstraConfig(sandbox="root")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        AstraConfig(reasoning_effort="extreme")  # type: ignore[arg-type]


def test_resolve_codex_bin_precedence_and_non_empty_invalid_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    explicit_bin = tmp_path / "explicit-codex"
    explicit_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    explicit_bin.chmod(0o755)

    env_bin = tmp_path / "env-codex"
    env_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    env_bin.chmod(0o755)

    path_dir = tmp_path / "bin"
    path_dir.mkdir()
    path_bin = path_dir / "codex"
    path_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    path_bin.chmod(0o755)

    fallback_bin = tmp_path / "fallback-codex"
    fallback_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fallback_bin.chmod(0o755)

    monkeypatch.setattr(config_mod, "FALLBACK_CODEX_PATHS", (str(fallback_bin),))
    monkeypatch.setenv("PATH", str(path_dir))
    monkeypatch.setenv("ASTRA_CODEX_BIN", str(env_bin))

    # 1. Explicit wins over env and PATH
    assert resolve_codex_bin(str(explicit_bin)) == str(explicit_bin)

    # 2. Env wins over PATH
    assert resolve_codex_bin() == str(env_bin)

    # 3. Empty/whitespace ASTRA_CODEX_BIN falls back to PATH
    monkeypatch.setenv("ASTRA_CODEX_BIN", "   ")
    assert resolve_codex_bin() == str(path_bin)

    # 4. Missing PATH falls back to FALLBACK_CODEX_PATHS
    monkeypatch.setenv("PATH", str(tmp_path / "empty_path"))
    assert resolve_codex_bin() == str(fallback_bin)

    # 5. Non-empty invalid ASTRA_CODEX_BIN raises FileNotFoundError (no silent fallback)
    monkeypatch.setenv("ASTRA_CODEX_BIN", str(tmp_path / "does-not-exist"))
    with pytest.raises(FileNotFoundError):
        resolve_codex_bin()

    # 6. Non-empty invalid explicit path raises FileNotFoundError
    monkeypatch.delenv("ASTRA_CODEX_BIN", raising=False)
    with pytest.raises(FileNotFoundError):
        resolve_codex_bin(str(tmp_path / "bad-explicit"))


def test_resolve_codex_bin_rejects_non_executable_and_directory(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    non_exec = tmp_path / "non-exec-codex"
    non_exec.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    non_exec.chmod(0o644)

    monkeypatch.setenv("ASTRA_CODEX_BIN", str(non_exec))
    with pytest.raises(FileNotFoundError):
        resolve_codex_bin()

    subdir = tmp_path / "codex_dir"
    subdir.mkdir()
    monkeypatch.setenv("ASTRA_CODEX_BIN", str(subdir))
    with pytest.raises(FileNotFoundError):
        resolve_codex_bin()


def test_config_from_env_and_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ASTRA_CODEX_BIN", "/custom/codex")
    monkeypatch.setenv("ASTRA_MODEL", "gpt-6.3-astra")
    monkeypatch.setenv("ASTRA_REASONING_EFFORT", "high")
    monkeypatch.setenv("ASTRA_SPEED_TIER", "priority")
    monkeypatch.setenv("ASTRA_SANDBOX", "workspace-write")
    monkeypatch.setenv("ASTRA_TIMEOUT_S", "45.5")
    monkeypatch.setenv("ASTRA_IGNORE_USER_CONFIG", "false")
    monkeypatch.setenv("ASTRA_EPHEMERAL", "0")

    cfg = config_from_env()
    assert cfg.codex_bin == "/custom/codex"
    assert cfg.reasoning_effort == "high"
    assert cfg.speed_tier == "priority"
    assert cfg.sandbox == "workspace-write"
    assert cfg.timeout_s == 45.5
    assert cfg.ignore_user_config is False
    assert cfg.ephemeral is False

    # None overrides do not clobber env values; explicit overrides take precedence
    cfg2 = config_from_env(codex_bin=None, timeout_s=12.0, speed_tier="fast")
    assert cfg2.codex_bin == "/custom/codex"
    assert cfg2.timeout_s == 12.0
    assert cfg2.speed_tier == "fast"

    monkeypatch.setenv("ASTRA_TIMEOUT_S", "not-a-float")
    with pytest.raises(ValueError, match="ASTRA_TIMEOUT_S"):
        config_from_env()

    monkeypatch.setenv("ASTRA_TIMEOUT_S", "10")
    monkeypatch.setenv("ASTRA_IGNORE_USER_CONFIG", "maybe")
    with pytest.raises(ValueError, match="ASTRA_IGNORE_USER_CONFIG"):
        config_from_env()


def test_json_config_file_precedence_and_cli_helpers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import json

    from astra_subagent.cli import main as cli_main
    from astra_subagent.config import init_config, set_config_value, unset_config_value

    for var in (
        "ASTRA_MODEL",
        "ASTRA_REASONING_EFFORT",
        "ASTRA_SPEED_TIER",
        "ASTRA_SANDBOX",
        "ASTRA_TIMEOUT_S",
        "ASTRA_CODEX_BIN",
        "ASTRA_CONFIG_FILE",
    ):
        monkeypatch.delenv(var, raising=False)

    cfg_file = tmp_path / "config.json"
    init_config(cfg_file)
    set_config_value("model", "gpt-5.4", cfg_file)
    set_config_value("reasoning_effort", "high", cfg_file)
    set_config_value("timeout_s", "180", cfg_file)

    monkeypatch.setenv("ASTRA_CONFIG_FILE", str(cfg_file))
    cfg = config_from_env()
    assert cfg.model == "gpt-5.4"
    assert cfg.reasoning_effort == "high"
    assert cfg.timeout_s == 180.0

    # Environment variable overrides config.json
    monkeypatch.setenv("ASTRA_MODEL", "gpt-6.3-astra")
    assert config_from_env().model == "gpt-6.3-astra"

    # Explicit override beats both
    assert config_from_env(model="custom-model").model == "custom-model"

    # Unset reverts key back to default
    monkeypatch.delenv("ASTRA_MODEL", raising=False)
    unset_config_value("model", cfg_file)
    assert config_from_env().model == "gpt-6.3-astra"

    # CLI config & mcp-config commands
    assert cli_main(["config", "--config", str(cfg_file), "show"]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["reasoning_effort"] == "high"

    assert cli_main(["config", "--config", str(cfg_file), "set", "speed_tier", "priority"]) == 0
    assert json.loads(capsys.readouterr().out)["value"] == "priority"

    assert cli_main(["mcp-config", "--client", "codex"]) == 0
    codex_snippet = capsys.readouterr().out
    assert "[mcp_servers.astra-subagent]" in codex_snippet
    assert "startup_timeout_sec = 20" in codex_snippet
    assert "tool_timeout_sec =" in codex_snippet

    # Unlimited timeout via env and config CLI
    monkeypatch.setenv("ASTRA_TIMEOUT_S", "unlimited")
    assert config_from_env().timeout_s is None
    monkeypatch.delenv("ASTRA_TIMEOUT_S", raising=False)
    assert cli_main(["config", "set", "timeout_s", "none", "--config", str(cfg_file)]) == 0
    assert json.loads(capsys.readouterr().out)["value"] is None
    assert config_from_env(config_path=cfg_file).timeout_s is None
