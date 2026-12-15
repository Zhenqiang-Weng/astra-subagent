"""Tier 5 white-box adversarial regression and branch-coverage tests."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from pydantic import ValidationError

from astra_subagent.cli import main as cli_main
from astra_subagent.codex_runner import CodexRunner, parse_jsonl_events
from astra_subagent.config import AstraConfig, config_from_env, resolve_codex_bin
from astra_subagent.delegator import (
    DelegationRequest,
    DelegationResult,
    build_prompt,
    delegate_task,
    load_context_files,
)
from astra_subagent.mcp_server import ToolError, create_server

DELEGATE_SH = (
    Path(__file__).resolve().parents[1]
    / "plugin"
    / "skills"
    / "astra-6-3-max"
    / "scripts"
    / "delegate.sh"
)


# ---------------------------------------------------------------------------
# Gap 1 (T5-1): Non-finite timeout_s (inf / -inf / nan) rejection
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad_timeout", [float("inf"), float("-inf"), float("nan")])
def test_t5_01_nonfinite_timeout_rejected_across_models_and_runner(
    tmp_path: Path,
    fake_codex: Path,
    bad_timeout: float,
) -> None:
    with pytest.raises(ValidationError):
        AstraConfig(timeout_s=bad_timeout)

    with pytest.raises(ValidationError):
        config_from_env(timeout_s=bad_timeout)

    with pytest.raises(ValidationError):
        DelegationRequest(prompt="hi", timeout_s=bad_timeout)

    runner = CodexRunner()
    with pytest.raises(ValueError, match="finite"):
        runner.run("hi", cwd=tmp_path, timeout_s=bad_timeout, dry_run=True)

    with pytest.raises(ValueError, match="finite"):
        runner.run("hi", cwd=tmp_path, timeout_s=bad_timeout, dry_run=False)

    with pytest.raises(ValueError, match="finite"):
        runner.check_health(timeout_s=bad_timeout)


@pytest.mark.parametrize("env_val", ["inf", "-inf", "Infinity", "nan", "NaN"])
def test_t5_01_nonfinite_env_timeout_rejected_cleanly(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    env_val: str,
) -> None:
    monkeypatch.setenv("ASTRA_TIMEOUT_S", env_val)
    with pytest.raises(ValueError, match="ASTRA_TIMEOUT_S"):
        config_from_env()

    rc = cli_main(["run", "--json", "hello"])
    assert rc == 2
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["ok"] is False
    assert "ASTRA_TIMEOUT_S" in payload["error"]
    assert "Traceback" not in captured.err


@pytest.mark.parametrize("bad_arg", ["inf", "-inf", "nan"])
def test_t5_01_cli_nonfinite_timeout_exits_2_without_traceback(
    tmp_path: Path,
    fake_codex: Path,
    bad_arg: str,
) -> None:
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "astra_subagent",
            "run",
            f"--timeout={bad_arg}",
            "--cwd",
            str(tmp_path),
            "--json",
            "hello",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 2
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert "finite" in payload["error"]
    assert "Traceback" not in proc.stderr


@pytest.mark.asyncio
async def test_t5_01_mcp_nonfinite_timeout_in_process_and_stdio_wire(
    tmp_path: Path,
    fake_codex: Path,
) -> None:
    server = create_server()
    for bad in (float("inf"), float("-inf"), float("nan")):
        with pytest.raises(ToolError, match="finite"):
            await server.call_tool(
                "delegate_to_astra",
                {"prompt": "hello", "cwd": str(tmp_path), "timeout_s": bad},
            )

    # Wire-level JSON Infinity (`1e999`) check over raw stdio JSON-RPC
    env = {"ASTRA_CODEX_BIN": str(fake_codex), "PATH": "/usr/bin:/bin"}
    proc = subprocess.Popen(
        [sys.executable, "-m", "astra_subagent.mcp_server"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    try:
        assert proc.stdin is not None and proc.stdout is not None
        init_msg = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "probe", "version": "1.0"},
                },
            }
        )
        proc.stdin.write(init_msg + "\n")
        proc.stdin.flush()
        init_line = proc.stdout.readline()
        assert json.loads(init_line)["id"] == 1

        notif = json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"})
        proc.stdin.write(notif + "\n")
        proc.stdin.write(
            '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"delegate_to_astra","arguments":{"prompt":"hi","timeout_s":1e999}}}\n'
        )
        proc.stdin.flush()
        call_line = proc.stdout.readline()
        call_resp = json.loads(call_line)
        assert call_resp["id"] == 2
        assert call_resp["result"]["isError"] is True
        err_text = call_resp["result"]["content"][0]["text"]
        assert "finite" in err_text.lower()
        assert err_text != "Error executing tool delegate_to_astra"
    finally:
        if proc.stdin and not proc.stdin.closed:
            proc.stdin.close()
        try:
            proc.wait(timeout=3.0)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=3.0)
        if proc.stdout:
            proc.stdout.close()
        if proc.stderr:
            proc.stderr.close()


# ---------------------------------------------------------------------------
# Gap 2 (T5-2): ASTRA_TIMEOUT_S / ASTRA_SANDBOX & config= precedence
# ---------------------------------------------------------------------------


def test_t5_02_delegator_honors_env_and_config_unless_explicitly_set(
    tmp_path: Path,
    fake_codex: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    req_default = DelegationRequest(prompt="hi")
    assert req_default.timeout_s == 300.0
    assert req_default.sandbox == "read-only"

    recorded_calls: list[dict[str, Any]] = []
    orig_run = CodexRunner.run

    def spy_run(self: CodexRunner, prompt: str, **kwargs: Any):  # type: ignore[no-untyped-def]
        recorded_calls.append(dict(kwargs))
        return orig_run(self, prompt, **kwargs)

    monkeypatch.setattr(CodexRunner, "run", spy_run)

    # 1. Omitted fields pick up ASTRA_TIMEOUT_S and ASTRA_SANDBOX
    monkeypatch.setenv("ASTRA_TIMEOUT_S", "42")
    monkeypatch.setenv("ASTRA_SANDBOX", "workspace-write")
    res_env = delegate_task(DelegationRequest(prompt="hi", cwd=str(tmp_path), dry_run=True))
    assert res_env.ok is True
    assert recorded_calls[-1]["timeout_s"] == 42.0
    assert recorded_calls[-1]["sandbox"] == "workspace-write"
    assert res_env.command[res_env.command.index("-s") + 1] == "workspace-write"

    # 2. Omitted fields pick up explicit config=AstraConfig(...)
    cfg = AstraConfig(timeout_s=15.0, sandbox="danger-full-access")
    res_cfg = delegate_task(
        DelegationRequest(prompt="hi", cwd=str(tmp_path), dry_run=True),
        config=cfg,
    )
    assert recorded_calls[-1]["timeout_s"] == 15.0
    assert recorded_calls[-1]["sandbox"] == "danger-full-access"
    assert res_cfg.command[res_cfg.command.index("-s") + 1] == "danger-full-access"

    # 3. Omitted fields pick up runner.config when runner= is provided
    runner = CodexRunner(AstraConfig(timeout_s=18.0, sandbox="workspace-write"))
    res_runner = delegate_task(
        DelegationRequest(prompt="hi", cwd=str(tmp_path), dry_run=True),
        runner=runner,
    )
    assert recorded_calls[-1]["timeout_s"] == 18.0
    assert recorded_calls[-1]["sandbox"] == "workspace-write"
    assert res_runner.command[res_runner.command.index("-s") + 1] == "workspace-write"

    # 4. Explicit defaults on DelegationRequest override both env and config=
    res_explicit = delegate_task(
        DelegationRequest(
            prompt="hi",
            cwd=str(tmp_path),
            timeout_s=300.0,
            sandbox="read-only",
            dry_run=True,
        ),
        config=cfg,
    )
    assert recorded_calls[-1]["timeout_s"] == 300.0
    assert recorded_calls[-1]["sandbox"] == "read-only"
    assert res_explicit.command[res_explicit.command.index("-s") + 1] == "read-only"


@pytest.mark.asyncio
async def test_t5_02_mcp_honors_env_and_server_config_unless_explicit(
    tmp_path: Path,
    fake_codex: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded_timeouts: list[float | None] = []
    orig_run = CodexRunner.run

    def spy_run(self: CodexRunner, prompt: str, **kwargs: Any):  # type: ignore[no-untyped-def]
        recorded_timeouts.append(kwargs.get("timeout_s"))
        return orig_run(self, prompt, **kwargs)

    monkeypatch.setattr(CodexRunner, "run", spy_run)

    # 1. Env fallback when omitted
    monkeypatch.setenv("ASTRA_TIMEOUT_S", "42")
    monkeypatch.setenv("ASTRA_SANDBOX", "workspace-write")
    server_env = create_server()
    res_env = await server_env.call_tool(
        "delegate_to_astra",
        {"prompt": "hi", "cwd": str(tmp_path), "dry_run": True},
    )
    assert res_env.structured_content is not None
    cmd = res_env.structured_content["command"]
    assert cmd[cmd.index("-s") + 1] == "workspace-write"
    assert recorded_timeouts[-1] == 42.0

    # 2. Server-level AstraConfig fallback when omitted
    server_cfg = create_server(config=AstraConfig(timeout_s=15.0, sandbox="danger-full-access"))
    res_cfg = await server_cfg.call_tool(
        "delegate_to_astra",
        {"prompt": "hi", "cwd": str(tmp_path), "dry_run": True},
    )
    assert res_cfg.structured_content is not None
    cmd_cfg = res_cfg.structured_content["command"]
    assert cmd_cfg[cmd_cfg.index("-s") + 1] == "danger-full-access"
    assert recorded_timeouts[-1] == 15.0

    # 3. Explicit args override env and config
    res_explicit = await server_cfg.call_tool(
        "delegate_to_astra",
        {
            "prompt": "hi",
            "cwd": str(tmp_path),
            "timeout_s": 300.0,
            "sandbox": "read-only",
            "dry_run": True,
        },
    )
    assert res_explicit.structured_content is not None
    cmd_exp = res_explicit.structured_content["command"]
    assert cmd_exp[cmd_exp.index("-s") + 1] == "read-only"
    assert recorded_timeouts[-1] == 300.0


# ---------------------------------------------------------------------------
# Gap 3 (T5-3): Full-buffer NUL-byte binary detection
# ---------------------------------------------------------------------------


def test_t5_03_load_context_files_detects_nul_bytes_beyond_8192(tmp_path: Path) -> None:
    late_nul = tmp_path / "late_nul.bin"
    late_nul.write_bytes(b"A" * 9000 + b"\x00\x01\x02SECRET")

    very_late_nul = tmp_path / "very_late_nul.bin"
    very_late_nul.write_bytes(b"B" * 40000 + b"\x00\x01\x02")

    entries, warnings = load_context_files(
        ["late_nul.bin", "very_late_nul.bin"],
        str(tmp_path),
    )
    assert len(entries) == 2
    assert len(warnings) == 2
    for _name, content in entries:
        assert "binary file omitted" in content
        assert "\x00" not in content
        assert "SECRET" not in content
    assert all("appears to be binary" in w for w in warnings)


# ---------------------------------------------------------------------------
# Gap 4 (T5-4): Empty and whitespace-only cwd rejection
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad_cwd", ["", "   ", "\t\n"])
def test_t5_04_empty_cwd_rejected_across_api_runner_and_cli(
    fake_codex: Path,
    capsys: pytest.CaptureFixture[str],
    bad_cwd: str,
) -> None:
    with pytest.raises(ValidationError):
        DelegationRequest(prompt="hi", cwd=bad_cwd)

    req = DelegationRequest(prompt="hi")
    with pytest.raises(ValueError, match="cwd must not be empty"):
        build_prompt(req, cwd=bad_cwd)

    runner = CodexRunner()
    with pytest.raises(ValueError, match="cwd must not be empty"):
        runner.build_command(cwd=bad_cwd)
    with pytest.raises(ValueError, match="cwd must not be empty"):
        runner.run("hi", cwd=bad_cwd, dry_run=True)
    with pytest.raises(ValueError, match="cwd must not be empty"):
        runner.run("hi", cwd=bad_cwd, dry_run=False)

    for subcmd in ("run", "dry-run"):
        rc = cli_main([subcmd, "--cwd", bad_cwd, "--json", "hi"])
        assert rc == 2
        captured = capsys.readouterr()
        payload = json.loads(captured.out)
        assert payload["ok"] is False
        assert "cwd" in payload["error"]


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_cwd", ["", "   "])
async def test_t5_04_mcp_rejects_empty_cwd(fake_codex: Path, bad_cwd: str) -> None:
    server = create_server()
    with pytest.raises(ToolError, match="cwd must not be empty"):
        await server.call_tool(
            "delegate_to_astra",
            {"prompt": "hi", "cwd": bad_cwd, "dry_run": True},
        )


# ---------------------------------------------------------------------------
# Gap 5 (T5-5): delegate.sh rejects directory ASTRA_SUBAGENT_BIN & escapes JSON
# ---------------------------------------------------------------------------


def test_t5_05_delegate_sh_rejects_directory_bin_with_127_and_valid_json(tmp_path: Path) -> None:
    bin_dir = tmp_path / "dir_as_bin"
    bin_dir.mkdir()
    env = {**os.environ, "ASTRA_SUBAGENT_BIN": str(bin_dir)}
    proc = subprocess.run(
        [str(DELEGATE_SH), "--json", "hello"],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert proc.returncode == 127
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert "not found or not executable" in payload["error"]

    # Control chars (\n, \t, ") in ASTRA_SUBAGENT_BIN still emit valid JSON
    ctrl_bin = '/nonexistent/dir\nwith\t"controls'
    env_ctrl = {**os.environ, "ASTRA_SUBAGENT_BIN": ctrl_bin}
    proc_ctrl = subprocess.run(
        [str(DELEGATE_SH), "--json", "hello"],
        capture_output=True,
        text=True,
        env=env_ctrl,
        check=False,
    )
    assert proc_ctrl.returncode == 127
    payload_ctrl = json.loads(proc_ctrl.stdout)
    assert payload_ctrl["ok"] is False
    assert ctrl_bin in payload_ctrl["error"]


# ---------------------------------------------------------------------------
# Gap 6 (T5-6): Invalid UTF-8 piped stdin handled cleanly in CLI
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("argv", [["run", "--json"], ["run", "--json", "-"]])
def test_t5_06_cli_invalid_utf8_stdin_exits_2_with_json(
    tmp_path: Path,
    fake_codex: Path,
    argv: list[str],
) -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "astra_subagent", *argv, "--cwd", str(tmp_path)],
        input=b"\xff\xfe\xfd",
        capture_output=True,
        check=False,
    )
    assert proc.returncode == 2
    payload = json.loads(proc.stdout.decode("utf-8"))
    assert payload["ok"] is False
    assert "UTF-8" in payload["error"]
    assert b"Traceback" not in proc.stderr


# ---------------------------------------------------------------------------
# Gap 7 (T5-7): mcp_server surfaces config_from_env/ValidationError as ToolError
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_t5_07_mcp_surfaces_invalid_env_as_actionable_tool_error(
    fake_codex: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = create_server()
    monkeypatch.setenv("ASTRA_TIMEOUT_S", "not-a-float")
    with pytest.raises(ToolError, match="ASTRA_TIMEOUT_S"):
        await server.call_tool("astra_health", {})

    with pytest.raises(ToolError, match="ASTRA_TIMEOUT_S"):
        await server.call_tool("delegate_to_astra", {"prompt": "hi"})

    monkeypatch.setenv("ASTRA_TIMEOUT_S", "10")
    monkeypatch.setenv("ASTRA_SANDBOX", "bad-sandbox")
    with pytest.raises(ToolError, match="sandbox"):
        await server.call_tool("delegate_to_astra", {"prompt": "hi"})

    # Also verify over stdio MCP client session
    env = {
        "ASTRA_CODEX_BIN": str(fake_codex),
        "ASTRA_TIMEOUT_S": "not-a-float",
        "PATH": "/usr/bin:/bin",
    }
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "astra_subagent.mcp_server"],
        env=env,
    )
    async with stdio_client(params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            health_res = await session.call_tool("astra_health", {})
            assert health_res.is_error is True
            assert "ASTRA_TIMEOUT_S" in health_res.content[0].text

            del_res = await session.call_tool("delegate_to_astra", {"prompt": "hi"})
            assert del_res.is_error is True
            assert "ASTRA_TIMEOUT_S" in del_res.content[0].text


# ---------------------------------------------------------------------------
# Gap 8 (T5-8) + §3.1 #8: parse_jsonl_events nested dict & string errors
# ---------------------------------------------------------------------------


def test_t5_08_parse_jsonl_events_nested_dict_and_string_turn_failed() -> None:
    sample = "\n".join(
        [
            json.dumps(
                {
                    "type": "item.completed",
                    "item": {"id": "i1", "type": "error", "error": {"message": "nested item err"}},
                }
            ),
            json.dumps(
                {
                    "type": "item.completed",
                    "item": {"id": "i2", "type": "error", "message": {"text": "nested msg text"}},
                }
            ),
            json.dumps({"type": "error", "error": {"message": "nested top err"}}),
            json.dumps({"type": "error", "error": "string top err"}),
            json.dumps({"type": "turn.failed", "error": "string turn failed err"}),
        ]
    )
    parsed = parse_jsonl_events(sample)
    assert parsed["warnings"] == ["nested item err", "nested msg text"]
    assert parsed["top_errors"] == ["nested top err", "string top err"]
    assert parsed["turn_failed_errors"] == ["string turn failed err"]


# ---------------------------------------------------------------------------
# Gap 9 (T5-9): load_context_files single truncation without marker corruption
# ---------------------------------------------------------------------------


def test_t5_09_load_context_files_no_double_truncation(tmp_path: Path) -> None:
    big = tmp_path / "big.txt"
    big.write_text("A" * 100, encoding="utf-8")

    entries, warnings = load_context_files(
        ["big.txt"],
        str(tmp_path),
        max_file_chars=25,
        max_total_chars=30,
    )
    assert len(entries) == 1
    assert entries[0][1] == "A" * 25 + "\n... [truncated after 25 chars]"
    assert warnings == ["Context file truncated to 25 chars: big.txt"]

    # When remaining < max_file_chars, uses single total-limit truncation marker
    first = tmp_path / "first.txt"
    first.write_text("X" * 20, encoding="utf-8")
    second = tmp_path / "second.txt"
    second.write_text("Y" * 100, encoding="utf-8")
    entries2, warnings2 = load_context_files(
        ["first.txt", "second.txt"],
        str(tmp_path),
        max_file_chars=25,
        max_total_chars=30,
    )
    assert entries2[0][1] == "X" * 20
    assert entries2[1][1] == "Y" * 10 + "\n... [truncated at total context limit of 30 chars]"
    assert warnings2 == [
        "Context file truncated to fit total context limit (30 chars): second.txt"
    ]


# ---------------------------------------------------------------------------
# Gap 10 (T5-10): CodexRunner sandbox="" and invalid sandbox rejection
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad_sandbox", ["", "   ", "root"])
def test_t5_10_codex_runner_rejects_empty_and_invalid_sandbox(
    tmp_path: Path,
    fake_codex: Path,
    bad_sandbox: str,
) -> None:
    runner = CodexRunner()
    with pytest.raises(ValueError, match="Invalid sandbox"):
        runner.build_command(cwd=tmp_path, sandbox=bad_sandbox)  # type: ignore[arg-type]

    with pytest.raises(ValueError, match="Invalid sandbox"):
        runner.run("hi", cwd=tmp_path, sandbox=bad_sandbox, dry_run=True)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# §3.1 Zero-Coverage Branches (Remaining Items 1-9)
# ---------------------------------------------------------------------------


def test_branch_load_context_files_non_utf8_empty_unreadable_and_omitted(
    tmp_path: Path,
) -> None:
    non_utf8 = tmp_path / "latin1.txt"
    non_utf8.write_bytes(b"\xff\xfe\xe9")

    fit = tmp_path / "fit.txt"
    fit.write_text("A" * 20, encoding="utf-8")

    partial = tmp_path / "partial.txt"
    partial.write_text("B" * 30, encoding="utf-8")

    omitted = tmp_path / "omitted.txt"
    omitted.write_text("C" * 30, encoding="utf-8")

    entries, warnings = load_context_files(
        ["   ", "latin1.txt", "fit.txt", "partial.txt", "omitted.txt"],
        str(tmp_path),
        max_file_chars=50,
        max_total_chars=25,
    )
    assert entries[0][0] == "<empty>"
    assert "empty path" in entries[0][1]
    assert "binary or non-UTF-8 file omitted" in entries[1][1]
    assert entries[2][1] == "A" * 20
    assert entries[3][1] == "B" * 5 + "\n... [truncated at total context limit of 25 chars]"
    assert "Omitted context file: omitted.txt" in entries[4][1]
    assert any("Ignored empty context file path" in w for w in warnings)
    assert any("not valid UTF-8" in w for w in warnings)
    assert any("truncated to fit total context limit" in w for w in warnings)
    assert any("omitted because total context limit" in w for w in warnings)

    if os.geteuid() != 0:
        unreadable = tmp_path / "secret.txt"
        unreadable.write_text("hidden", encoding="utf-8")
        unreadable.chmod(0o000)
        try:
            u_entries, u_warnings = load_context_files(["secret.txt"], str(tmp_path))
            assert "unreadable" in u_entries[0][1]
            assert any("Failed to read context file" in w for w in u_warnings)
        finally:
            unreadable.chmod(0o644)


@pytest.mark.parametrize("schema_content", ["[]", '"not-an-object"'])
def test_branch_cli_output_schema_non_object_json_rejected(
    tmp_path: Path,
    fake_codex: Path,
    capsys: pytest.CaptureFixture[str],
    schema_content: str,
) -> None:
    schema_file = tmp_path / "non_obj.json"
    schema_file.write_text(schema_content, encoding="utf-8")
    rc = cli_main(
        ["run", "--output-schema", str(schema_file), "--cwd", str(tmp_path), "--json", "hi"]
    )
    assert rc == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert "JSON object" in payload["error"]


def test_branch_resolve_codex_bin_bare_command_on_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    custom = bin_dir / "my-codex"
    custom.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    custom.chmod(0o755)

    monkeypatch.setenv("PATH", str(bin_dir))
    assert resolve_codex_bin("my-codex") == str(custom)

    monkeypatch.setenv("ASTRA_CODEX_BIN", "my-codex")
    assert resolve_codex_bin() == str(custom)

    with pytest.raises(FileNotFoundError, match="was not found on PATH"):
        resolve_codex_bin("missing-bare-codex")


def test_branch_check_health_version_failure_timeout_and_oserror(
    tmp_path: Path,
    fake_codex: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. codex --version non-zero
    monkeypatch.setenv("FAKE_CODEX_VERSION_RC", "2")
    monkeypatch.setenv("FAKE_CODEX_VERSION", "version check failed")
    h_ver_fail = CodexRunner().check_health()
    assert h_ver_fail.ok is False
    assert h_ver_fail.codex_found is True
    assert "version check failed" in (h_ver_fail.error or "")

    monkeypatch.delenv("FAKE_CODEX_VERSION_RC", raising=False)
    monkeypatch.delenv("FAKE_CODEX_VERSION", raising=False)

    # 2. codex --version TimeoutExpired and OSError
    def raise_timeout(*args: Any, **kwargs: Any) -> Any:
        raise subprocess.TimeoutExpired(cmd=["codex", "--version"], timeout=1.0)

    monkeypatch.setattr(subprocess, "run", raise_timeout)
    h_ver_to = CodexRunner().check_health()
    assert h_ver_to.ok is False
    assert "codex --version" in (h_ver_to.error or "")

    def raise_oserror(*args: Any, **kwargs: Any) -> Any:
        raise OSError("exec format error")

    monkeypatch.setattr(subprocess, "run", raise_oserror)
    h_ver_os = CodexRunner().check_health()
    assert h_ver_os.ok is False
    assert "codex --version" in (h_ver_os.error or "")

    # 3. codex login status TimeoutExpired / OSError after --version succeeds
    calls = 0

    def version_ok_then_timeout(*args: Any, **kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        if calls == 1:
            return subprocess.CompletedProcess(
                args=["codex", "--version"], returncode=0, stdout="codex-cli 0.172.0\n", stderr=""
            )
        raise subprocess.TimeoutExpired(cmd=["codex", "login", "status"], timeout=1.0)

    monkeypatch.setattr(subprocess, "run", version_ok_then_timeout)
    h_login_to = CodexRunner().check_health()
    assert h_login_to.ok is False
    assert h_login_to.version == "codex-cli 0.172.0"
    assert "codex login status" in (h_login_to.error or "")


def test_branch_runner_nonzero_top_errors_only_and_silent_nonzero(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    script = tmp_path / "err-codex"
    script.write_text(
        f"""#!{sys.executable}
import json, os, sys
if sys.argv[1:] == ["--version"]:
    print("codex-cli 0.172.0"); sys.exit(0)
if sys.argv[1:] == ["login", "status"]:
    print("Logged in using ChatGPT", file=sys.stderr); sys.exit(0)
sys.stdin.read()
mode = os.environ.get("ERR_MODE", "top_only")
if mode == "top_only":
    print(json.dumps({{"type": "error", "message": "top level failure"}}))
    sys.exit(3)
sys.exit(7)
""",
        encoding="utf-8",
    )
    script.chmod(0o755)
    monkeypatch.setenv("ASTRA_CODEX_BIN", str(script))

    monkeypatch.setenv("ERR_MODE", "top_only")
    res_top = CodexRunner().run("hi", cwd=tmp_path)
    assert res_top.ok is False
    assert res_top.exit_code == 3
    assert res_top.error == "top level failure"

    monkeypatch.setenv("ERR_MODE", "silent")
    res_silent = CodexRunner().run("hi", cwd=tmp_path)
    assert res_silent.ok is False
    assert res_silent.exit_code == 7
    assert res_silent.error == "codex exec exited with status 7"


# ---------------------------------------------------------------------------
# §3.2 Additional Unit Coverage (CLI, Runner SIGKILL, Delegator, MCP)
# ---------------------------------------------------------------------------


def test_unit_cli_argparse_json_error_markdown_and_prompt_edge_cases(
    tmp_path: Path,
    fake_codex: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # _AstraArgumentParser.error with --json
    with pytest.raises(SystemExit) as exc_info:
        cli_main(["run", "--json", "--unknown-flag"])
    assert exc_info.value.code == 2
    err_json = json.loads(capsys.readouterr().out)
    assert err_json["ok"] is False

    # doctor text output OK and UNHEALTHY
    assert cli_main(["doctor"]) == 0
    assert "Astra Subagent Doctor (OK)" in capsys.readouterr().out

    monkeypatch.setenv("FAKE_CODEX_LOGIN_RC", "1")
    assert cli_main(["doctor"]) == 1
    doc_bad = capsys.readouterr().out
    assert "Astra Subagent Doctor (UNHEALTHY)" in doc_bad
    assert "- Error:" in doc_bad
    monkeypatch.delenv("FAKE_CODEX_LOGIN_RC", raising=False)

    # run Markdown output on success & failure
    assert cli_main(["run", "--cwd", str(tmp_path), "hello"]) == 0
    assert "## Astra Delegation Result (SUCCESS)" in capsys.readouterr().out

    monkeypatch.setenv("FAKE_CODEX_MODE", "fail_json")
    assert cli_main(["run", "--cwd", str(tmp_path), "hello"]) == 1
    fail_cap = capsys.readouterr()
    assert "## Astra Delegation Result (FAILED)" in fail_cap.out
    assert "error:" in fail_cap.err
    monkeypatch.delenv("FAKE_CODEX_MODE", raising=False)

    # --timeout <= 0
    assert cli_main(["run", "--timeout", "0", "--json", "hello"]) == 2
    assert json.loads(capsys.readouterr().out)["ok"] is False

    # Missing --prompt-file and unreadable --prompt-file
    assert cli_main(["run", "--prompt-file", str(tmp_path / "missing.txt"), "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["ok"] is False

    bad_pf = tmp_path / "bad_utf8.txt"
    bad_pf.write_bytes(b"\xff\xfe")
    assert cli_main(["run", "--prompt-file", str(bad_pf), "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["ok"] is False

    # Missing --output-schema
    assert (
        cli_main(["run", "--output-schema", str(tmp_path / "no_schema.json"), "--json", "hello"])
        == 2
    )
    assert json.loads(capsys.readouterr().out)["ok"] is False

    # `run -` with TTY vs non-TTY stdin
    fake_tty = io.StringIO("ignored")
    fake_tty.isatty = lambda: True  # type: ignore[method-assign]
    monkeypatch.setattr(sys, "stdin", fake_tty)
    assert cli_main(["run", "--json", "-"]) == 2
    assert "TTY" in json.loads(capsys.readouterr().out)["error"]

    fake_pipe = io.StringIO("from pipe dash")
    fake_pipe.isatty = lambda: False  # type: ignore[method-assign]
    monkeypatch.setattr(sys, "stdin", fake_pipe)
    assert cli_main(["run", "--cwd", str(tmp_path), "--json", "-"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True


def test_unit_runner_sigkill_escalation_and_dry_run_explicit_bin_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Child ignores SIGTERM -> escalates to SIGKILL after 2s grace period.
    # Use /bin/sh with `trap '' TERM` so SIG_IGN is installed immediately (<5ms)
    # before timeout_s=0.5 expires, deterministically exercising SIGKILL escalation.
    stubborn = tmp_path / "stubborn-codex"
    stubborn.write_text(
        """#!/bin/sh
trap '' TERM
cat >/dev/null
printf '{"type":"thread.started","thread_id":"thr_stubborn"}\n'
sleep 30
""",
        encoding="utf-8",
    )
    stubborn.chmod(0o755)
    monkeypatch.setenv("ASTRA_CODEX_BIN", str(stubborn))

    runner = CodexRunner()
    res = runner.run("hi", cwd=tmp_path, timeout_s=0.5)
    assert res.ok is False
    assert res.timed_out is True
    assert res.exit_code is None
    assert res.thread_id == "thr_stubborn"
    assert res.duration_s >= 2.0

    with pytest.raises(ValueError, match="finite"):
        runner.run("hi", cwd=tmp_path, timeout_s=0)

    # dry_run=True re-raises FileNotFoundError when explicit codex_bin / ASTRA_CODEX_BIN is invalid
    monkeypatch.setenv("ASTRA_CODEX_BIN", str(tmp_path / "missing-explicit"))
    with pytest.raises(FileNotFoundError):
        CodexRunner().run("hi", cwd=tmp_path, dry_run=True)


def test_unit_delegator_markdown_states_and_empty_prompt_rejection() -> None:
    with pytest.raises(ValueError, match="Prompt must not be empty"):
        delegate_task(DelegationRequest(prompt="   "))

    timed_out_md = DelegationResult(
        ok=False,
        mode="design",
        model="gpt-6.3-astra",
        reasoning_effort="max",
        speed_tier="fast",
        effective_service_tier="default",
        cwd="/tmp",
        timed_out=True,
        usage={"input_tokens": 3},
        warnings=["warn one"],
        error="timed out",
    ).to_markdown()
    assert "## Astra Delegation Result (TIMED OUT)" in timed_out_md
    assert "fast -> default" in timed_out_md
    assert "### Warnings" in timed_out_md
    assert "### Error" in timed_out_md

    failed_md = DelegationResult(
        ok=False,
        mode="general",
        model="gpt-6.3-astra",
        reasoning_effort="max",
        speed_tier="fast",
        cwd="/tmp",
        exit_code=2,
        error="bad flag",
    ).to_markdown()
    assert "## Astra Delegation Result (FAILED)" in failed_md
    assert "Exit Code" in failed_md


@pytest.mark.asyncio
async def test_unit_mcp_invalid_sandbox_and_nonpositive_timeout(fake_codex: Path) -> None:
    server = create_server()
    with pytest.raises(ToolError, match="Invalid sandbox"):
        await server.call_tool(
            "delegate_to_astra",
            {"prompt": "hi", "sandbox": "root"},
        )

    with pytest.raises(ToolError, match="timeout_s must be finite and > 0"):
        await server.call_tool(
            "delegate_to_astra",
            {"prompt": "hi", "timeout_s": 0},
        )


# ---------------------------------------------------------------------------
# Round 2 Hardening (R2-1 .. R2-4): PermissionError & ENAMETOOLONG & doctor
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_r2_01_context_files_enametoolong_and_permission_denied_graceful(
    tmp_path: Path,
    fake_codex: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    long_path = "a" * 5000
    entries, warnings = load_context_files([long_path], str(tmp_path))
    assert len(entries) == 1
    assert "unreadable:" in entries[0][1]
    assert any("Failed to read context file" in w for w in warnings)

    req_long = DelegationRequest(
        prompt="hi",
        context_files=[long_path],
        cwd=str(tmp_path),
        dry_run=True,
    )
    res_long = delegate_task(req_long)
    assert res_long.ok is True
    assert "unreadable:" in res_long.rendered_prompt
    assert any("Failed to read context file" in w for w in res_long.warnings)

    rc_long = cli_main(
        ["dry-run", "--context-file", long_path, "--cwd", str(tmp_path), "--json", "hi"]
    )
    assert rc_long == 0
    cli_cap = capsys.readouterr()
    cli_payload = json.loads(cli_cap.out)
    assert cli_payload["ok"] is True
    assert "unreadable:" in cli_payload["rendered_prompt"]
    assert "Traceback" not in cli_cap.err

    server = create_server()
    mcp_long = await server.call_tool(
        "delegate_to_astra",
        {"prompt": "hi", "cwd": str(tmp_path), "context_files": [long_path], "dry_run": True},
    )
    assert mcp_long.is_error is False
    assert mcp_long.structured_content is not None
    assert mcp_long.structured_content["ok"] is True
    assert "unreadable:" in mcp_long.structured_content["rendered_prompt"]

    if os.geteuid() != 0:
        locked_dir = tmp_path / "locked_ctx_dir"
        locked_dir.mkdir()
        locked_file = locked_dir / "secret.txt"
        locked_file.write_text("top secret", encoding="utf-8")
        locked_dir.chmod(0o000)
        try:
            l_entries, l_warnings = load_context_files([str(locked_file)], str(tmp_path))
            assert len(l_entries) == 1
            assert "unreadable:" in l_entries[0][1]
            assert any("Failed to read context file" in w for w in l_warnings)

            rc_locked = cli_main(
                [
                    "dry-run",
                    "--context-file",
                    str(locked_file),
                    "--cwd",
                    str(tmp_path),
                    "--json",
                    "hi",
                ]
            )
            assert rc_locked == 0
            locked_cap = capsys.readouterr()
            assert json.loads(locked_cap.out)["ok"] is True
            assert "Traceback" not in locked_cap.err

            mcp_locked = await server.call_tool(
                "delegate_to_astra",
                {
                    "prompt": "hi",
                    "cwd": str(tmp_path),
                    "context_files": [str(locked_file)],
                    "dry_run": True,
                },
            )
            assert mcp_locked.is_error is False
            assert mcp_locked.structured_content is not None
            assert mcp_locked.structured_content["ok"] is True
            assert "unreadable:" in mcp_locked.structured_content["rendered_prompt"]
        finally:
            locked_dir.chmod(0o700)


@pytest.mark.asyncio
async def test_r2_01_mcp_and_cli_defense_in_depth_oserror(
    tmp_path: Path,
    fake_codex: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import astra_subagent.cli as cli_mod
    import astra_subagent.mcp_server as mcp_mod

    def raise_oserror(*args: Any, **kwargs: Any) -> Any:
        raise OSError("simulated filesystem fault")

    monkeypatch.setattr(cli_mod, "delegate_task", raise_oserror)
    rc = cli_main(["dry-run", "--cwd", str(tmp_path), "--json", "hi"])
    assert rc == 1
    cap = capsys.readouterr()
    payload = json.loads(cap.out)
    assert payload["ok"] is False
    assert "simulated filesystem fault" in payload["error"]
    assert "Traceback" not in cap.err

    server = create_server()
    monkeypatch.setattr(mcp_mod, "delegate_task", raise_oserror)
    with pytest.raises(ToolError, match="simulated filesystem fault"):
        await server.call_tool("delegate_to_astra", {"prompt": "hi", "dry_run": True})

    monkeypatch.setattr(CodexRunner, "check_health", raise_oserror)
    with pytest.raises(ToolError, match="simulated filesystem fault"):
        await server.call_tool("astra_health", {})


def test_r2_02_cli_prompt_file_and_output_schema_enametoolong_and_permission_denied(
    tmp_path: Path,
    fake_codex: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    long_path = "a" * 5000

    rc_pf_long = cli_main(["run", "--prompt-file", long_path, "--json"])
    assert rc_pf_long == 2
    cap_pf_long = capsys.readouterr()
    assert json.loads(cap_pf_long.out)["ok"] is False
    assert "Traceback" not in cap_pf_long.err

    rc_os_long = cli_main(["run", "--output-schema", long_path, "--json", "hi"])
    assert rc_os_long == 2
    cap_os_long = capsys.readouterr()
    assert json.loads(cap_os_long.out)["ok"] is False
    assert "Traceback" not in cap_os_long.err

    if os.geteuid() != 0:
        locked_dir = tmp_path / "locked_cli_dir"
        locked_dir.mkdir()
        locked_prompt = locked_dir / "prompt.txt"
        locked_prompt.write_text("hi", encoding="utf-8")
        locked_schema = locked_dir / "schema.json"
        locked_schema.write_text("{}", encoding="utf-8")
        locked_dir.chmod(0o000)
        try:
            rc_pf_lock = cli_main(["run", "--prompt-file", str(locked_prompt), "--json"])
            assert rc_pf_lock == 2
            cap_pf_lock = capsys.readouterr()
            assert json.loads(cap_pf_lock.out)["ok"] is False
            assert "Traceback" not in cap_pf_lock.err

            rc_os_lock = cli_main(["run", "--output-schema", str(locked_schema), "--json", "hi"])
            assert rc_os_lock == 2
            cap_os_lock = capsys.readouterr()
            assert json.loads(cap_os_lock.out)["ok"] is False
            assert "Traceback" not in cap_os_lock.err
        finally:
            locked_dir.chmod(0o700)


@pytest.mark.asyncio
async def test_r2_03_runner_cwd_enametoolong_and_permission_denied_graceful(
    tmp_path: Path,
    fake_codex: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    long_cwd = str(tmp_path / ("a" * 5000))
    runner = CodexRunner()
    res_long = runner.run("hi", cwd=long_cwd)
    assert res_long.ok is False
    assert res_long.exit_code is None
    assert "inaccessible" in (res_long.error or "").lower()

    rc_cli_long = cli_main(["run", "--cwd", long_cwd, "--json", "hi"])
    assert rc_cli_long == 1
    cap_cli_long = capsys.readouterr()
    assert json.loads(cap_cli_long.out)["ok"] is False
    assert "Traceback" not in cap_cli_long.err

    server = create_server()
    mcp_long = await server.call_tool("delegate_to_astra", {"prompt": "hi", "cwd": long_cwd})
    assert mcp_long.is_error is False
    assert mcp_long.structured_content is not None
    assert mcp_long.structured_content["ok"] is False
    assert "inaccessible" in (mcp_long.structured_content["error"] or "").lower()

    if os.geteuid() != 0:
        locked_parent = tmp_path / "locked_parent"
        locked_parent.mkdir()
        locked_sub = locked_parent / "sub"
        locked_sub.mkdir()
        locked_parent.chmod(0o000)
        try:
            res_locked_parent = runner.run("hi", cwd=locked_sub)
            assert res_locked_parent.ok is False
            assert res_locked_parent.exit_code is None
            assert "inaccessible" in (res_locked_parent.error or "").lower()
        finally:
            locked_parent.chmod(0o700)

        noexec_cwd = tmp_path / "noexec_cwd"
        noexec_cwd.mkdir()
        noexec_cwd.chmod(0o000)
        try:
            res_noexec = runner.run("hi", cwd=noexec_cwd)
            assert res_noexec.ok is False
            assert res_noexec.exit_code is None
            assert "Failed to launch codex subprocess" in (res_noexec.error or "")
        finally:
            noexec_cwd.chmod(0o700)


def test_r2_04_cli_doctor_invalid_env_timeout_exits_2_with_json(
    fake_codex: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ASTRA_TIMEOUT_S", "not-a-float")
    rc = cli_main(["doctor", "--json"])
    assert rc == 2
    cap = capsys.readouterr()
    payload = json.loads(cap.out)
    assert payload["ok"] is False
    assert "ASTRA_TIMEOUT_S" in payload["error"]
    assert "Traceback" not in cap.err
