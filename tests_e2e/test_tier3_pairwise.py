"""Tier 3: Pairwise cross-feature combination E2E tests (T3-01..T3-12; all 28 pairs of F1-F8)."""

from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.tier3

PAIRWISE_SPEC: dict[str, set[str]] = {
    "T3-01": {"F1", "F2", "F6"},
    "T3-02": {"F2", "F3", "F5"},
    "T3-03": {"F3", "F4", "F6"},
    "T3-04": {"F2", "F4", "F5"},
    "T3-05": {"F1", "F3", "F5", "F6"},
    "T3-06": {"F2", "F5", "F6"},
    "T3-07": {"F1", "F4", "F7"},
    "T3-08": {"F1", "F2", "F3", "F5", "F6", "F7"},
    "T3-09": {"F4", "F7"},
    "T3-10": {"F2", "F5", "F6", "F8"},
    "T3-11": {"F3", "F5", "F7", "F8"},
    "T3-12": {"F1", "F4", "F6", "F7", "F8"},
}


def test_t3_01_astra_codex_bin_doctor_and_run_flag_enforcement(
    run_cli, create_fake_codex, tmp_path: Path
) -> None:
    """[F1, F2, F6] ASTRA_CODEX_BIN outside PATH -> doctor + run enforce max/fast."""
    isolated_codex = create_fake_codex(tmp_path / "private_bin" / "codex")
    trace = tmp_path / "trace.json"
    env = {k: v for k, v in os.environ.items() if not k.startswith('FAKE_CODEX_')}
    env["PATH"] = "/usr/bin:/bin"
    env["ASTRA_CODEX_BIN"] = str(isolated_codex)
    env["FAKE_CODEX_TRACE_FILE"] = str(trace)

    doc = run_cli(["doctor", "--json"], env=env)
    assert doc.returncode == 0, doc.stderr
    doc_data = json.loads(doc.stdout)
    assert doc_data["ok"] is True
    assert "0.172.0" in str(doc_data.get("version", ""))

    run_p = run_cli(["run", "--json", "Pairwise T3-01"], env=env)
    assert run_p.returncode == 0, run_p.stderr
    tr = json.loads(trace.read_text(encoding="utf-8"))
    assert Path(tr["argv"][0]).resolve() == isolated_codex.resolve()
    assert tr["model"] == "gpt-6.3-astra"
    assert tr["ephemeral"] is True
    assert tr["ignore_user_config"] is True
    assert tr["ignore_rules"] is True
    assert any("model_reasoning_effort" in c and "max" in c for c in tr["configs"])
    assert any("service_tier" in c and "default" in c for c in tr["configs"])


def test_t3_02_stdin_dash_safe_prompt_with_output_schema_and_explore_mode(
    run_cli, make_codex_env, tmp_path: Path
) -> None:
    """[F2, F3, F5] Stdin dash-safe multiline prompt + --output-schema + explore mode."""
    schema = {
        "type": "object",
        "properties": {"summary": {"type": "string"}, "count": {"type": "integer"}},
        "required": ["summary", "count"],
    }
    schema_path = tmp_path / "schema.json"
    schema_path.write_text(json.dumps(schema), encoding="utf-8")
    trace = tmp_path / "trace.json"
    env = make_codex_env(
        via="env",
        trace_file=trace,
        extra_env={
            "FAKE_CODEX_MODE": "json_schema",
            "FAKE_CODEX_ANSWER": json.dumps({"summary": "ok", "count": 3}),
        },
    )
    tricky_prompt = "--not-a-flag\nAnalyze 'quoted' \"code\" & derive count"
    proc = run_cli(
        [
            "run",
            "--mode",
            "explore",
            "--output-schema",
            str(schema_path),
            "--json",
        ],
        env=env,
        input_text=tricky_prompt,
    )
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    tr = json.loads(trace.read_text(encoding="utf-8"))
    assert "--not-a-flag" not in tr["argv"]
    assert tricky_prompt in tr["stdin"]
    assert tr["output_schema_json"] == schema
    assert tr["output_file"] is not None
    assert json.loads(data["answer"]) == {"summary": "ok", "count": 3}
    assert data["usage"]["reasoning_output_tokens"] > 0
    assert data["warnings"] == []


def test_t3_03_partial_jsonl_stream_and_process_group_timeout_124(
    run_cli, make_codex_env, tmp_path: Path
) -> None:
    """[F3, F4, F6] Partial JSONL stream + process-group timeout (124) with no orphan."""
    pid_file = tmp_path / "child.pid"
    env = make_codex_env(
        via="env",
        extra_env={
            "FAKE_CODEX_MODE": "sleep_timeout",
            "FAKE_CODEX_SLEEP_S": "30",
            "FAKE_CODEX_SPAWN_CHILD": "1",
            "FAKE_CODEX_CHILD_PID_FILE": str(pid_file),
            "FAKE_CODEX_THREAD_ID": "t-p3-03",
        },
    )
    t0 = time.monotonic()
    proc = run_cli(
        ["run", "--timeout", "1.5", "--json", "timeout test"],
        env=env,
        timeout=10.0,
    )
    assert (time.monotonic() - t0) < 5.0
    assert proc.returncode == 124
    data = json.loads(proc.stdout)
    assert data["ok"] is False
    assert data["timed_out"] is True
    assert data.get("thread_id") == "t-p3-03" or len(data.get("events", [])) >= 1

    assert pid_file.is_file(), "Expected fake codex child PID file to be created"
    child_pid = int(pid_file.read_text(encoding="utf-8").strip())
    dead = False
    for _ in range(20):
        try:
            os.kill(child_pid, 0)
            time.sleep(0.05)
        except ProcessLookupError:
            dead = True
            break
    assert dead, f"Child PID {child_pid} leaked after timeout"


def test_t3_04_warning_exit_0_vs_turn_failed_exit_1_vs_usage_exit_2(
    run_cli, make_codex_env
) -> None:
    """[F2, F4, F5] Non-fatal warning (0) vs turn.failed (1) vs invalid flag (2)."""
    env_warn = make_codex_env(
        via="env",
        extra_env={
            "FAKE_CODEX_MODE": "ultrafast_warning",
            "FAKE_CODEX_ANSWER": "WarnOK",
        },
    )
    p0 = run_cli(["run", "--mode", "general", "--json", "w"], env=env_warn)
    assert p0.returncode == 0
    d0 = json.loads(p0.stdout)
    assert d0["ok"] is True and d0["answer"] == "WarnOK"
    assert len(d0["warnings"]) >= 1

    env_fail = make_codex_env(
        via="env", extra_env={"FAKE_CODEX_MODE": "turn_failed"}
    )
    p1 = run_cli(["run", "--mode", "general", "--json", "f"], env=env_fail)
    assert p1.returncode == 1
    d1 = json.loads(p1.stdout)
    assert d1["ok"] is False and d1["error"]

    p2 = run_cli(["run", "--fast", "u"], env=env_warn)
    assert p2.returncode == 2


def test_t3_05_math_derivation_multi_context_json_vs_markdown_parity(
    run_cli, make_codex_env, tmp_path: Path
) -> None:
    """[F1, F3, F5, F6] math_derivation + multi-context-file + JSON vs Markdown parity."""
    eq = tmp_path / "eq.txt"
    bounds = tmp_path / "bounds.txt"
    eq.write_text("f(x) = x^3 * ln(x)", encoding="utf-8")
    bounds.write_text("Domain: x > 0", encoding="utf-8")
    trace = tmp_path / "trace.json"
    env = make_codex_env(
        via="env",
        trace_file=trace,
        extra_env={"FAKE_CODEX_ANSWER": "3*x^2*ln(x) + x^2"},
    )
    common = [
        "run",
        "--mode",
        "math_derivation",
        "--context-file",
        str(eq),
        "--context-file",
        str(bounds),
    ]
    p_json = run_cli([*common, "--json", "Differentiate f"], env=env)
    assert p_json.returncode == 0, p_json.stderr
    tr = json.loads(trace.read_text(encoding="utf-8"))
    assert "f(x) = x^3 * ln(x)" in tr["stdin"] or str(eq) in tr["stdin"]
    assert "Domain: x > 0" in tr["stdin"] or str(bounds) in tr["stdin"]
    dj = json.loads(p_json.stdout)
    assert dj["ok"] is True and dj["mode"] == "math_derivation"

    p_md = run_cli([*common, "Differentiate f"], env=env)
    assert p_md.returncode == 0, p_md.stderr
    assert "3*x^2*ln(x) + x^2" in p_md.stdout
    assert "gpt-6.3-astra" in p_md.stdout or "math_derivation" in p_md.stdout


def test_t3_06_project_agnostic_cwd_sandbox_and_dry_run_parity(
    run_cli, make_codex_env, tmp_path: Path
) -> None:
    """[F2, F5, F6] Unrelated caller -> non-git target + workspace-write + dry-run parity."""
    caller = tmp_path / "caller"
    target = tmp_path / "non_git_target"
    caller.mkdir()
    target.mkdir()
    log = tmp_path / "codex_calls.jsonl"
    env = make_codex_env(via="env", log_file=log)

    p_sub = run_cli(
        [
            "dry-run",
            "--mode",
            "design",
            "--cwd",
            str(target),
            "--sandbox",
            "workspace-write",
            "--json",
            "Plan",
        ],
        env=env,
        cwd=caller,
    )
    p_flag = run_cli(
        [
            "run",
            "--dry-run",
            "--mode",
            "design",
            "--cwd",
            str(target),
            "--sandbox",
            "workspace-write",
            "--json",
            "Plan",
        ],
        env=env,
        cwd=caller,
    )
    assert p_sub.returncode == 0 and p_flag.returncode == 0
    d_sub = json.loads(p_sub.stdout)
    d_flag = json.loads(p_flag.stdout)
    assert d_sub["dry_run"] is True and d_flag["dry_run"] is True
    assert d_sub["command"] == d_flag["command"]
    assert "workspace-write" in d_sub["command"]
    assert "--skip-git-repo-check" in d_sub["command"]
    assert not log.exists()


@pytest.mark.mcp
def test_t3_07_mcp_astra_health_healthy_logged_out_and_missing_binary(
    astra_mcp_bin: Path, make_codex_env, mcp_session, extract_tool_payload
) -> None:
    """[F1, F4, F7] MCP astra_health across healthy, unauthenticated, and missing binary."""
    c_ok = mcp_session([str(astra_mcp_bin)], env=make_codex_env(via="env"))
    p_ok = extract_tool_payload(c_ok.call_tool("astra_health", {}))
    assert p_ok["ok"] is True and "0.172.0" in str(p_ok.get("version", ""))

    c_out = mcp_session(
        [str(astra_mcp_bin)],
        env=make_codex_env(via="env", extra_env={"FAKE_CODEX_LOGIN_RC": "1"}),
    )
    p_out = extract_tool_payload(c_out.call_tool("astra_health", {}))
    assert p_out.get("ok") is False
    if "logged_in" in p_out:
        assert p_out["logged_in"] is False

    c_miss = mcp_session([str(astra_mcp_bin)], env=make_codex_env(via="missing"))
    p_miss = extract_tool_payload(c_miss.call_tool("astra_health", {}))
    assert p_miss.get("ok") is False


@pytest.mark.mcp
def test_t3_08_mcp_delegate_full_payload_and_cli_dry_run_parity(
    run_cli,
    astra_mcp_bin: Path,
    make_codex_env,
    mcp_session,
    extract_tool_payload,
    tmp_path: Path,
) -> None:
    """[F1, F2, F3, F5, F6, F7] MCP delegate_to_astra full payload + CLI/MCP dry-run parity."""
    proj = tmp_path / "proj"
    proj.mkdir()
    spec = tmp_path / "spec.md"
    spec.write_text("# Spec\nUse stateless API", encoding="utf-8")
    log = tmp_path / "codex.jsonl"
    env = make_codex_env(via="env", log_file=log)

    cli_dry = run_cli(
        [
            "run",
            "--dry-run",
            "--mode",
            "design",
            "--cwd",
            str(proj),
            "--sandbox",
            "read-only",
            "--json",
            "Design API",
        ],
        env=env,
    )
    assert cli_dry.returncode == 0
    cli_cmd = json.loads(cli_dry.stdout)["command"]

    client = mcp_session([str(astra_mcp_bin)], env=env)
    mcp_dry = extract_tool_payload(
        client.call_tool(
            "delegate_to_astra",
            {
                "prompt": "Design API",
                "mode": "design",
                "cwd": str(proj),
                "sandbox": "read-only",
                "dry_run": True,
            },
        )
    )
    assert mcp_dry["dry_run"] is True
    assert mcp_dry["command"] == cli_cmd
    assert not log.exists()

    mcp_live = extract_tool_payload(
        client.call_tool(
            "delegate_to_astra",
            {
                "prompt": "Design API",
                "mode": "design",
                "cwd": str(proj),
                "context_files": [str(spec)],
                "sandbox": "read-only",
            },
        )
    )
    assert mcp_live["ok"] is True
    assert mcp_live["answer"] and mcp_live["thread_id"] and mcp_live["usage"]
    records = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert len(records) == 1
    assert records[0]["model"] == "gpt-6.3-astra"
    assert Path(records[0]["cd_dir"]).resolve() == proj.resolve()
    assert records[0]["sandbox"] == "read-only"


@pytest.mark.mcp
def test_t3_09_mcp_timeout_and_session_continuity(
    astra_mcp_bin: Path, make_codex_env, mcp_session, extract_tool_payload
) -> None:
    """[F4, F7] Timeout inside delegate_to_astra preserves persistent MCP session."""
    env = make_codex_env(
        via="env",
        extra_env={"FAKE_CODEX_MODE": "sleep_timeout", "FAKE_CODEX_SLEEP_S": "30"},
    )
    client = mcp_session([str(astra_mcp_bin)], env=env)
    r1 = client.call_tool(
        "delegate_to_astra", {"prompt": "hang", "timeout_s": 1.2}, timeout=10.0
    )
    p1 = extract_tool_payload(r1)
    assert p1["ok"] is False and p1["timed_out"] is True

    r2 = client.call_tool("astra_health", {})
    p2 = extract_tool_payload(r2)
    assert p2["ok"] is True


@pytest.mark.plugin
def test_t3_10_plugin_delegate_script_dry_run_and_review_mode(
    plugin_dir: Path, make_codex_env, tmp_path: Path
) -> None:
    """[F2, F5, F6, F8] Plugin scripts/delegate.sh dry-run + review mode from tmp dir."""
    script = plugin_dir / "skills" / "astra-6-3-max" / "scripts" / "delegate.sh"
    caller = tmp_path / "external_ws"
    caller.mkdir()
    trace = tmp_path / "trace.json"
    env = make_codex_env(via="env", trace_file=trace)

    p_dry = subprocess.run(
        [str(script), "--dry-run", "--mode", "review", "--json", "Review PR"],
        capture_output=True,
        text=True,
        env=env,
        cwd=caller,
        timeout=20.0,
    )
    assert p_dry.returncode == 0, p_dry.stderr
    assert json.loads(p_dry.stdout)["dry_run"] is True
    assert not trace.exists()

    p_run = subprocess.run(
        [str(script), "--mode", "review", "--json", "Review PR"],
        capture_output=True,
        text=True,
        env=env,
        cwd=caller,
        timeout=20.0,
    )
    assert p_run.returncode == 0, p_run.stderr
    d_run = json.loads(p_run.stdout)
    assert d_run["ok"] is True and d_run["mode"] == "review"
    tr = json.loads(trace.read_text(encoding="utf-8"))
    assert Path(tr["cd_dir"]).resolve() == caller.resolve()
    assert "astra-subagent" not in tr["stdin"].lower()


@pytest.mark.mcp
@pytest.mark.plugin
def test_t3_11_plugin_mcp_config_spawns_working_server(
    plugin_dir: Path, make_codex_env, mcp_session, extract_tool_payload, tmp_path: Path
) -> None:
    """[F3, F5, F7, F8] Spawn exact command from plugin mcp_config.json and delegate."""
    mc = json.loads((plugin_dir / "mcp_config.json").read_text(encoding="utf-8"))
    srv = mc["mcpServers"]["astra-subagent"]
    cmd = [srv["command"], *srv.get("args", [])]
    trace = tmp_path / "trace.json"
    env = make_codex_env(
        via="env",
        trace_file=trace,
        extra_env={"FAKE_CODEX_ANSWER": "PluginMcpDone"},
    )
    client = mcp_session(cmd, env=env)
    tool_names = {t["name"] for t in client.list_tools()}
    assert {"delegate_to_astra", "astra_health"}.issubset(tool_names)

    resp = client.call_tool(
        "delegate_to_astra",
        {"prompt": "Explore architecture", "mode": "explore", "cwd": str(tmp_path)},
    )
    payload = extract_tool_payload(resp)
    assert payload["ok"] is True
    assert payload["answer"] == "PluginMcpDone"
    tr = json.loads(trace.read_text(encoding="utf-8"))
    assert "Explore architecture" in tr["stdin"]


@pytest.mark.mcp
@pytest.mark.plugin
def test_t3_12_plugin_cross_contract_consistency_with_cli_and_mcp(
    run_cli,
    plugin_dir: Path,
    astra_mcp_bin: Path,
    make_codex_env,
    mcp_session,
    extract_tool_payload,
    parse_frontmatter,
    tmp_path: Path,
) -> None:
    """[F1, F4, F6, F7, F8] Plugin descriptors, delegate.sh error/warning, CLI, MCP."""
    pj = json.loads((plugin_dir / "plugin.json").read_text(encoding="utf-8"))
    assert pj["name"] == "astra-subagent"

    skill_fm, skill_body = parse_frontmatter(
        (plugin_dir / "skills" / "astra-6-3-max" / "SKILL.md").read_text(encoding="utf-8")
    )
    assert skill_fm["name"] == "astra-6-3-max"

    agent_fm, _ = parse_frontmatter(
        (plugin_dir / "agents" / "astra-6-3-max.md").read_text(encoding="utf-8")
    )
    assert agent_fm["subagent"] is True and agent_fm["mainAgent"] is False

    help_p = run_cli(["--help"], env=make_codex_env(via="env"))
    assert help_p.returncode == 0
    for sub in ("run", "dry-run", "doctor"):
        assert sub in help_p.stdout and sub in skill_body

    script = plugin_dir / "skills" / "astra-6-3-max" / "scripts" / "delegate.sh"
    assert script.is_file()
    p_fail = subprocess.run(
        [str(script), "--json", "trigger turn failed"],
        capture_output=True,
        text=True,
        env=make_codex_env(via="env", extra_env={"FAKE_CODEX_MODE": "turn_failed"}),
        cwd=tmp_path,
        timeout=20.0,
    )
    assert p_fail.returncode == 1
    d_fail = json.loads(p_fail.stdout)
    assert d_fail["ok"] is False and d_fail["error"]

    p_warn = subprocess.run(
        [str(script), "--json", "trigger warning"],
        capture_output=True,
        text=True,
        env=make_codex_env(via="env", extra_env={"FAKE_CODEX_MODE": "warning_tier"}),
        cwd=tmp_path,
        timeout=20.0,
    )
    assert p_warn.returncode == 0, p_warn.stderr
    d_warn = json.loads(p_warn.stdout)
    assert d_warn["ok"] is True and len(d_warn["warnings"]) >= 1

    client = mcp_session([str(astra_mcp_bin)], env=make_codex_env(via="missing"))
    tool_names = {t["name"] for t in client.list_tools()}
    for tname in ("delegate_to_astra", "astra_health"):
        assert tname in tool_names and tname in skill_body
    health = extract_tool_payload(client.call_tool("astra_health", {}))
    assert health["ok"] is False
