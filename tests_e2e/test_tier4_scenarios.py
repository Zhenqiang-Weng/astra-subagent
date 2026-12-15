"""Tier 4: End-to-end real-world scenario workloads (5 offline + 1 live round-trip)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

pytestmark = pytest.mark.tier4


def test_t4_01_arbitrary_project_architecture_design_delegation(
    run_cli, make_codex_env, tmp_path: Path
) -> None:
    """Arbitrary-project architecture design delegation with zero project hardcoding."""
    proj = tmp_path / "external_ledger_app"
    caller = tmp_path / "unrelated_caller"
    proj.mkdir()
    caller.mkdir()
    brief = proj / "design_brief.md"
    api_cfg = proj / "api_constraints.yaml"
    brief.write_text("# Ledger App\nDouble-entry immutable ledger.", encoding="utf-8")
    api_cfg.write_text("latency_p99_ms: 25\nconsistency: serializable\n", encoding="utf-8")

    trace = tmp_path / "trace.json"
    env = make_codex_env(
        via="env",
        trace_file=trace,
        extra_env={"FAKE_CODEX_ANSWER": "## Architecture\nUse append-only event log."},
    )
    proc = run_cli(
        [
            "run",
            "--mode",
            "design",
            "--cwd",
            str(proj),
            "--context-file",
            str(brief),
            "--context-file",
            str(api_cfg),
            "--json",
            "Propose storage and transaction boundaries.",
        ],
        env=env,
        cwd=caller,
    )
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    assert data["ok"] is True
    assert data["model"] == "gpt-6.3-astra"
    assert data["reasoning_effort"] == "max"
    assert data["speed_tier"] == "default"

    tr = json.loads(trace.read_text(encoding="utf-8"))
    assert Path(tr["cd_dir"]).resolve() == proj.resolve()
    assert tr["sandbox"] == "read-only"
    assert "Double-entry immutable ledger" in tr["stdin"]
    assert "serializable" in tr["stdin"]
    assert "astra-subagent" not in tr["stdin"].lower()


def test_t4_02_mathematical_derivation_round_trip_json_and_markdown(
    run_cli, make_codex_env
) -> None:
    """Mathematical derivation round-trip via stdin in both JSON and Markdown modes."""
    prompt = (
        "-- Section 1: Objective --\n"
        "Minimize $J(w) = \\frac{1}{2}\\|Xw - y\\|_2^2 + \\frac{\\lambda}{2}\\|w\\|_2^2$.\n"
        "Derive $\\nabla_w J(w) = 0$ and the closed-form solution."
    )
    answer = "Setting gradient to zero yields w* = (X^T X + lambda I)^{-1} X^T y."
    env = make_codex_env(via="env", extra_env={"FAKE_CODEX_ANSWER": answer})

    p_json = run_cli(
        ["run", "--mode", "math_derivation", "--json"],
        env=env,
        input_text=prompt,
    )
    assert p_json.returncode == 0, p_json.stderr
    dj = json.loads(p_json.stdout)
    assert dj["ok"] is True
    assert dj["thread_id"]
    assert dj["usage"]["input_tokens"] > 0
    assert dj["usage"]["output_tokens"] > 0
    assert dj["usage"]["reasoning_output_tokens"] > 0
    assert dj["duration_s"] >= 0.0
    assert answer in dj["answer"]

    p_md = run_cli(
        ["run", "--mode", "math_derivation"],
        env=env,
        input_text=prompt,
    )
    assert p_md.returncode == 0, p_md.stderr
    assert answer in p_md.stdout
    assert "gpt-6.3-astra" in p_md.stdout


def test_t4_03_multi_file_exploratory_reasoning_with_output_schema(
    run_cli, make_codex_env, tmp_path: Path
) -> None:
    """Multi-file exploratory reasoning + --output-schema with clean workspace."""
    repo = tmp_path / "sample_repo"
    repo.mkdir()
    mod_a = repo / "module_a.py"
    mod_b = repo / "module_b.py"
    log_f = repo / "incident.log"
    mod_a.write_text("def fetch(): return None\n", encoding="utf-8")
    mod_b.write_text("def parse(x): return x['id']\n", encoding="utf-8")
    log_f.write_text("TypeError: 'NoneType' object is not subscriptable\n", encoding="utf-8")
    before_files = {p.name for p in repo.iterdir()}

    schema = {
        "type": "object",
        "properties": {
            "findings": {"type": "array", "items": {"type": "string"}},
            "risk_level": {"type": "string"},
        },
        "required": ["findings", "risk_level"],
        "additionalProperties": False,
    }
    schema_file = tmp_path / "report_schema.json"
    schema_file.write_text(json.dumps(schema), encoding="utf-8")

    env = make_codex_env(
        via="env", extra_env={"FAKE_CODEX_MODE": "json_schema"}
    )
    proc = run_cli(
        [
            "run",
            "--mode",
            "explore",
            "--cwd",
            str(repo),
            "--context-file",
            str(mod_a),
            "--context-file",
            str(mod_b),
            "--context-file",
            str(log_f),
            "--output-schema",
            str(schema_file),
            "--json",
            "Find the root cause of the incident.",
        ],
        env=env,
    )
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    assert data["ok"] is True
    parsed_answer = json.loads(data["answer"])
    assert isinstance(parsed_answer["findings"], list)
    assert isinstance(parsed_answer["risk_level"], str)
    after_files = {p.name for p in repo.iterdir()}
    assert after_files == before_files


@pytest.mark.mcp
def test_t4_04_end_to_end_mcp_stdio_client_lifecycle(
    astra_mcp_bin: Path,
    make_codex_env,
    mcp_session,
    extract_tool_payload,
    tmp_path: Path,
) -> None:
    """Full MCP stdio JSON-RPC lifecycle without manual relay."""
    env = make_codex_env(
        via="env", extra_env={"FAKE_CODEX_ANSWER": "Review complete."}
    )
    client = mcp_session([str(astra_mcp_bin)], env=env, auto_init=False)
    init_res = client.initialize()
    assert init_res["protocolVersion"]

    tools = client.list_tools()
    tool_names = {t["name"] for t in tools}
    assert {"delegate_to_astra", "astra_health"}.issubset(tool_names)

    health = extract_tool_payload(client.call_tool("astra_health", {}))
    assert health["ok"] is True

    review = extract_tool_payload(
        client.call_tool(
            "delegate_to_astra",
            {"prompt": "Review module", "mode": "review", "cwd": str(tmp_path)},
        )
    )
    assert review["ok"] is True and review["answer"] == "Review complete."

    dry = extract_tool_payload(
        client.call_tool(
            "delegate_to_astra",
            {"prompt": "Dry run", "dry_run": True},
        )
    )
    assert dry["ok"] is True and dry["dry_run"] is True

    rc = client.close(timeout=5.0)
    assert rc == 0


@pytest.mark.plugin
@pytest.mark.mcp
def test_t4_05_antigravity_plugin_end_to_end_integration(
    plugin_dir: Path,
    make_codex_env,
    mcp_session,
    extract_tool_payload,
    parse_frontmatter,
    tmp_path: Path,
) -> None:
    """Full Antigravity plugin audit + delegate.sh dry-run + mcp_config server execution."""
    import subprocess

    pj = json.loads((plugin_dir / "plugin.json").read_text(encoding="utf-8"))
    assert pj["name"] == "astra-subagent"

    skill_fm, _ = parse_frontmatter(
        (plugin_dir / "skills" / "astra-6-3-max" / "SKILL.md").read_text(encoding="utf-8")
    )
    assert skill_fm["name"] == "astra-6-3-max"

    agent_fm, _ = parse_frontmatter(
        (plugin_dir / "agents" / "astra-6-3-max.md").read_text(encoding="utf-8")
    )
    assert agent_fm["subagent"] is True and agent_fm["mainAgent"] is False

    env = make_codex_env(via="env", extra_env={"FAKE_CODEX_ANSWER": "PluginE2EOK"})
    script = plugin_dir / "skills" / "astra-6-3-max" / "scripts" / "delegate.sh"
    p_dry = subprocess.run(
        [str(script), "--mode", "design", "--cwd", str(tmp_path), "--dry-run", "--json", "Plan"],
        capture_output=True,
        text=True,
        env=env,
        timeout=20.0,
    )
    assert p_dry.returncode == 0, p_dry.stderr
    assert json.loads(p_dry.stdout)["dry_run"] is True

    mc = json.loads((plugin_dir / "mcp_config.json").read_text(encoding="utf-8"))
    srv = mc["mcpServers"]["astra-subagent"]
    client = mcp_session([srv["command"], *srv.get("args", [])], env=env)
    assert {"delegate_to_astra", "astra_health"}.issubset(
        {t["name"] for t in client.list_tools()}
    )
    assert extract_tool_payload(client.call_tool("astra_health", {}))["ok"] is True
    res = extract_tool_payload(
        client.call_tool(
            "delegate_to_astra",
            {"prompt": "Design cache", "mode": "design", "cwd": str(tmp_path)},
        )
    )
    assert res["ok"] is True and res["answer"] == "PluginE2EOK"


@pytest.mark.live
def test_t4_06_live_codex_cli_and_mcp_round_trip(
    run_cli,
    astra_mcp_bin: Path,
    make_codex_env,
    mcp_session,
    extract_tool_payload,
    tmp_path: Path,
) -> None:
    """Live codex (gpt-6.3-astra, max, default) round-trip via CLI and MCP stdio."""
    env = make_codex_env(via="live")

    doc = run_cli(["doctor", "--json"], env=env, timeout=30.0)
    assert doc.returncode == 0, doc.stderr
    doc_data = json.loads(doc.stdout)
    assert doc_data["ok"] is True

    math_prompt = (
        "Compute d/dx (x^3 * ln(x)) and simplify. "
        "Show brief steps and the final simplified expression."
    )
    cli_res = run_cli(
        [
            "run",
            "--mode",
            "math_derivation",
            "--cwd",
            str(tmp_path),
            "--sandbox",
            "read-only",
            "--timeout",
            "120",
            "--json",
            math_prompt,
        ],
        env=env,
        timeout=135.0,
    )
    assert cli_res.returncode == 0, f"stderr={cli_res.stderr}\nstdout={cli_res.stdout}"
    cli_data = json.loads(cli_res.stdout)
    assert cli_data["ok"] is True
    assert cli_data["warnings"] == []
    if cli_data.get("effective_service_tier") is not None:
        assert cli_data["effective_service_tier"] == "default"
    assert cli_data["usage"]["output_tokens"] > 0
    ans_lower = cli_data["answer"].lower()
    assert "ln(x)" in ans_lower or "ln x" in ans_lower
    assert any(tok in ans_lower for tok in ("x^2", "x**2", "x²"))

    client = mcp_session([str(astra_mcp_bin)], env=env)
    mcp_resp = client.call_tool(
        "delegate_to_astra",
        {
            "prompt": "Reply with exactly the single token: ASTRA_MCP_OK",
            "mode": "general",
            "cwd": str(tmp_path),
            "timeout_s": 120.0,
        },
        timeout=135.0,
    )
    mcp_data = extract_tool_payload(mcp_resp)
    assert mcp_data["ok"] is True
    assert "ASTRA_MCP_OK" in mcp_data["answer"]
