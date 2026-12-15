"""Tests for astra_subagent.codex_runner."""

from __future__ import annotations

import json
import os
import signal
from pathlib import Path

import pytest

from astra_subagent import config as config_mod
from astra_subagent.codex_runner import CodexRunner, parse_jsonl_events
from astra_subagent.config import AstraConfig


def test_build_command_default_and_toggles(tmp_path: Path, fake_codex: Path) -> None:
    runner = CodexRunner(AstraConfig())
    cmd = runner.build_command(
        cwd=tmp_path,
        output_file=tmp_path / "out.txt",
        output_schema_file=tmp_path / "schema.json",
    )
    assert cmd == [
        str(fake_codex),
        "exec",
        "--ephemeral",
        "--ignore-user-config",
        "--ignore-rules",
        "--skip-git-repo-check",
        "-s",
        "read-only",
        "--color",
        "never",
        "--json",
        "-o",
        str(tmp_path / "out.txt"),
        "-C",
        str(tmp_path),
        "--output-schema",
        str(tmp_path / "schema.json"),
        "-m",
        "gpt-6.3-astra",
        "-c",
        'model_reasoning_effort="max"',
        "-c",
        'service_tier="default"',
        "-",
    ]

    toggled_cfg = AstraConfig(
        ephemeral=False,
        ignore_user_config=False,
        ignore_rules=False,
        skip_git_repo_check=False,
        speed_tier="priority",
        sandbox="workspace-write",
    )
    toggled_cmd = CodexRunner(toggled_cfg).build_command(cwd=tmp_path, output_file="last.txt")
    assert "--ephemeral" not in toggled_cmd
    assert "--ignore-user-config" not in toggled_cmd
    assert "--ignore-rules" not in toggled_cmd
    assert "--skip-git-repo-check" not in toggled_cmd
    assert "-s" in toggled_cmd and toggled_cmd[toggled_cmd.index("-s") + 1] == "workspace-write"
    assert 'service_tier="priority"' in toggled_cmd


def test_run_rejects_empty_prompt_before_spawn(fake_codex: Path) -> None:
    runner = CodexRunner(AstraConfig())
    with pytest.raises(ValueError, match="Prompt must not be empty"):
        runner.run("   \n\t  ")


def test_run_dash_unicode_stdin_and_dual_output_capture(
    tmp_path: Path,
    fake_codex: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    record_path = tmp_path / "record.json"
    monkeypatch.setenv("FAKE_CODEX_RECORD_PATH", str(record_path))
    monkeypatch.setenv("FAKE_CODEX_ANSWER", "3*x^2*ln(x) + x^2")

    prompt = "--help\n-V\nCompute ∂/∂x (x³ ln x) with 'quotes' and \"double quotes\""
    runner = CodexRunner(AstraConfig())
    res = runner.run(prompt, cwd=tmp_path)

    assert res.ok is True
    assert res.exit_code == 0
    assert res.timed_out is False
    # Prefers non-empty -o over STREAM_FALLBACK
    assert res.answer == "3*x^2*ln(x) + x^2"
    assert res.thread_id == "thr_ok_1"
    assert res.effective_service_tier == "default"
    assert res.usage["reasoning_output_tokens"] == 13
    assert res.warnings == []
    assert res.error is None

    recorded = json.loads(record_path.read_text(encoding="utf-8"))
    assert recorded["prompt"] == prompt
    assert recorded["parsed"]["cwd"] == str(tmp_path)
    assert 'service_tier="default"' in recorded["parsed"]["config"]
    assert 'model_reasoning_effort="max"' in recorded["parsed"]["config"]


def test_run_fallback_to_agent_message_when_o_file_empty(
    tmp_path: Path,
    fake_codex: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("FAKE_CODEX_MODE", "empty_o_fallback")
    res = CodexRunner().run("hello", cwd=tmp_path)
    assert res.ok is True
    assert res.answer == "FALLBACK_ANSWER"


def test_run_surfaces_warning_and_default_tier_on_exit_zero(
    tmp_path: Path,
    fake_codex: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("FAKE_CODEX_MODE", "warning")
    res = CodexRunner().run("hello", cwd=tmp_path)
    assert res.ok is True
    assert res.exit_code == 0
    assert res.answer == "ANSWER_WITH_WARNING"
    assert res.effective_service_tier == "default"
    assert any("service tier" in w.lower() for w in res.warnings)


def test_run_handles_malformed_jsonl_without_crashing(
    tmp_path: Path,
    fake_codex: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("FAKE_CODEX_MODE", "malformed_jsonl")
    res = CodexRunner().run("hello", cwd=tmp_path)
    assert res.ok is True
    assert res.answer == "ANSWER_AFTER_NOISE"
    assert res.thread_id == "thr_mal_1"
    assert len(res.warnings) == 2
    assert any("Malformed JSONL" in w for w in res.warnings)
    assert any("non-object JSONL" in w for w in res.warnings)


def test_run_surfaces_fail_json_and_exit2_and_bad_cwd(
    tmp_path: Path,
    fake_codex: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("FAKE_CODEX_MODE", "fail_json")
    fail_res = CodexRunner().run("hello", cwd=tmp_path)
    assert fail_res.ok is False
    assert fail_res.exit_code == 1
    assert fail_res.answer == ""
    assert fail_res.error == "Model foo does not exist"

    monkeypatch.setenv("FAKE_CODEX_MODE", "exit2")
    exit2_res = CodexRunner().run("hello", cwd=tmp_path)
    assert exit2_res.ok is False
    assert exit2_res.exit_code == 2
    assert "unexpected argument" in (exit2_res.error or "")

    bad_cwd_res = CodexRunner().run("hello", cwd=tmp_path / "missing_dir")
    assert bad_cwd_res.ok is False
    assert bad_cwd_res.exit_code is None
    assert "does not exist" in (bad_cwd_res.error or "")


def test_run_timeout_kills_process_group_and_recovers_partial_jsonl(
    tmp_path: Path,
    fake_codex: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    child_pid_file = tmp_path / "child.pid"
    monkeypatch.setenv("FAKE_CODEX_MODE", "timeout")
    monkeypatch.setenv("FAKE_CODEX_SLEEP", "10")
    monkeypatch.setenv("FAKE_CODEX_CHILD_PID_FILE", str(child_pid_file))

    res = CodexRunner().run("slow prompt", cwd=tmp_path, timeout_s=0.35)
    assert res.ok is False
    assert res.timed_out is True
    assert res.exit_code is None
    assert "timed out" in (res.error or "").lower()
    assert res.thread_id == "thr_timeout_1"

    if child_pid_file.is_file():
        child_pid = int(child_pid_file.read_text(encoding="utf-8").strip())
        # Verify descendant sleep process was terminated by process-group kill
        try:
            os.kill(child_pid, 0)
        except ProcessLookupError:
            pass
        else:
            os.kill(child_pid, signal.SIGKILL)
            pytest.fail(f"Descendant child PID {child_pid} survived process-group timeout kill")


def test_run_dry_run_spawns_zero_subprocesses(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ASTRA_CODEX_BIN", raising=False)
    monkeypatch.setenv("PATH", str(tmp_path / "no_bin"))
    monkeypatch.setattr(config_mod, "FALLBACK_CODEX_PATHS", (str(tmp_path / "no_fallback"),))

    res = CodexRunner().run("dry prompt", cwd=tmp_path, dry_run=True)
    assert res.ok is True
    assert res.dry_run is True
    assert res.exit_code == 0
    assert res.effective_service_tier is None
    assert res.command[0] == "codex"
    assert res.warnings


def test_check_health_inspects_stderr_and_missing_bin(
    tmp_path: Path,
    fake_codex: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    health_ok = CodexRunner().check_health()
    assert health_ok.ok is True
    assert health_ok.codex_found is True
    assert health_ok.logged_in is True
    assert "Logged in using ChatGPT" in health_ok.login_status
    assert health_ok.version == "codex-cli 0.172.0"

    monkeypatch.setenv("FAKE_CODEX_LOGIN_RC", "1")
    health_out = CodexRunner().check_health()
    assert health_out.ok is False
    assert health_out.codex_found is True
    assert health_out.logged_in is False
    assert "Not logged in" in health_out.login_status

    monkeypatch.setenv("ASTRA_CODEX_BIN", str(tmp_path / "missing"))
    health_missing = CodexRunner().check_health()
    assert health_missing.ok is False
    assert health_missing.codex_found is False
    assert health_missing.error is not None


def test_parse_jsonl_events_handles_multiple_messages() -> None:
    sample = "\n".join(
        [
            json.dumps({"type": "thread.started", "thread_id": "t1"}),
            json.dumps(
                {"type": "item.completed", "item": {"type": "agent_message", "text": "first"}}
            ),
            json.dumps(
                {"type": "item.completed", "item": {"type": "agent_message", "text": "second"}}
            ),
            json.dumps({"type": "turn.completed", "usage": {"input_tokens": 5, "flag": True}}),
        ]
    )
    parsed = parse_jsonl_events(sample)
    assert parsed["thread_id"] == "t1"
    assert parsed["agent_messages"] == ["first", "second"]
    assert parsed["usage"] == {"input_tokens": 5}
