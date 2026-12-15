"""Tier 1: Opaque-box feature coverage E2E tests (48 tests; 6 per feature F1-F8)."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.tier1

ALLOWED_PLUGIN_KEYS = {
    "name",
    "description",
    "logo",
    "suggestedPrompts",
    "displayName",
    "version",
    "author",
    "homepage",
    "repository",
    "disabled",
}
RESERVED_AGENT_NAMES = {"self", "browser", "research", "deepagent", "review-agent"}


def _clean_base_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if not k.startswith("FAKE_CODEX_")}


def _resolved_bin_from_doctor(data: dict[str, Any]) -> str | None:
    for key in ("codex_bin", "codex_path", "binary", "binary_path", "path"):
        val = data.get(key)
        if isinstance(val, str) and val:
            return val
    return None


# ===========================================================================
# F1 — codex Binary & Health Discovery (Tier 1)
# ===========================================================================


def test_t1_f1_01_doctor_json_prefers_astra_codex_bin(
    run_cli, create_fake_codex, tmp_path: Path
) -> None:
    codex_a = create_fake_codex(tmp_path / "dir_a" / "codex")
    codex_b = create_fake_codex(tmp_path / "dir_b" / "codex")
    env = _clean_base_env()
    env["ASTRA_CODEX_BIN"] = str(codex_a)
    env["PATH"] = f"{codex_b.parent}:/usr/bin:/bin"

    proc = run_cli(["doctor", "--json"], env=env)
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    resolved = _resolved_bin_from_doctor(data)
    assert resolved is not None and Path(resolved).resolve() == codex_a.resolve()
    assert "0.172.0" in str(data.get("version", ""))
    assert data.get("ok") is True


def test_t1_f1_02_doctor_json_falls_back_to_path(
    run_cli, create_fake_codex, tmp_path: Path
) -> None:
    codex_b = create_fake_codex(tmp_path / "dir_b" / "codex")
    env = _clean_base_env()
    env.pop("ASTRA_CODEX_BIN", None)
    env["PATH"] = f"{codex_b.parent}:/usr/bin:/bin"

    proc = run_cli(["doctor", "--json"], env=env)
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    resolved = _resolved_bin_from_doctor(data)
    assert resolved is not None and Path(resolved).resolve() == codex_b.resolve()
    assert data.get("ok") is True


def test_t1_f1_03_doctor_human_readable_output(
    run_cli, fake_codex: Path, make_codex_env
) -> None:
    env = make_codex_env(via="env", codex_bin=fake_codex)
    proc = run_cli(["doctor"], env=env)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip()
    assert str(fake_codex) in proc.stdout or fake_codex.name in proc.stdout
    assert "0.172.0" in proc.stdout
    assert "logged" in (proc.stdout + proc.stderr).lower()
    assert "Traceback (most recent call last)" not in proc.stderr


def test_t1_f1_04_doctor_json_surfaces_logged_out_state(
    run_cli, fake_codex: Path, make_codex_env
) -> None:
    env = make_codex_env(
        via="env",
        codex_bin=fake_codex,
        extra_env={"FAKE_CODEX_LOGGED_IN": "0"},
    )
    proc = run_cli(["doctor", "--json"], env=env)
    assert "Traceback (most recent call last)" not in proc.stderr
    data = json.loads(proc.stdout)
    resolved = _resolved_bin_from_doctor(data)
    assert resolved is not None
    assert "0.172.0" in str(data.get("version", ""))
    assert data.get("ok") is False
    if "logged_in" in data:
        assert data["logged_in"] is False
    assert "not logged in" in json.dumps(data).lower()


@pytest.mark.mcp
def test_t1_f1_05_mcp_astra_health_healthy(
    astra_mcp_bin: Path,
    fake_codex: Path,
    make_codex_env,
    mcp_session,
    extract_tool_payload,
) -> None:
    env = make_codex_env(via="env", codex_bin=fake_codex)
    client = mcp_session([str(astra_mcp_bin)], env=env)
    resp = client.call_tool("astra_health", {})
    assert resp.get("id") is not None
    assert not resp["result"].get("isError", False)
    payload = extract_tool_payload(resp)
    assert payload.get("ok") is True
    resolved = _resolved_bin_from_doctor(payload)
    assert resolved is not None and Path(resolved).resolve() == fake_codex.resolve()
    assert "0.172.0" in str(payload.get("version", ""))


def test_t1_f1_06_run_respects_astra_codex_bin_precedence(
    run_cli, create_fake_codex, tmp_path: Path
) -> None:
    codex_a = create_fake_codex(tmp_path / "dir_a" / "codex")
    codex_b = create_fake_codex(tmp_path / "dir_b" / "codex")
    trace = tmp_path / "trace.json"
    env = _clean_base_env()
    env["ASTRA_CODEX_BIN"] = str(codex_a)
    env["PATH"] = f"{codex_b.parent}:/usr/bin:/bin"
    env["FAKE_CODEX_TRACE_FILE"] = str(trace)

    proc = run_cli(["run", "--json", "ping"], env=env)
    assert proc.returncode == 0, proc.stderr
    assert trace.is_file()
    tr = json.loads(trace.read_text(encoding="utf-8"))
    assert Path(tr["argv"][0]).resolve() == codex_a.resolve()


# ===========================================================================
# F2 — Verified gpt-6.3-astra + max + default service_tier Invocation (Tier 1)
# ===========================================================================


def test_t1_f2_01_run_enforces_model_reasoning_and_fast_flags(
    run_cli, make_codex_env, tmp_path: Path
) -> None:
    trace = tmp_path / "trace.json"
    env = make_codex_env(via="env", trace_file=trace)
    proc = run_cli(["run", "--json", "Check flags"], env=env)
    assert proc.returncode == 0, proc.stderr

    data = json.loads(proc.stdout)
    tr = json.loads(trace.read_text(encoding="utf-8"))
    argv: list[str] = tr["argv"]
    assert "exec" in argv
    assert tr["model"] == "gpt-6.3-astra"
    assert "--fast" not in argv
    assert any("model_reasoning_effort" in c and "max" in c for c in tr["configs"])
    assert any("service_tier" in c and "default" in c for c in tr["configs"])
    assert data["model"] == "gpt-6.3-astra"
    assert data["reasoning_effort"] == "max"
    assert data["speed_tier"] == "default"


def test_t1_f2_02_isolation_flags_in_dry_run_and_exec(
    run_cli, make_codex_env, tmp_path: Path
) -> None:
    trace = tmp_path / "trace.json"
    env = make_codex_env(via="env", trace_file=trace)

    dry = run_cli(["dry-run", "--json", "Trace isolation"], env=env)
    assert dry.returncode == 0, dry.stderr
    dry_cmd = json.loads(dry.stdout)["command"]
    assert not trace.exists()

    live_fake = run_cli(["run", "--json", "Trace isolation"], env=env)
    assert live_fake.returncode == 0, live_fake.stderr
    tr_argv = json.loads(trace.read_text(encoding="utf-8"))["argv"]

    for cmd in (dry_cmd, tr_argv):
        for flag in (
            "--ephemeral",
            "--ignore-user-config",
            "--ignore-rules",
            "--skip-git-repo-check",
            "--color",
            "never",
            "-C",
            "-",
        ):
            assert flag in cmd, f"Missing {flag!r} in {cmd!r}"
        assert ("-s" in cmd or "--sandbox" in cmd) and "read-only" in cmd


def test_t1_f2_03_overrides_ultrafast_and_broken_mcp_in_codex_home(
    run_cli, make_codex_env, tmp_path: Path
) -> None:
    codex_home = tmp_path / "codex_home"
    codex_home.mkdir()
    (codex_home / "config.toml").write_text(
        'service_tier = "ultrafast"\n[mcp_servers.broken]\ncommand = "/nonexistent"\n',
        encoding="utf-8",
    )
    trace = tmp_path / "trace.json"
    env = make_codex_env(via="env", trace_file=trace, codex_home=codex_home)

    proc = run_cli(["run", "--json", "Override config"], env=env)
    assert proc.returncode == 0, proc.stderr
    tr = json.loads(trace.read_text(encoding="utf-8"))
    assert tr["ignore_user_config"] is True
    assert any("service_tier" in c and "default" in c for c in tr["configs"])


@pytest.mark.mcp
def test_t1_f2_04_sandbox_modes_cli_and_mcp_parity(
    run_cli,
    astra_mcp_bin: Path,
    make_codex_env,
    mcp_session,
    extract_tool_payload,
) -> None:
    env = make_codex_env(via="env")
    client = mcp_session([str(astra_mcp_bin)], env=env)
    for mode in ("read-only", "workspace-write", "danger-full-access"):
        cli_proc = run_cli(
            ["run", "--sandbox", mode, "--dry-run", "--json", "hi"], env=env
        )
        assert cli_proc.returncode == 0, cli_proc.stderr
        cli_data = json.loads(cli_proc.stdout)
        assert cli_data["ok"] is True
        assert mode in cli_data["command"]
        assert "-s" in cli_data["command"] or "--sandbox" in cli_data["command"]

        mcp_resp = client.call_tool(
            "delegate_to_astra",
            {"prompt": "hi", "sandbox": mode, "dry_run": True},
        )
        assert not mcp_resp["result"].get("isError", False)
        mcp_data = extract_tool_payload(mcp_resp)
        assert mcp_data["ok"] is True
        assert mode in mcp_data["command"]
        assert "-s" in mcp_data["command"] or "--sandbox" in mcp_data["command"]


def test_t1_f2_05_non_git_cwd_uses_skip_git_repo_check(
    run_cli, make_codex_env, tmp_path: Path
) -> None:
    non_git = tmp_path / "empty_non_git"
    non_git.mkdir()
    trace = tmp_path / "trace.json"
    env = make_codex_env(via="env", trace_file=trace)

    proc = run_cli(["run", "--cwd", str(non_git), "--json", "non-git check"], env=env)
    assert proc.returncode == 0, proc.stderr
    tr = json.loads(trace.read_text(encoding="utf-8"))
    assert tr["skip_git_repo_check"] is True
    assert Path(tr["cd_dir"]).resolve() == non_git.resolve()


def test_t1_f2_06_speed_tier_fast_and_optional_priority(
    run_cli, make_codex_env, tmp_path: Path
) -> None:
    trace = tmp_path / "trace.json"
    env = make_codex_env(
        via="env", trace_file=trace, extra_env={"FAKE_CODEX_MODE": "success"}
    )
    proc = run_cli(["run", "--json", "fast tier"], env=env)
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    assert data["speed_tier"] == "default"
    assert data["warnings"] == []
    tr = json.loads(trace.read_text(encoding="utf-8"))
    assert any("service_tier" in c and "default" in c for c in tr["configs"])

    help_proc = run_cli(["run", "--help"], env=env)
    if "--speed" in help_proc.stdout:
        trace2 = tmp_path / "trace_priority.json"
        env2 = make_codex_env(via="env", trace_file=trace2)
        p2 = run_cli(["run", "--speed", "priority", "--json", "prio"], env=env2)
        assert p2.returncode == 0, p2.stderr
        assert json.loads(p2.stdout)["speed_tier"] == "priority"


# ===========================================================================
# F3 — Clean Stdin Prompt & Dual Output Capture (Tier 1)
# ===========================================================================


def test_t1_f3_01_positional_prompt_delivered_via_stdin(
    run_cli, make_codex_env, tmp_path: Path
) -> None:
    trace = tmp_path / "trace.json"
    env = make_codex_env(
        via="env",
        trace_file=trace,
        extra_env={"FAKE_CODEX_ANSWER": "Positional OK"},
    )
    proc = run_cli(["run", "--json", "Explain topic A"], env=env)
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    tr = json.loads(trace.read_text(encoding="utf-8"))
    assert tr["argv"][-1] == "-"
    assert "Explain topic A" in tr["stdin"]
    assert "Explain topic A" not in tr["argv"]
    assert "Positional OK" in data["answer"]


def test_t1_f3_02_prompt_file_delivery(
    run_cli, make_codex_env, tmp_path: Path
) -> None:
    pfile = tmp_path / "prompt.txt"
    pfile.write_text("Prompt from file line 1\nline 2", encoding="utf-8")
    trace = tmp_path / "trace.json"
    env = make_codex_env(
        via="env",
        trace_file=trace,
        extra_env={"FAKE_CODEX_ANSWER": "FilePromptOK"},
    )
    proc = run_cli(["run", "--prompt-file", str(pfile), "--json"], env=env)
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    tr = json.loads(trace.read_text(encoding="utf-8"))
    assert "Prompt from file line 1\nline 2" in tr["stdin"]
    assert data["ok"] is True
    assert data["answer"] == "FilePromptOK"


def test_t1_f3_03_piped_stdin_prompt_delivery(
    run_cli, make_codex_env, tmp_path: Path
) -> None:
    trace = tmp_path / "trace.json"
    env = make_codex_env(via="env", trace_file=trace)
    proc = run_cli(["run", "--json"], env=env, input_text="Piped stdin prompt")
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    tr = json.loads(trace.read_text(encoding="utf-8"))
    assert "Piped stdin prompt" in tr["stdin"]
    assert data["ok"] is True


def test_t1_f3_04_dual_capture_thread_id_usage_and_last_message(
    run_cli, make_codex_env, tmp_path: Path
) -> None:
    env = make_codex_env(
        via="env",
        extra_env={
            "FAKE_CODEX_MODE": "success",
            "FAKE_CODEX_ANSWER": "ExactLastMsg",
            "FAKE_CODEX_THREAD_ID": "t-123",
        },
    )
    proc = run_cli(["run", "--json", "check usage"], env=env)
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    assert data["thread_id"] == "t-123"
    assert data["answer"] == "ExactLastMsg"
    assert data["usage"]["output_tokens"] == 20
    assert data["usage"]["reasoning_output_tokens"] == 12


def test_t1_f3_05_output_schema_forwarding_and_json_answer(
    run_cli, make_codex_env, tmp_path: Path
) -> None:
    schema = {
        "type": "object",
        "properties": {"answer": {"type": "integer"}},
        "required": ["answer"],
        "additionalProperties": False,
    }
    schema_file = tmp_path / "schema.json"
    schema_file.write_text(json.dumps(schema), encoding="utf-8")
    trace = tmp_path / "trace.json"
    env = make_codex_env(
        via="env",
        trace_file=trace,
        extra_env={"FAKE_CODEX_MODE": "json_schema"},
    )
    proc = run_cli(
        ["run", "--output-schema", str(schema_file), "--json", "2+2"], env=env
    )
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    tr = json.loads(trace.read_text(encoding="utf-8"))
    assert "--output-schema" in tr["argv"]
    assert tr["output_schema_json"] == schema
    assert json.loads(data["answer"]) == {"answer": 4}


def test_t1_f3_06_reasoning_and_command_items_do_not_leak_into_answer(
    run_cli, make_codex_env
) -> None:
    env = make_codex_env(
        via="env",
        extra_env={
            "FAKE_CODEX_MODE": "success",
            "FAKE_CODEX_ANSWER": "Final answer only",
        },
    )
    proc = run_cli(["run", "--json", "filter items"], env=env)
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    assert data["answer"] == "Final answer only"
    assert "thinking..." not in data["answer"]


# ===========================================================================
# F4 — Exit Code, Warning & Timeout Surfacing (Tier 1)
# ===========================================================================


def test_t1_f4_01_non_fatal_jsonl_warning_preserves_exit_zero(
    run_cli, make_codex_env
) -> None:
    env = make_codex_env(
        via="env",
        extra_env={
            "FAKE_CODEX_MODE": "warning_tier",
            "FAKE_CODEX_ANSWER": "Done with warning",
        },
    )
    proc = run_cli(["run", "--json", "warn test"], env=env)
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    assert data["ok"] is True
    assert data["answer"] == "Done with warning"
    assert len(data["warnings"]) >= 1
    assert any("ultrafast" in w.lower() or "service tier" in w.lower() for w in data["warnings"])


def test_t1_f4_02_turn_failed_surfaces_error_with_empty_stderr(
    run_cli, make_codex_env
) -> None:
    env = make_codex_env(
        via="env",
        extra_env={"FAKE_CODEX_MODE": "turn_failed"},
    )
    proc = run_cli(["run", "--json", "fail test"], env=env)
    assert proc.returncode == 1
    data = json.loads(proc.stdout)
    assert data["ok"] is False
    assert data["exit_code"] == 1
    assert "Simulated model failure" in (data.get("error") or "")


def test_t1_f4_03_stderr_fail_surfaces_stderr_diagnostic(
    run_cli, make_codex_env
) -> None:
    env = make_codex_env(
        via="env",
        extra_env={
            "FAKE_CODEX_MODE": "stderr_fail",
            "FAKE_CODEX_EXIT_CODE": "1",
            "FAKE_CODEX_STDERR": "Error: No such file or directory (os error 2)",
        },
    )
    proc = run_cli(["run", "--json", "bad cwd"], env=env)
    assert proc.returncode == 1
    data = json.loads(proc.stdout)
    assert data["ok"] is False
    assert data["exit_code"] == 1
    combined = f"{data.get('error') or ''} {data.get('stderr') or ''}"
    assert "No such file or directory" in combined


def test_t1_f4_04_unknown_cli_flag_exits_2_without_invoking_codex(
    run_cli, make_codex_env, tmp_path: Path
) -> None:
    trace = tmp_path / "trace.json"
    env = make_codex_env(via="env", trace_file=trace)
    proc = run_cli(["run", "--unknown-flag-xyz", "hi"], env=env)
    assert proc.returncode == 2
    assert proc.stderr.strip()
    assert not trace.exists()


def test_t1_f4_05_timeout_kills_process_and_returns_124(
    run_cli, make_codex_env
) -> None:
    env = make_codex_env(
        via="env",
        extra_env={"FAKE_CODEX_MODE": "sleep", "FAKE_CODEX_SLEEP_SEC": "30"},
    )
    import time

    t0 = time.monotonic()
    proc = run_cli(["run", "--timeout", "1", "--json", "hang"], env=env, timeout=10.0)
    elapsed = time.monotonic() - t0
    assert elapsed < 5.0
    assert proc.returncode == 124
    data = json.loads(proc.stdout)
    assert data["ok"] is False
    assert data["timed_out"] is True
    assert data["exit_code"] in (None, 124)


def test_t1_f4_06_human_failure_output_has_no_traceback(
    run_cli, make_codex_env
) -> None:
    env = make_codex_env(
        via="env",
        extra_env={"FAKE_CODEX_MODE": "turn_failed"},
    )
    proc = run_cli(["run", "fail human"], env=env)
    assert proc.returncode == 1
    combined = proc.stdout + proc.stderr
    assert combined.strip()
    assert "Traceback (most recent call last)" not in combined


# ===========================================================================
# F5 — Structured Delegation Engine (Tier 1)
# ===========================================================================


def test_t1_f5_01_all_five_delegation_modes_and_distinct_framing(
    run_cli, make_codex_env, tmp_path: Path
) -> None:
    stdins: dict[str, str] = {}
    task_text = "Analyze and structure this task carefully."
    for mode in ("design", "explore", "math_derivation", "review", "general"):
        trace = tmp_path / f"trace_{mode}.json"
        env = make_codex_env(via="env", trace_file=trace)
        proc = run_cli(["run", "--mode", mode, "--json", task_text], env=env)
        assert proc.returncode == 0, f"{mode} failed: {proc.stderr}"
        data = json.loads(proc.stdout)
        assert data["mode"] == mode
        tr = json.loads(trace.read_text(encoding="utf-8"))
        assert task_text in tr["stdin"]
        stdins[mode] = tr["stdin"]
    assert len(set(stdins.values())) == 5


def test_t1_f5_02_multiple_context_files_attached(
    run_cli, make_codex_env, tmp_path: Path
) -> None:
    ctx1 = tmp_path / "code.py"
    ctx2 = tmp_path / "proof.txt"
    ctx1.write_text("def foo(): return 1", encoding="utf-8")
    ctx2.write_text("Theorem: 1+1=2", encoding="utf-8")
    trace = tmp_path / "trace.json"
    env = make_codex_env(via="env", trace_file=trace)

    proc = run_cli(
        [
            "run",
            "--mode",
            "review",
            "--context-file",
            str(ctx1),
            "--context-file",
            str(ctx2),
            "--json",
            "Review both",
        ],
        env=env,
    )
    assert proc.returncode == 0, proc.stderr
    tr = json.loads(trace.read_text(encoding="utf-8"))
    assert "Review both" in tr["stdin"]
    assert str(ctx1) in tr["stdin"] or "def foo(): return 1" in tr["stdin"]
    assert str(ctx2) in tr["stdin"] or "Theorem: 1+1=2" in tr["stdin"]


def test_t1_f5_03_delegation_result_json_contract_fields(
    run_cli, make_codex_env
) -> None:
    env = make_codex_env(via="env")
    proc = run_cli(["run", "--mode", "math_derivation", "--json", "Derive Euler"], env=env)
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    expected_keys = {
        "ok",
        "mode",
        "answer",
        "model",
        "reasoning_effort",
        "speed_tier",
        "usage",
        "warnings",
        "error",
        "duration_s",
        "dry_run",
    }
    assert expected_keys.issubset(data.keys())


def test_t1_f5_04_markdown_renderer_output(
    run_cli, make_codex_env
) -> None:
    env = make_codex_env(
        via="env", extra_env={"FAKE_CODEX_ANSWER": "## Result\n42"}
    )
    proc = run_cli(["run", "--mode", "explore", "Explore"], env=env)
    assert proc.returncode == 0, proc.stderr
    assert "42" in proc.stdout
    assert "explore" in proc.stdout.lower() or "gpt-6.3-astra" in proc.stdout.lower()
    with pytest.raises(json.JSONDecodeError):
        json.loads(proc.stdout)


def test_t1_f5_05_zero_project_hardcoding_in_prompt_or_output(
    run_cli, make_codex_env, tmp_path: Path
) -> None:
    empty_dir = tmp_path / "clean_proj"
    empty_dir.mkdir()
    trace = tmp_path / "trace.json"
    env = make_codex_env(via="env", trace_file=trace)
    proc = run_cli(
        ["run", "--mode", "design", "--cwd", str(empty_dir), "--json", "Design LRU cache"],
        env=env,
        cwd=empty_dir,
    )
    assert proc.returncode == 0, proc.stderr
    tr_stdin = json.loads(trace.read_text(encoding="utf-8"))["stdin"]
    assert "astra-subagent" not in tr_stdin.lower()
    assert str(empty_dir) not in tr_stdin or "Design LRU cache" in tr_stdin


def test_t1_f5_06_combined_mode_context_file_and_output_schema(
    run_cli, make_codex_env, tmp_path: Path
) -> None:
    ctx = tmp_path / "notes.txt"
    ctx.write_text("Equation: E = mc^2", encoding="utf-8")
    schema_file = tmp_path / "schema.json"
    schema_file.write_text(
        json.dumps(
            {
                "type": "object",
                "properties": {"answer": {"type": "integer"}},
                "required": ["answer"],
            }
        ),
        encoding="utf-8",
    )
    trace = tmp_path / "trace.json"
    env = make_codex_env(
        via="env",
        trace_file=trace,
        extra_env={"FAKE_CODEX_MODE": "json_schema"},
    )
    proc = run_cli(
        [
            "run",
            "--mode",
            "math_derivation",
            "--context-file",
            str(ctx),
            "--output-schema",
            str(schema_file),
            "--json",
            "Solve",
        ],
        env=env,
    )
    assert proc.returncode == 0, proc.stderr
    tr = json.loads(trace.read_text(encoding="utf-8"))
    assert "--output-schema" in tr["argv"]
    assert str(ctx) in tr["stdin"] or "Equation: E = mc^2" in tr["stdin"]
    data = json.loads(proc.stdout)
    assert json.loads(data["answer"]) == {"answer": 4}


# ===========================================================================
# F6 — Project-Agnostic CLI & Dry-Run Trace (Tier 1)
# ===========================================================================


def test_t1_f6_01_cli_help_documents_subcommands_and_flags(
    run_cli, make_codex_env
) -> None:
    env = make_codex_env(via="env")
    root_help = run_cli(["--help"], env=env)
    assert root_help.returncode == 0
    for sub in ("run", "dry-run", "doctor"):
        assert sub in root_help.stdout

    run_help = run_cli(["run", "--help"], env=env)
    assert run_help.returncode == 0
    for flag in (
        "--mode",
        "--cwd",
        "--timeout",
        "--sandbox",
        "--context-file",
        "--output-schema",
        "--dry-run",
        "--json",
    ):
        assert flag in run_help.stdout

    assert run_cli(["dry-run", "--help"], env=env).returncode == 0
    assert run_cli(["doctor", "--help"], env=env).returncode == 0


def test_t1_f6_02_run_dry_run_skips_codex_execution(
    run_cli, make_codex_env, tmp_path: Path
) -> None:
    trace = tmp_path / "trace.json"
    env = make_codex_env(via="env", trace_file=trace)
    proc = run_cli(["run", "--dry-run", "--json", "dry test"], env=env)
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    assert data["dry_run"] is True
    assert data["ok"] is True
    cmd_str = " ".join(data["command"])
    assert "gpt-6.3-astra" in cmd_str
    assert "max" in cmd_str
    assert "default" in cmd_str
    assert not trace.exists()


def test_t1_f6_03_dry_run_subcommand_alias(
    run_cli, make_codex_env, tmp_path: Path
) -> None:
    trace = tmp_path / "trace.json"
    env = make_codex_env(via="env", trace_file=trace)
    proc = run_cli(
        [
            "dry-run",
            "--mode",
            "design",
            "--sandbox",
            "workspace-write",
            "--timeout",
            "90",
            "--json",
            "alias test",
        ],
        env=env,
    )
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    assert data["dry_run"] is True
    assert data["ok"] is True
    assert data["mode"] == "design"
    cmd_str = " ".join(data["command"])
    assert "workspace-write" in cmd_str
    assert "gpt-6.3-astra" in cmd_str
    assert not trace.exists()


def test_t1_f6_04_python_module_entrypoint_parity(
    astra_python_bin: Path, make_codex_env
) -> None:
    env = make_codex_env(via="env")
    p_doc = subprocess.run(
        [str(astra_python_bin), "-m", "astra_subagent", "doctor", "--json"],
        capture_output=True,
        text=True,
        env=env,
        timeout=20.0,
    )
    assert p_doc.returncode == 0, p_doc.stderr
    assert json.loads(p_doc.stdout)["ok"] is True

    p_dry = subprocess.run(
        [str(astra_python_bin), "-m", "astra_subagent", "dry-run", "--json", "mod test"],
        capture_output=True,
        text=True,
        env=env,
        timeout=20.0,
    )
    assert p_dry.returncode == 0, p_dry.stderr
    d_dry = json.loads(p_dry.stdout)
    assert d_dry["dry_run"] is True
    assert d_dry["ok"] is True


def test_t1_f6_05_dry_run_with_prompt_file(
    run_cli, make_codex_env, tmp_path: Path
) -> None:
    pfile = tmp_path / "prompt.txt"
    pfile.write_text("Dry run prompt file", encoding="utf-8")
    env = make_codex_env(via="env")
    proc = run_cli(["dry-run", "--prompt-file", str(pfile), "--json"], env=env)
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    assert data["dry_run"] is True
    assert data["ok"] is True
    assert data["command"][-1] == "-"


def test_t1_f6_06_default_cwd_tracks_caller_working_directory(
    run_cli, make_codex_env, tmp_path: Path
) -> None:
    caller_dir = tmp_path / "unrelated_caller_cwd"
    caller_dir.mkdir()
    trace = tmp_path / "trace.json"
    env = make_codex_env(via="env", trace_file=trace)
    proc = run_cli(["run", "--json", "cwd test"], env=env, cwd=caller_dir)
    assert proc.returncode == 0, proc.stderr
    tr = json.loads(trace.read_text(encoding="utf-8"))
    assert Path(tr["cd_dir"]).resolve() == caller_dir.resolve()


# ===========================================================================
# F7 — Stdio MCP Server (astra-subagent-mcp) (Tier 1)
# ===========================================================================


@pytest.mark.mcp
def test_t1_f7_01_mcp_initialize_and_tools_list(
    astra_mcp_bin: Path, make_codex_env, mcp_session
) -> None:
    env = make_codex_env(via="env")
    client = mcp_session([str(astra_mcp_bin)], env=env, auto_init=False)
    init_res = client.initialize(protocol_version="2024-11-05")
    assert "capabilities" in init_res
    tools = client.list_tools()
    by_name = {t["name"]: t for t in tools}
    assert "delegate_to_astra" in by_name
    assert "astra_health" in by_name
    schema = by_name["delegate_to_astra"]["inputSchema"]
    assert "prompt" in schema.get("required", [])
    props = schema.get("properties", {})
    for param in ("prompt", "mode", "cwd", "context_files", "timeout_s", "sandbox", "dry_run"):
        assert param in props


@pytest.mark.mcp
def test_t1_f7_02_mcp_astra_health_tool_call(
    astra_mcp_bin: Path, fake_codex: Path, make_codex_env, mcp_session, extract_tool_payload
) -> None:
    env = make_codex_env(via="env", codex_bin=fake_codex)
    client = mcp_session([str(astra_mcp_bin)], env=env)
    resp = client.call_tool("astra_health", {})
    payload = extract_tool_payload(resp)
    assert payload.get("ok") is True
    assert "0.172.0" in str(payload.get("version", ""))
    resolved = _resolved_bin_from_doctor(payload)
    assert resolved is not None and Path(resolved).resolve() == fake_codex.resolve()


@pytest.mark.mcp
def test_t1_f7_03_mcp_delegate_to_astra_dry_run(
    astra_mcp_bin: Path, make_codex_env, mcp_session, extract_tool_payload, tmp_path: Path
) -> None:
    trace = tmp_path / "trace.json"
    env = make_codex_env(via="env", trace_file=trace)
    client = mcp_session([str(astra_mcp_bin)], env=env)
    resp = client.call_tool(
        "delegate_to_astra",
        {"prompt": "dry mcp", "dry_run": True, "mode": "explore"},
    )
    assert not resp["result"].get("isError", False)
    payload = extract_tool_payload(resp)
    assert payload["dry_run"] is True
    assert payload["ok"] is True
    assert payload["mode"] == "explore"
    assert "gpt-6.3-astra" in " ".join(payload["command"])
    assert not trace.exists()


@pytest.mark.mcp
def test_t1_f7_04_mcp_delegate_to_astra_full_execution(
    astra_mcp_bin: Path, make_codex_env, mcp_session, extract_tool_payload, tmp_path: Path
) -> None:
    work_dir = tmp_path / "mcp_work"
    work_dir.mkdir()
    ctx = tmp_path / "ctx1.txt"
    ctx.write_text("x is real", encoding="utf-8")
    trace = tmp_path / "trace.json"
    env = make_codex_env(via="env", trace_file=trace)
    client = mcp_session([str(astra_mcp_bin)], env=env)

    resp = client.call_tool(
        "delegate_to_astra",
        {
            "prompt": "Solve x^2=4",
            "mode": "math_derivation",
            "cwd": str(work_dir),
            "context_files": [str(ctx)],
            "timeout_s": 30,
            "sandbox": "read-only",
        },
    )
    assert not resp["result"].get("isError", False)
    payload = extract_tool_payload(resp)
    assert payload["ok"] is True
    assert payload["answer"]
    assert payload["thread_id"]
    assert payload["usage"]
    tr = json.loads(trace.read_text(encoding="utf-8"))
    assert Path(tr["cd_dir"]).resolve() == work_dir.resolve()
    assert tr["sandbox"] == "read-only"
    assert tr["model"] == "gpt-6.3-astra"
    assert "Solve x^2=4" in tr["stdin"]
    assert str(ctx) in tr["stdin"] or "x is real" in tr["stdin"]


@pytest.mark.mcp
def test_t1_f7_05_mcp_sequential_calls_on_single_session(
    astra_mcp_bin: Path, make_codex_env, mcp_session, extract_tool_payload
) -> None:
    env = make_codex_env(via="env")
    client = mcp_session([str(astra_mcp_bin)], env=env)
    r2 = client.call_tool("astra_health", {}, req_id=2)
    r3 = client.call_tool("delegate_to_astra", {"prompt": "D", "mode": "design"}, req_id=3)
    r4 = client.call_tool("delegate_to_astra", {"prompt": "R", "mode": "review"}, req_id=4)
    assert r2["id"] == 2 and extract_tool_payload(r2)["ok"] is True
    p3 = extract_tool_payload(r3)
    p4 = extract_tool_payload(r4)
    assert r3["id"] == 3 and p3["ok"] is True and p3["mode"] == "design"
    assert r4["id"] == 4 and p4["ok"] is True and p4["mode"] == "review"


@pytest.mark.mcp
def test_t1_f7_06_mcp_stdout_clean_under_codex_stderr_and_warnings(
    astra_mcp_bin: Path, make_codex_env, mcp_session, extract_tool_payload
) -> None:
    env = make_codex_env(
        via="env",
        extra_env={
            "FAKE_CODEX_MODE": "warning_tier",
            "FAKE_CODEX_STDERR": "noisy diagnostic line to stderr",
        },
    )
    client = mcp_session([str(astra_mcp_bin)], env=env)
    resp = client.call_tool("delegate_to_astra", {"prompt": "check wire"})
    payload = extract_tool_payload(resp)
    assert payload["ok"] is True
    assert len(payload["warnings"]) >= 1
    for raw in client.raw_stdout_lines:
        assert isinstance(json.loads(raw.strip()), dict)


# ===========================================================================
# F8 — Global Antigravity Plugin & Subagent Descriptor (Tier 1)
# ===========================================================================


@pytest.mark.plugin
def test_t1_f8_01_plugin_json_schema_and_uniqueness(plugin_dir: Path) -> None:
    pj_path = plugin_dir / "plugin.json"
    assert pj_path.is_file()
    pj = json.loads(pj_path.read_text(encoding="utf-8"))
    assert pj["name"] == "astra-subagent"
    assert set(pj.keys()).issubset(ALLOWED_PLUGIN_KEYS)
    assert isinstance(pj.get("displayName"), str) and pj["displayName"].strip()
    assert isinstance(pj.get("description"), str) and pj["description"].strip()
    assert isinstance(pj.get("version"), str) and pj["version"].strip()
    assert pj.get("disabled", False) is False
    prompts = pj.get("suggestedPrompts", [])
    assert 1 <= len(prompts) <= 3
    assert all(isinstance(p, str) and p.strip() for p in prompts)

    parent_dir = plugin_dir.parent
    for sibling in parent_dir.iterdir():
        if sibling == plugin_dir or not sibling.is_dir():
            continue
        sib_pj = sibling / "plugin.json"
        if sib_pj.is_file():
            sib_data = json.loads(sib_pj.read_text(encoding="utf-8"))
            assert sib_data.get("name") != "astra-subagent"


@pytest.mark.plugin
def test_t1_f8_02_plugin_mcp_config_valid_and_non_colliding(
    plugin_dir: Path, astra_mcp_bin: Path
) -> None:
    mc_path = plugin_dir / "mcp_config.json"
    assert mc_path.is_file()
    mc = json.loads(mc_path.read_text(encoding="utf-8"))
    servers = mc.get("mcpServers", {})
    assert "astra-subagent" in servers
    entry = servers["astra-subagent"]
    assert Path(entry["command"]).resolve() == astra_mcp_bin.resolve()
    assert entry.get("args", []) == []
    assert os.access(entry["command"], os.X_OK)

    global_mc = Path.home() / ".gemini" / "config" / "mcp_config.json"
    if global_mc.is_file():
        gdata = json.loads(global_mc.read_text(encoding="utf-8"))
        assert "astra-subagent" not in gdata.get("mcpServers", {})


@pytest.mark.plugin
def test_t1_f8_03_skill_markdown_frontmatter_and_references(
    plugin_dir: Path, parse_frontmatter
) -> None:
    skill_md = plugin_dir / "skills" / "astra-6-3-max" / "SKILL.md"
    assert skill_md.is_file()
    fm, body = parse_frontmatter(skill_md.read_text(encoding="utf-8"))
    assert fm.get("name") == "astra-6-3-max"
    assert isinstance(fm.get("description"), str) and fm["description"].strip()
    assert "delegate_to_astra" in body
    assert "astra_health" in body
    assert "delegate.sh" in body
    for mode in ("design", "explore", "math_derivation", "review"):
        assert mode in body


@pytest.mark.plugin
def test_t1_f8_04_plugin_delegate_script_executes_dry_run_and_run(
    plugin_dir: Path, make_codex_env, tmp_path: Path
) -> None:
    script = plugin_dir / "skills" / "astra-6-3-max" / "scripts" / "delegate.sh"
    assert script.is_file()
    assert os.access(script, os.X_OK)
    first_line = script.read_text(encoding="utf-8").splitlines()[0]
    assert first_line.startswith("#!")

    caller = tmp_path / "caller_dir"
    caller.mkdir()
    env = make_codex_env(via="env")

    p_dry = subprocess.run(
        [str(script), "--dry-run", "--json", "script test"],
        capture_output=True,
        text=True,
        env=env,
        cwd=caller,
        timeout=20.0,
    )
    assert p_dry.returncode == 0, p_dry.stderr
    d_dry = json.loads(p_dry.stdout)
    assert d_dry["ok"] is True and d_dry["dry_run"] is True

    p_run = subprocess.run(
        [str(script), "--json", "script run"],
        capture_output=True,
        text=True,
        env=env,
        cwd=caller,
        timeout=20.0,
    )
    assert p_run.returncode == 0, p_run.stderr
    d_run = json.loads(p_run.stdout)
    assert d_run["ok"] is True


@pytest.mark.plugin
def test_t1_f8_05_agent_descriptor_frontmatter_valid(
    plugin_dir: Path, parse_frontmatter
) -> None:
    agent_md = plugin_dir / "agents" / "astra-6-3-max.md"
    assert agent_md.is_file()
    fm, body = parse_frontmatter(agent_md.read_text(encoding="utf-8"))
    name = fm.get("name")
    assert isinstance(name, str) and name.strip()
    assert name not in RESERVED_AGENT_NAMES
    assert isinstance(fm.get("description"), str) and fm["description"].strip()
    assert fm.get("subagent") is True
    assert fm.get("mainAgent") is False
    assert fm.get("inheritMcp") is True
    tools = fm.get("tools") or []
    assert "call_mcp_tool" not in tools
    assert not any(str(t).startswith("mcp_") for t in tools)
    assert "astra" in body.lower() and "6.3" in body


@pytest.mark.plugin
def test_t1_f8_06_readmes_and_plugin_free_of_project_hardcoding(
    plugin_dir: Path, astra_repo_dir: Path
) -> None:
    plugin_readme = plugin_dir / "README.md"
    repo_readme = astra_repo_dir / "README.md"
    assert plugin_readme.is_file() and plugin_readme.read_text(encoding="utf-8").strip()
    assert repo_readme.is_file() and repo_readme.read_text(encoding="utf-8").strip()

    for readme in (plugin_readme, repo_readme):
        text = readme.read_text(encoding="utf-8")
        assert "gpt-6.3-astra" in text
        assert "max" in text.lower()
        assert "default" in text.lower()

    for path in plugin_dir.rglob("*"):
        if path.is_file():
            content = path.read_text(encoding="utf-8", errors="ignore")
            assert "my-private-project" not in content.lower(), f"Hardcoded project found in {path}"
