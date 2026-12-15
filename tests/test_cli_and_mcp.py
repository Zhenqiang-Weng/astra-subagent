"""Integration tests for the CLI (`astra-subagent`) and stdio MCP server."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from astra_subagent.cli import main as cli_main
from astra_subagent.mcp_server import ToolError, create_server


def test_cli_doctor_and_dry_run_json(
    tmp_path: Path,
    fake_codex: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rc = cli_main(["doctor", "--json"])
    assert rc == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["ok"] is True
    assert doc["logged_in"] is True

    monkeypatch.setenv("FAKE_CODEX_LOGIN_RC", "1")
    rc_out = cli_main(["doctor", "--json"])
    assert rc_out == 1
    doc_out = json.loads(capsys.readouterr().out)
    assert doc_out["ok"] is False

    rc_dry = cli_main(
        [
            "dry-run",
            "--mode",
            "math_derivation",
            "--cwd",
            str(tmp_path),
            "--json",
            "Derive Euler-Lagrange equation",
        ]
    )
    assert rc_dry == 0
    dry_payload = json.loads(capsys.readouterr().out)
    assert dry_payload["ok"] is True
    assert dry_payload["dry_run"] is True
    assert dry_payload["cwd"] == str(tmp_path)
    assert "-m" in dry_payload["command"] and "gpt-6.3-astra" in dry_payload["command"]


def test_cli_run_sources_and_exit_codes(
    tmp_path: Path,
    fake_codex: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. --prompt-file + --output-schema + --no-ignore-user-config
    prompt_file = tmp_path / "prompt.txt"
    prompt_file.write_text("Return structured schema", encoding="utf-8")
    schema_file = tmp_path / "schema.json"
    schema_file.write_text(json.dumps({"type": "object", "title": "ProbeSchema"}), encoding="utf-8")

    monkeypatch.setenv("FAKE_CODEX_MODE", "schema_json")
    rc = cli_main(
        [
            "run",
            "--mode",
            "design",
            "--cwd",
            str(tmp_path),
            "--prompt-file",
            str(prompt_file),
            "--output-schema",
            str(schema_file),
            "--no-ignore-user-config",
            "--json",
        ]
    )
    assert rc == 0
    out_payload = json.loads(capsys.readouterr().out)
    assert out_payload["ok"] is True
    assert json.loads(out_payload["answer"])["schema_title"] == "ProbeSchema"
    assert "--ignore-user-config" not in out_payload["command"]

    # 2. Conflicting positional prompt + --prompt-file -> exit 2 with JSON
    rc_conflict = cli_main(
        ["run", "--prompt-file", str(prompt_file), "--json", "also positional"]
    )
    assert rc_conflict == 2
    conflict_json = json.loads(capsys.readouterr().out)
    assert conflict_json["ok"] is False

    # 3. Invalid --output-schema -> exit 2 with JSON
    bad_schema = tmp_path / "bad.json"
    bad_schema.write_text("{not-json", encoding="utf-8")
    rc_bad_schema = cli_main(["run", "--output-schema", str(bad_schema), "--json", "hi"])
    assert rc_bad_schema == 2
    assert json.loads(capsys.readouterr().out)["ok"] is False

    # 4. Empty prompt -> exit 2 with JSON
    rc_empty = cli_main(["run", "--json", "   "])
    assert rc_empty == 2
    assert json.loads(capsys.readouterr().out)["ok"] is False

    # 5. Runtime fail -> exit 1 with JSON
    monkeypatch.setenv("FAKE_CODEX_MODE", "fail_json")
    rc_fail = cli_main(["run", "--cwd", str(tmp_path), "--json", "hi"])
    assert rc_fail == 1
    assert json.loads(capsys.readouterr().out)["ok"] is False

    # 6. Timeout -> exit 124 with JSON
    monkeypatch.setenv("FAKE_CODEX_MODE", "timeout")
    monkeypatch.setenv("FAKE_CODEX_SLEEP", "10")
    rc_timeout = cli_main(
        ["run", "--cwd", str(tmp_path), "--timeout", "0.3", "--json", "slow task"]
    )
    assert rc_timeout == 124
    timeout_json = json.loads(capsys.readouterr().out)
    assert timeout_json["timed_out"] is True


def test_cli_stdin_and_python_m_entrypoint(tmp_path: Path, fake_codex: Path) -> None:
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "astra_subagent",
            "run",
            "--cwd",
            str(tmp_path),
            "--json",
        ],
        input="Prompt delivered via stdin pipe",
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0
    payload = json.loads(proc.stdout)
    assert payload["ok"] is True
    assert payload["answer"] == "DERIVED_OK"


@pytest.mark.asyncio
async def test_mcp_create_server_tools_and_validation(tmp_path: Path, fake_codex: Path) -> None:
    server = create_server()
    tools = await server.list_tools()
    tool_names = {t.name for t in tools}
    assert tool_names == {"delegate_to_astra", "astra_health"}

    health_res = await server.call_tool("astra_health", {})
    assert health_res.is_error is False
    assert health_res.structured_content is not None
    assert health_res.structured_content["ok"] is True

    dry_res = await server.call_tool(
        "delegate_to_astra",
        {
            "prompt": "Explore architecture",
            "mode": "explore",
            "cwd": str(tmp_path),
            "dry_run": True,
        },
    )
    assert dry_res.is_error is False
    assert dry_res.structured_content is not None
    assert dry_res.structured_content["dry_run"] is True

    with pytest.raises(ToolError, match="prompt must not be empty"):
        await server.call_tool(
            "delegate_to_astra",
            {"prompt": "   ", "mode": "general"},
        )

    with pytest.raises(ToolError, match="Invalid mode"):
        await server.call_tool(
            "delegate_to_astra",
            {"prompt": "hello", "mode": "invalid_mode"},
        )


@pytest.mark.asyncio
async def test_mcp_stdio_end_to_end(tmp_path: Path, fake_codex: Path) -> None:
    env = {"ASTRA_CODEX_BIN": str(fake_codex), "PATH": "/usr/bin:/bin"}
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "astra_subagent.mcp_server"],
        env=env,
    )
    async with stdio_client(params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            init_res = await session.initialize()
            assert init_res.server_info.name == "astra-subagent"

            tools_res = await session.list_tools()
            assert {t.name for t in tools_res.tools} == {"delegate_to_astra", "astra_health"}

            health_res = await session.call_tool("astra_health", {})
            health_payload = json.loads(health_res.content[0].text)
            assert health_payload["ok"] is True
            assert health_payload["codex_bin"] == str(fake_codex)

            run_res = await session.call_tool(
                "delegate_to_astra",
                {
                    "prompt": "Derive energy conservation",
                    "mode": "math_derivation",
                    "cwd": str(tmp_path),
                },
            )
            assert run_res.is_error is False
            run_payload = json.loads(run_res.content[0].text)
            assert run_payload["ok"] is True
            assert run_payload["answer"] == "DERIVED_OK"
            assert run_payload["effective_service_tier"] == "default"

            bad_stdio_res = await session.call_tool(
                "delegate_to_astra",
                {"prompt": "   ", "mode": "general"},
            )
            assert bad_stdio_res.is_error is True
