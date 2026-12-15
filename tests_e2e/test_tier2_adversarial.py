"""Tier 2: Opaque-box boundary, corner, and negative E2E tests (48 tests; 6 per feature)."""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.tier2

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
ALLOWED_MCP_SERVER_KEYS = {
    "command",
    "args",
    "env",
    "cwd",
    "url",
    "serverUrl",
    "type",
    "authProviderType",
    "headers",
    "tools",
    "disabled",
    "variables",
}
CLAUDE_CODE_TOOL_NAMES = {
    "Bash",
    "Edit",
    "MultiEdit",
    "Write",
    "Read",
    "Grep",
    "Glob",
    "WebSearch",
    "WebFetch",
}


def _clean_base_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if not k.startswith("FAKE_CODEX_")}


def _assert_mcp_validation_or_error(resp: dict[str, Any]) -> None:
    if "error" in resp:
        return
    res = resp.get("result")
    assert isinstance(res, dict), f"Unexpected MCP response: {resp!r}"
    if res.get("isError") is True:
        return
    sc = res.get("structuredContent")
    if isinstance(sc, dict) and sc.get("ok") is False:
        return
    content = res.get("content") or []
    if content and isinstance(content[0], dict):
        try:
            parsed = json.loads(content[0].get("text", ""))
            if isinstance(parsed, dict) and parsed.get("ok") is False:
                return
        except json.JSONDecodeError:
            pass
    pytest.fail(f"Expected MCP error or ok=False response, got: {resp!r}")


# ===========================================================================
# F1 — codex Binary & Health Discovery (Tier 2)
# ===========================================================================


def test_t2_f1_01_nonexistent_astra_codex_bin(
    run_cli, make_codex_env
) -> None:
    env = make_codex_env(via="missing")
    doc = run_cli(["doctor", "--json"], env=env)
    assert "Traceback (most recent call last)" not in doc.stderr
    doc_data = json.loads(doc.stdout)
    assert doc_data.get("ok") is False

    run_p = run_cli(["run", "--json", "hi"], env=env)
    assert run_p.returncode != 0
    assert "Traceback (most recent call last)" not in run_p.stderr
    if run_p.stdout.strip().startswith("{"):
        assert json.loads(run_p.stdout).get("ok") is False


def test_t2_f1_02_non_executable_astra_codex_bin_does_not_fallback(
    run_cli, fake_codex: Path, tmp_path: Path
) -> None:
    non_exec = tmp_path / "non_exec_codex"
    non_exec.write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
    non_exec.chmod(0o644)

    env = _clean_base_env()
    env["ASTRA_CODEX_BIN"] = str(non_exec)
    env["PATH"] = f"{fake_codex.parent}:/usr/bin:/bin"

    doc = run_cli(["doctor", "--json"], env=env)
    assert "Traceback (most recent call last)" not in doc.stderr
    assert json.loads(doc.stdout).get("ok") is False

    run_p = run_cli(["run", "--json", "hi"], env=env)
    assert run_p.returncode != 0
    assert "Traceback (most recent call last)" not in run_p.stderr


def test_t2_f1_03_empty_astra_codex_bin_falls_back_to_path(
    run_cli, fake_codex: Path, make_codex_env
) -> None:
    env = make_codex_env(via="unset_empty_env", codex_bin=fake_codex)
    proc = run_cli(["doctor", "--json"], env=env)
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    assert data.get("ok") is True


def test_t2_f1_04_directory_astra_codex_bin_fails_cleanly(
    run_cli, tmp_path: Path
) -> None:
    dir_path = tmp_path / "codex_dir"
    dir_path.mkdir()
    env = _clean_base_env()
    env["ASTRA_CODEX_BIN"] = str(dir_path)
    env["PATH"] = "/usr/bin:/bin"

    doc = run_cli(["doctor", "--json"], env=env)
    assert "IsADirectoryError" not in doc.stderr
    assert "Traceback (most recent call last)" not in doc.stderr
    assert json.loads(doc.stdout).get("ok") is False

    run_p = run_cli(["run", "--json", "hi"], env=env)
    assert run_p.returncode != 0
    assert "IsADirectoryError" not in run_p.stderr


@pytest.mark.mcp
def test_t2_f1_05_hung_login_status_respects_bounded_timeout(
    run_cli, astra_mcp_bin: Path, make_codex_env, mcp_session, extract_tool_payload
) -> None:
    env = make_codex_env(via="env", extra_env={"FAKE_CODEX_LOGIN_SLEEP": "30"})
    t0 = time.monotonic()
    doc = run_cli(["doctor", "--json"], env=env, timeout=20.0)
    elapsed = time.monotonic() - t0
    assert elapsed < 20.0
    assert "Traceback (most recent call last)" not in doc.stderr
    doc_data = json.loads(doc.stdout)
    assert doc_data.get("ok") is False
    if "logged_in" in doc_data:
        assert doc_data["logged_in"] is False

    client = mcp_session([str(astra_mcp_bin)], env=env)
    t1 = time.monotonic()
    resp = client.call_tool("astra_health", {}, timeout=20.0)
    assert (time.monotonic() - t1) < 20.0
    payload = extract_tool_payload(resp)
    assert payload.get("ok") is False
    if "logged_in" in payload:
        assert payload["logged_in"] is False


def test_t2_f1_06_multiline_version_string_handled_cleanly(
    run_cli, make_codex_env
) -> None:
    env = make_codex_env(
        via="env",
        extra_env={"FAKE_CODEX_VERSION": "codex-cli 0.150.0-dev\nEXTRA LINE"},
    )
    doc = run_cli(["doctor", "--json"], env=env)
    assert "Traceback (most recent call last)" not in doc.stderr
    data = json.loads(doc.stdout)
    assert "0.150.0-dev" in str(data.get("version", ""))


# ===========================================================================
# F2 — Verified gpt-6.3-astra + max + fast Invocation (Tier 2)
# ===========================================================================


def test_t2_f2_01_cwd_with_spaces_quotes_and_unicode(
    run_cli, make_codex_env, tmp_path: Path
) -> None:
    special_dir = tmp_path / "dir with 'quotes' & αβ"
    special_dir.mkdir()
    trace = tmp_path / "trace.json"
    env = make_codex_env(via="env", trace_file=trace)

    proc = run_cli(["run", "--cwd", str(special_dir), "--json", "hi"], env=env)
    assert proc.returncode == 0, proc.stderr
    tr = json.loads(trace.read_text(encoding="utf-8"))
    argv = tr["argv"]
    c_idx = argv.index("-C") if "-C" in argv else argv.index("--cd")
    assert Path(argv[c_idx + 1]).resolve() == special_dir.resolve()


@pytest.mark.mcp
def test_t2_f2_02_invalid_sandbox_rejected_cli_and_mcp(
    run_cli, astra_mcp_bin: Path, make_codex_env, mcp_session, tmp_path: Path
) -> None:
    trace = tmp_path / "trace.json"
    env = make_codex_env(via="env", trace_file=trace)

    cli_p = run_cli(["run", "--sandbox", "invalid-mode", "hi"], env=env)
    assert cli_p.returncode == 2
    assert not trace.exists()

    client = mcp_session([str(astra_mcp_bin)], env=env)
    mcp_resp = client.call_tool(
        "delegate_to_astra", {"prompt": "hi", "sandbox": "invalid-mode"}
    )
    _assert_mcp_validation_or_error(mcp_resp)
    assert not trace.exists()


def test_t2_f2_03_nonexistent_cwd_fails_cleanly(
    run_cli, make_codex_env
) -> None:
    env = make_codex_env(via="env")
    proc = run_cli(
        ["run", "--cwd", "/nonexistent/dir_xyz_999", "--json", "hi"], env=env
    )
    assert proc.returncode != 0
    assert "Traceback (most recent call last)" not in proc.stderr
    if proc.stdout.strip().startswith("{"):
        data = json.loads(proc.stdout)
        assert data.get("ok") is False
        assert data.get("error")


def test_t2_f2_04_prompt_starting_with_dashes_does_not_inject_flags(
    run_cli, make_codex_env, tmp_path: Path
) -> None:
    trace = tmp_path / "trace.json"
    env = make_codex_env(via="env", trace_file=trace)
    payload_prompt = "--fast -m wrong-model --help"
    proc = run_cli(["run", "--json", "--", payload_prompt], env=env)
    assert proc.returncode == 0, proc.stderr
    tr = json.loads(trace.read_text(encoding="utf-8"))
    assert "--fast" not in tr["argv"]
    assert "wrong-model" not in tr["argv"]
    assert payload_prompt in tr["stdin"]


def test_t2_f2_05_regular_file_as_cwd_fails_cleanly(
    run_cli, make_codex_env, tmp_path: Path
) -> None:
    reg_file = tmp_path / "not_a_dir.txt"
    reg_file.write_text("file", encoding="utf-8")
    env = make_codex_env(via="env")
    proc = run_cli(["run", "--cwd", str(reg_file), "--json", "hi"], env=env)
    assert proc.returncode != 0
    assert "Traceback (most recent call last)" not in proc.stderr
    if proc.stdout.strip().startswith("{"):
        assert json.loads(proc.stdout).get("ok") is False


def test_t2_f2_06_omitted_cwd_tracks_process_cwd(
    run_cli, make_codex_env, tmp_path: Path
) -> None:
    random_dir = tmp_path / "random_caller_dir"
    random_dir.mkdir()
    env = make_codex_env(via="env")
    proc = run_cli(["dry-run", "--json", "hi"], env=env, cwd=random_dir)
    assert proc.returncode == 0, proc.stderr
    cmd = json.loads(proc.stdout)["command"]
    c_idx = cmd.index("-C") if "-C" in cmd else cmd.index("--cd")
    assert Path(cmd[c_idx + 1]).resolve() == random_dir.resolve()


# ===========================================================================
# F3 — Clean Stdin Prompt & Dual Output Capture (Tier 2)
# ===========================================================================


def test_t2_f3_01_large_300kb_prompt_via_stdin(
    run_cli, make_codex_env, tmp_path: Path
) -> None:
    large_file = tmp_path / "large_prompt.txt"
    large_file.write_text("A" * 307200, encoding="utf-8")
    trace = tmp_path / "trace.json"
    env = make_codex_env(via="env", trace_file=trace)

    proc = run_cli(["run", "--prompt-file", str(large_file), "--json"], env=env)
    assert proc.returncode == 0, proc.stderr
    tr = json.loads(trace.read_text(encoding="utf-8"))
    assert len(tr["stdin"]) >= 307200


def test_t2_f3_02_shell_metacharacters_unicode_and_ansi_preserved(
    run_cli, make_codex_env, tmp_path: Path
) -> None:
    tricky = "Check $(id) `uname` 'q' \"dq\" \\n 🚀 αβγ \x1b[31mred\x1b[0m"
    trace = tmp_path / "trace.json"
    env = make_codex_env(via="env", trace_file=trace)
    proc = run_cli(["run", "--json"], env=env, input_text=tricky)
    assert proc.returncode == 0, proc.stderr
    tr = json.loads(trace.read_text(encoding="utf-8"))
    assert "$(id)" in tr["stdin"]
    assert "`uname`" in tr["stdin"]
    assert "🚀 αβγ" in tr["stdin"]


def test_t2_f3_03_empty_and_whitespace_prompts_rejected(
    run_cli, make_codex_env, tmp_path: Path
) -> None:
    empty_file = tmp_path / "empty.txt"
    empty_file.write_text("", encoding="utf-8")
    trace = tmp_path / "trace.json"
    env = make_codex_env(via="env", trace_file=trace)

    cases = [
        (["run", "--json", ""], None),
        (["run", "--json", "   \n\t"], None),
        (["run", "--prompt-file", str(empty_file), "--json"], None),
        (["run", "--json"], ""),
    ]
    for args, inp in cases:
        if trace.exists():
            trace.unlink()
        proc = run_cli(args, env=env, input_text=inp, stdin_devnull=(inp is None))
        assert proc.returncode != 0, f"Unexpected success for {args}"
        assert not trace.exists(), f"codex invoked for empty prompt {args}"


def test_t2_f3_04_dual_capture_recovers_from_missing_o_or_missing_jsonl_msg(
    run_cli, make_codex_env
) -> None:
    env_jsonl_only = make_codex_env(
        via="env",
        extra_env={
            "FAKE_CODEX_MODE": "no_last_msg_file",
            "FAKE_CODEX_ANSWER": "OnlyFromJSONL",
        },
    )
    p1 = run_cli(["run", "--json", "fallback 1"], env=env_jsonl_only)
    assert p1.returncode == 0, p1.stderr
    d1 = json.loads(p1.stdout)
    assert d1["ok"] is True and "OnlyFromJSONL" in d1["answer"]

    env_file_only = make_codex_env(
        via="env",
        extra_env={
            "FAKE_CODEX_MODE": "last_msg_only",
            "FAKE_CODEX_ANSWER": "OnlyFromLastMsg",
        },
    )
    p2 = run_cli(["run", "--json", "fallback 2"], env=env_file_only)
    assert p2.returncode == 0, p2.stderr
    d2 = json.loads(p2.stdout)
    assert d2["ok"] is True and "OnlyFromLastMsg" in d2["answer"]


def test_t2_f3_05_noisy_non_json_lines_do_not_break_jsonl_parsing(
    run_cli, make_codex_env
) -> None:
    env = make_codex_env(
        via="env",
        extra_env={
            "FAKE_CODEX_MODE": "noisy_jsonl",
            "FAKE_CODEX_ANSWER": "CleanDespiteNoise",
        },
    )
    proc = run_cli(["run", "--json", "noise"], env=env)
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    assert data["ok"] is True
    assert data["answer"] == "CleanDespiteNoise"
    assert data["thread_id"]
    assert data["usage"]["output_tokens"] == 20


def test_t2_f3_06_missing_prompt_file_and_bad_output_schema_rejected(
    run_cli, make_codex_env, tmp_path: Path
) -> None:
    bad_schema = tmp_path / "bad_schema.json"
    bad_schema.write_text("{not valid json", encoding="utf-8")
    trace = tmp_path / "trace.json"
    env = make_codex_env(via="env", trace_file=trace)

    for args in (
        ["run", "--prompt-file", "/nonexistent/p.txt", "--json"],
        ["run", "--output-schema", "/nonexistent/s.json", "--json", "hi"],
        ["run", "--output-schema", str(bad_schema), "--json", "hi"],
    ):
        proc = run_cli(args, env=env)
        assert proc.returncode != 0
        assert "Traceback (most recent call last)" not in proc.stderr
        assert not trace.exists()


# ===========================================================================
# F4 — Exit Code, Warning & Timeout Surfacing (Tier 2)
# ===========================================================================


def test_t2_f4_01_timeout_kills_process_group_and_reaps_grandchild(
    run_cli, make_codex_env, tmp_path: Path
) -> None:
    pid_file = tmp_path / "grandchild.pid"
    env = make_codex_env(
        via="env",
        extra_env={
            "FAKE_CODEX_MODE": "sleep",
            "FAKE_CODEX_SLEEP_SEC": "30",
            "FAKE_CODEX_SPAWN_CHILD": "1",
            "FAKE_CODEX_IGNORE_SIGTERM": "1",
            "FAKE_CODEX_CHILD_PID_FILE": str(pid_file),
        },
    )
    t0 = time.monotonic()
    proc = run_cli(["run", "--timeout", "1", "--json", "orphan test"], env=env, timeout=10.0)
    elapsed = time.monotonic() - t0
    assert elapsed < 5.0
    assert proc.returncode == 124
    data = json.loads(proc.stdout)
    assert data["timed_out"] is True

    assert pid_file.is_file()
    grandchild_pid = int(pid_file.read_text(encoding="utf-8").strip())
    dead = False
    for _ in range(20):
        try:
            os.kill(grandchild_pid, 0)
            time.sleep(0.05)
        except ProcessLookupError:
            dead = True
            break
    assert dead, f"Orphan grandchild process {grandchild_pid} survived timeout!"


def test_t2_f4_02_partial_timeout_preserves_partial_thread_id_and_events(
    run_cli, make_codex_env
) -> None:
    env = make_codex_env(
        via="env",
        extra_env={
            "FAKE_CODEX_MODE": "partial_timeout",
            "FAKE_CODEX_SLEEP_SEC": "30",
            "FAKE_CODEX_THREAD_ID": "t-partial-123",
        },
    )
    proc = run_cli(["run", "--timeout", "1", "--json", "partial"], env=env, timeout=10.0)
    assert proc.returncode == 124
    data = json.loads(proc.stdout)
    assert data["timed_out"] is True
    assert data["ok"] is False
    assert data.get("thread_id") == "t-partial-123" or len(data.get("events", [])) >= 1


def test_t2_f4_03_stderr_exit_code_2_preserved_in_result(
    run_cli, make_codex_env
) -> None:
    env = make_codex_env(
        via="env",
        extra_env={
            "FAKE_CODEX_MODE": "stderr_fail",
            "FAKE_CODEX_EXIT_CODE": "2",
            "FAKE_CODEX_STDERR": "error: unexpected argument",
        },
    )
    proc = run_cli(["run", "--json", "clap err"], env=env)
    assert proc.returncode in (1, 2)
    data = json.loads(proc.stdout)
    assert data["ok"] is False
    assert data["exit_code"] == 2
    combined = f"{data.get('error') or ''} {data.get('stderr') or ''}"
    assert "unexpected argument" in combined


def test_t2_f4_04_multiple_warnings_and_turn_failed_both_preserved(
    run_cli, make_codex_env
) -> None:
    env = make_codex_env(
        via="env",
        extra_env={
            "FAKE_CODEX_MODE": "turn_failed",
            "FAKE_CODEX_MULTI_WARNINGS": "1",
        },
    )
    proc = run_cli(["run", "--json", "multi warn fail"], env=env)
    assert proc.returncode == 1
    data = json.loads(proc.stdout)
    assert data["ok"] is False
    assert len(data["warnings"]) >= 2
    assert "Warning one" in data["warnings"][0]
    assert "Warning two" in data["warnings"][1]
    assert "Simulated model failure" in (data.get("error") or "")


def test_t2_f4_05_zero_and_negative_timeout_rejected_before_codex(
    run_cli, make_codex_env, tmp_path: Path
) -> None:
    trace = tmp_path / "trace.json"
    env = make_codex_env(via="env", trace_file=trace)
    for bad_timeout in ("0", "-5"):
        proc = run_cli(["run", "--timeout", bad_timeout, "hi"], env=env)
        assert proc.returncode in (1, 2)
        assert not trace.exists()


def test_t2_f4_06_sigkill_child_termination_handled_without_crash(
    run_cli, make_codex_env
) -> None:
    env = make_codex_env(via="env", extra_env={"FAKE_CODEX_MODE": "sigkill"})
    proc = run_cli(["run", "--json", "killed"], env=env)
    assert proc.returncode != 0
    assert "Traceback (most recent call last)" not in proc.stderr
    data = json.loads(proc.stdout)
    assert data["ok"] is False
    assert data.get("error") is not None


# ===========================================================================
# F5 — Structured Delegation Engine (Tier 2)
# ===========================================================================


@pytest.mark.mcp
def test_t2_f5_01_unknown_mode_rejected_cli_and_mcp(
    run_cli, astra_mcp_bin: Path, make_codex_env, mcp_session, tmp_path: Path
) -> None:
    trace = tmp_path / "trace.json"
    env = make_codex_env(via="env", trace_file=trace)
    p = run_cli(["run", "--mode", "unknown_mode", "hi"], env=env)
    assert p.returncode == 2
    assert not trace.exists()

    client = mcp_session([str(astra_mcp_bin)], env=env)
    resp = client.call_tool(
        "delegate_to_astra", {"prompt": "hi", "mode": "unknown_mode"}
    )
    _assert_mcp_validation_or_error(resp)
    assert not trace.exists()


@pytest.mark.mcp
def test_t2_f5_02_missing_context_file_handled_cleanly_cli_and_mcp(
    run_cli, astra_mcp_bin: Path, make_codex_env, mcp_session, extract_tool_payload
) -> None:
    env = make_codex_env(via="env")
    missing = "/nonexistent/ctx_xyz.py"
    p = run_cli(["run", "--context-file", missing, "--json", "hi"], env=env)
    assert "Traceback (most recent call last)" not in p.stderr
    assert "FileNotFoundError" not in p.stderr
    if p.returncode == 0:
        d = json.loads(p.stdout)
        assert d["ok"] is True
        assert any("not found" in w.lower() for w in d.get("warnings", []))
    else:
        assert p.returncode in (1, 2)
        if p.stdout.strip().startswith("{"):
            assert json.loads(p.stdout).get("ok") is False

    client = mcp_session([str(astra_mcp_bin)], env=env)
    resp = client.call_tool(
        "delegate_to_astra", {"prompt": "hi", "context_files": [missing]}
    )
    if "error" in resp or resp.get("result", {}).get("isError") is True:
        return
    payload = extract_tool_payload(resp)
    if payload.get("ok") is True:
        assert any("not found" in w.lower() for w in payload.get("warnings", []))


def test_t2_f5_03_directory_as_context_file_handled_cleanly(
    run_cli, make_codex_env, tmp_path: Path
) -> None:
    d = tmp_path / "dir_ctx"
    d.mkdir()
    env = make_codex_env(via="env")
    p = run_cli(["run", "--context-file", str(d), "--json", "hi"], env=env)
    assert "Traceback (most recent call last)" not in p.stderr
    assert "IsADirectoryError" not in p.stderr
    if p.returncode == 0:
        data = json.loads(p.stdout)
        assert data["ok"] is True
        warnings_text = " ".join(data.get("warnings", [])).lower()
        assert "not a regular file" in warnings_text or "directory" in warnings_text
    else:
        assert p.returncode in (1, 2)
        if p.stdout.strip().startswith("{"):
            assert json.loads(p.stdout).get("ok") is False


def test_t2_f5_04_binary_non_utf8_context_file_does_not_crash(
    run_cli, make_codex_env, tmp_path: Path
) -> None:
    bin_ctx = tmp_path / "binary.dat"
    bin_ctx.write_bytes(b"\x80\xff\x00\xfe\x01")
    env = make_codex_env(via="env")
    p = run_cli(["run", "--context-file", str(bin_ctx), "--json", "inspect"], env=env)
    assert "UnicodeDecodeError" not in p.stderr
    assert "Traceback (most recent call last)" not in p.stderr
    data = json.loads(p.stdout)
    assert isinstance(data.get("ok"), bool)
    if data["ok"] is False:
        assert p.returncode != 0
    else:
        assert p.returncode == 0


def test_t2_f5_05_empty_zero_byte_context_file_handled_cleanly(
    run_cli, make_codex_env, tmp_path: Path
) -> None:
    empty_ctx = tmp_path / "empty_ctx.txt"
    empty_ctx.write_text("", encoding="utf-8")
    trace = tmp_path / "trace.json"
    env = make_codex_env(via="env", trace_file=trace)
    p = run_cli(["run", "--context-file", str(empty_ctx), "--json", "empty ctx"], env=env)
    assert p.returncode == 0, p.stderr
    assert json.loads(p.stdout)["ok"] is True
    tr = json.loads(trace.read_text(encoding="utf-8"))
    assert "empty ctx" in tr["stdin"]
    assert str(empty_ctx) in tr["stdin"]


def test_t2_f5_06_default_mode_is_general(
    run_cli, make_codex_env
) -> None:
    env = make_codex_env(via="env")
    p = run_cli(["run", "--json", "no mode flag"], env=env)
    assert p.returncode == 0, p.stderr
    assert json.loads(p.stdout)["mode"] == "general"


# ===========================================================================
# F6 — Project-Agnostic CLI & Dry-Run Trace (Tier 2)
# ===========================================================================


def test_t2_f6_01_no_args_prints_usage_without_traceback(
    run_cli, make_codex_env
) -> None:
    env = make_codex_env(via="env")
    p = run_cli([], env=env)
    assert p.returncode in (0, 2)
    combined = p.stdout + p.stderr
    assert "Traceback (most recent call last)" not in combined
    assert "run" in combined and "doctor" in combined


def test_t2_f6_02_unknown_subcommand_exits_2(
    run_cli, make_codex_env
) -> None:
    env = make_codex_env(via="env")
    p = run_cli(["bogus-subcommand"], env=env)
    assert p.returncode == 2
    assert p.stderr.strip()


def test_t2_f6_03_missing_prompt_with_closed_stdin_fails_promptly(
    run_cli, make_codex_env
) -> None:
    env = make_codex_env(via="env")
    t0 = time.monotonic()
    p = run_cli(["run"], env=env, stdin_devnull=True, timeout=10.0)
    assert (time.monotonic() - t0) < 5.0
    assert p.returncode in (1, 2)
    assert (p.stdout + p.stderr).strip()


def test_t2_f6_04_dry_run_all_flags_combined(
    run_cli, make_codex_env, tmp_path: Path
) -> None:
    work = tmp_path / "combo_dir"
    work.mkdir()
    trace = tmp_path / "trace.json"
    env = make_codex_env(via="env", trace_file=trace)
    p = run_cli(
        [
            "run",
            "--mode",
            "math_derivation",
            "--sandbox",
            "workspace-write",
            "--timeout",
            "42",
            "--cwd",
            str(work),
            "--dry-run",
            "--json",
            "combo",
        ],
        env=env,
    )
    assert p.returncode == 0, p.stderr
    data = json.loads(p.stdout)
    assert data["dry_run"] is True
    assert data["mode"] == "math_derivation"
    cmd = data["command"]
    assert "workspace-write" in cmd
    c_idx = cmd.index("-C") if "-C" in cmd else cmd.index("--cd")
    assert Path(cmd[c_idx + 1]).resolve() == work.resolve()
    assert not trace.exists()


def test_t2_f6_05_non_numeric_timeout_exits_2(
    run_cli, make_codex_env
) -> None:
    env = make_codex_env(via="env")
    p = run_cli(["run", "--timeout", "not_a_number", "hi"], env=env)
    assert p.returncode == 2
    assert p.stderr.strip()


def test_t2_f6_06_nonexistent_output_schema_fails_before_codex(
    run_cli, make_codex_env, tmp_path: Path
) -> None:
    trace = tmp_path / "trace.json"
    env = make_codex_env(via="env", trace_file=trace)
    p = run_cli(
        ["run", "--output-schema", "/nonexistent/schema_999.json", "--json", "hi"],
        env=env,
    )
    assert p.returncode in (1, 2)
    if p.stdout.strip().startswith("{"):
        assert json.loads(p.stdout).get("ok") is False
    assert not trace.exists()


# ===========================================================================
# F7 — Stdio MCP Server (astra-subagent-mcp) (Tier 2)
# ===========================================================================


@pytest.mark.mcp
def test_t2_f7_01_mcp_empty_and_missing_prompt_then_health(
    astra_mcp_bin: Path, make_codex_env, mcp_session, extract_tool_payload
) -> None:
    env = make_codex_env(via="env")
    client = mcp_session([str(astra_mcp_bin)], env=env)

    r_empty = client.call_tool("delegate_to_astra", {"prompt": ""})
    _assert_mcp_validation_or_error(r_empty)

    r_missing = client.call_tool("delegate_to_astra", {})
    _assert_mcp_validation_or_error(r_missing)

    r_health = client.call_tool("astra_health", {})
    assert extract_tool_payload(r_health)["ok"] is True


@pytest.mark.mcp
def test_t2_f7_02_mcp_invalid_mode_and_sandbox_keep_server_alive(
    astra_mcp_bin: Path, make_codex_env, mcp_session, extract_tool_payload, tmp_path: Path
) -> None:
    trace = tmp_path / "trace.json"
    env = make_codex_env(via="env", trace_file=trace)
    client = mcp_session([str(astra_mcp_bin)], env=env)

    r1 = client.call_tool("delegate_to_astra", {"prompt": "hi", "mode": "invalid_mode"})
    _assert_mcp_validation_or_error(r1)
    r2 = client.call_tool("delegate_to_astra", {"prompt": "hi", "sandbox": "invalid_sandbox"})
    _assert_mcp_validation_or_error(r2)
    assert not trace.exists()

    r_health = client.call_tool("astra_health", {})
    assert extract_tool_payload(r_health)["ok"] is True


@pytest.mark.mcp
def test_t2_f7_03_mcp_turn_failed_returns_structured_failure(
    astra_mcp_bin: Path, make_codex_env, mcp_session, extract_tool_payload
) -> None:
    env = make_codex_env(via="env", extra_env={"FAKE_CODEX_MODE": "turn_failed"})
    client = mcp_session([str(astra_mcp_bin)], env=env)
    resp = client.call_tool("delegate_to_astra", {"prompt": "fail"}, req_id=42)
    assert resp["id"] == 42
    payload = extract_tool_payload(resp)
    assert payload["ok"] is False
    assert payload["exit_code"] == 1
    assert "Simulated model failure" in (payload.get("error") or "")


@pytest.mark.mcp
def test_t2_f7_04_mcp_timeout_recovers_for_subsequent_health_check(
    astra_mcp_bin: Path, make_codex_env, mcp_session, extract_tool_payload
) -> None:
    env = make_codex_env(
        via="env",
        extra_env={"FAKE_CODEX_MODE": "sleep", "FAKE_CODEX_SLEEP_SEC": "30"},
    )
    client = mcp_session([str(astra_mcp_bin)], env=env)

    t0 = time.monotonic()
    r_slow = client.call_tool(
        "delegate_to_astra", {"prompt": "slow", "timeout_s": 1.0}, timeout=10.0
    )
    assert (time.monotonic() - t0) < 5.0
    payload = extract_tool_payload(r_slow)
    assert payload["ok"] is False
    assert payload["timed_out"] is True
    assert payload["exit_code"] in (None, 124)

    r_health = client.call_tool("astra_health", {})
    assert extract_tool_payload(r_health)["ok"] is True


@pytest.mark.mcp
def test_t2_f7_05_mcp_unknown_tool_name_handled_cleanly(
    astra_mcp_bin: Path, make_codex_env, mcp_session, extract_tool_payload
) -> None:
    env = make_codex_env(via="env")
    client = mcp_session([str(astra_mcp_bin)], env=env)
    resp = client.call_tool("nonexistent_tool_xyz", {})
    assert "error" in resp or resp.get("result", {}).get("isError") is True
    assert extract_tool_payload(client.call_tool("astra_health", {}))["ok"] is True


@pytest.mark.mcp
def test_t2_f7_06_mcp_malformed_json_frame_and_clean_eof_shutdown(
    astra_mcp_bin: Path, make_codex_env, mcp_session, extract_tool_payload
) -> None:
    env = make_codex_env(via="env")
    client = mcp_session([str(astra_mcp_bin)], env=env)
    client.send_raw("{not-valid-json")
    r_health = client.call_tool("astra_health", {}, timeout=10.0)
    assert extract_tool_payload(r_health)["ok"] is True
    rc = client.close(timeout=5.0)
    assert rc == 0


# ===========================================================================
# F8 — Global Antigravity Plugin & Subagent Descriptor (Tier 2)
# ===========================================================================


@pytest.mark.plugin
def test_t2_f8_01_plugin_json_strict_keys_prompts_and_logo(plugin_dir: Path) -> None:
    pj = json.loads((plugin_dir / "plugin.json").read_text(encoding="utf-8"))
    unknown = set(pj.keys()) - ALLOWED_PLUGIN_KEYS
    assert not unknown, f"Unknown plugin.json keys silently discarded by Antigravity: {unknown}"

    prompts = pj.get("suggestedPrompts", [])
    assert 1 <= len(prompts) <= 3
    assert all(isinstance(p, str) and p.strip() for p in prompts)

    if "logo" in pj and pj["logo"] is not None:
        logo = pj["logo"]
        assert isinstance(logo, str) and not logo.startswith(("http://", "https://", "/"))
        assert logo.lower().endswith((".png", ".svg", ".jpg", ".jpeg", ".webp"))
        assert (plugin_dir / logo).is_file()


@pytest.mark.plugin
def test_t2_f8_02_mcp_config_strict_keys_and_no_undeclared_env_vars(
    plugin_dir: Path,
) -> None:
    mc = json.loads((plugin_dir / "mcp_config.json").read_text(encoding="utf-8"))
    srv = mc["mcpServers"]["astra-subagent"]
    unknown = set(srv.keys()) - ALLOWED_MCP_SERVER_KEYS
    assert not unknown, f"Invalid mcp_config.json keys: {unknown}"

    def _iter_strings(obj: Any):
        if isinstance(obj, str):
            yield obj
        elif isinstance(obj, list):
            for item in obj:
                yield from _iter_strings(item)
        elif isinstance(obj, dict):
            for key, item in obj.items():
                yield from _iter_strings(key)
                yield from _iter_strings(item)

    declared_vars = set((srv.get("variables") or {}).keys())
    var_pattern = re.compile(r"\$(?:\{([^}]*)\}|([A-Za-z_][A-Za-z0-9_]*))")
    for field in ("command", "args", "env", "cwd"):
        val = srv.get(field)
        if val is None:
            continue
        for text in _iter_strings(val):
            assert "$HOME" not in text and "${HOME}" not in text
            for match in var_pattern.finditer(text):
                var = match.group(1) if match.group(1) is not None else match.group(2)
                assert var in declared_vars, (
                    f"Undeclared variable ${{{var}}} / ${var} in {field}"
                )


@pytest.mark.plugin
def test_t2_f8_03_delegate_script_handles_spaces_quotes_and_dollar_vars(
    plugin_dir: Path, make_codex_env, tmp_path: Path
) -> None:
    script = plugin_dir / "skills" / "astra-6-3-max" / "scripts" / "delegate.sh"
    space_dir = tmp_path / "space 'dir'"
    space_dir.mkdir()
    trace = tmp_path / "trace.json"
    env = make_codex_env(via="env", trace_file=trace)

    tricky_prompt = "--fast 'quote' $HOME"
    proc = subprocess.run(
        [
            str(script),
            "--cwd",
            str(space_dir),
            "--json",
            "--",
            tricky_prompt,
        ],
        capture_output=True,
        text=True,
        env=env,
        timeout=20.0,
    )
    assert proc.returncode == 0, proc.stderr
    tr = json.loads(trace.read_text(encoding="utf-8"))
    assert Path(tr["cd_dir"]).resolve() == space_dir.resolve()
    assert tricky_prompt in tr["stdin"]


@pytest.mark.plugin
def test_t2_f8_04_agent_frontmatter_forbids_model_color_and_claude_tools(
    plugin_dir: Path, parse_frontmatter
) -> None:
    agent_md = plugin_dir / "agents" / "astra-6-3-max.md"
    fm, _ = parse_frontmatter(agent_md.read_text(encoding="utf-8"))
    assert "model" not in fm
    assert "color" not in fm
    tools = fm.get("tools")
    if isinstance(tools, list):
        bad = set(tools) & CLAUDE_CODE_TOOL_NAMES
        assert not bad, f"Claude Code tool names found in Antigravity agent: {bad}"


@pytest.mark.plugin
def test_t2_f8_05_plugin_not_disabled_and_optional_ls_check(
    plugin_dir: Path,
) -> None:
    pj = json.loads((plugin_dir / "plugin.json").read_text(encoding="utf-8"))
    assert pj.get("disabled", False) is False

    global_cfg = Path.home() / ".gemini" / "config" / "config.json"
    if global_cfg.is_file():
        cfg = json.loads(global_cfg.read_text(encoding="utf-8"))
        disabled_list = cfg.get("disabledPlugins") or cfg.get("disabled_plugins") or []
        if isinstance(disabled_list, list):
            assert "astra-subagent" not in disabled_list

    ls_addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "localhost:5387")
    try:
        with urllib.request.urlopen(f"http://{ls_addr}/healthz", timeout=1.0) as resp:
            if resp.status != 200:
                return
    except (urllib.error.URLError, OSError):
        return

    req = urllib.request.Request(
        f"http://{ls_addr}/exa.language_server_pb.LanguageServerService/GetAllPlugins",
        data=b"{}",
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=2.0) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, json.JSONDecodeError):
        return

    plugins = body.get("plugins") or []
    matches = [p for p in plugins if p.get("name") == "astra-subagent"]
    if matches:
        entry = matches[0]
        assert entry.get("disabled", False) is False


@pytest.mark.plugin
def test_t2_f8_06_delegate_script_propagates_failure_and_timeout_exit_codes(
    plugin_dir: Path, make_codex_env
) -> None:
    script = plugin_dir / "skills" / "astra-6-3-max" / "scripts" / "delegate.sh"

    env_fail = make_codex_env(
        via="env", extra_env={"FAKE_CODEX_MODE": "turn_failed"}
    )
    p_fail = subprocess.run(
        [str(script), "--json", "fail"],
        capture_output=True,
        text=True,
        env=env_fail,
        timeout=20.0,
    )
    assert p_fail.returncode == 1

    env_to = make_codex_env(
        via="env",
        extra_env={"FAKE_CODEX_MODE": "sleep", "FAKE_CODEX_SLEEP_SEC": "30"},
    )
    p_to = subprocess.run(
        [str(script), "--timeout", "1", "--json", "hang"],
        capture_output=True,
        text=True,
        env=env_to,
        timeout=10.0,
    )
    assert p_to.returncode == 124
