"""Opaque-box E2E test harness for astra-subagent (Tiers 1-4).

Constraints enforced here:
- Uses ONLY Python stdlib + pytest (zero imports from astra_subagent, pydantic, or mcp).
- Defers all target path/binary existence checks to fixture runtime so
  `pytest --collect-only` succeeds with 0 errors even before M1/M2 exist.
- Provides a deterministic standalone fake `codex` executable and raw
  newline-delimited UTF-8 JSON-RPC 2.0 MCP stdio client.
"""

from __future__ import annotations

import json
import os
import queue
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import pytest

DEFAULT_REPO_DIR = Path(__file__).resolve().parents[1]
DEFAULT_PLUGIN_DIR = Path.home() / ".gemini" / "config" / "plugins" / "astra-subagent"
DEFAULT_GLOBAL_MCP_CONFIG = Path.home() / ".gemini" / "config" / "mcp_config.json"
DEFAULT_GLOBAL_CONFIG = Path.home() / ".gemini" / "config" / "config.json"
DEFAULT_REAL_CODEX_BIN = Path(shutil.which("codex") or "/opt/homebrew/bin/codex")

E2E_MARKERS = {
    "tier1": "Tier 1 opaque-box feature coverage tests (F1-F8)",
    "tier2": "Tier 2 opaque-box boundary, corner, and negative tests (F1-F8)",
    "tier3": "Tier 3 cross-feature pairwise combination tests (all 28 pairs of F1-F8)",
    "tier4": "Tier 4 end-to-end real-world scenario workloads",
    "live": (
        "Live tests calling the real installed codex CLI "
        "(requires --run-live or ASTRA_E2E_LIVE=1)"
    ),
    "mcp": "Tests exercising the stdio MCP server (astra-subagent-mcp)",
    "plugin": "Tests exercising the global Antigravity plugin bundle",
}


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--run-live",
        action="store_true",
        default=False,
        help="Run @pytest.mark.live tests against the real codex CLI.",
    )
    parser.addoption(
        "--allow-missing-targets",
        action="store_true",
        default=False,
        help=(
            "Skip tests instead of failing when M1/M2 target binaries "
            "or plugin files do not exist yet."
        ),
    )


def pytest_configure(config: pytest.Config) -> None:
    for name, desc in E2E_MARKERS.items():
        config.addinivalue_line("markers", f"{name}: {desc}")


def _env_truthy(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes", "on"}


def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
    run_live = bool(config.getoption("--run-live")) or _env_truthy("ASTRA_E2E_LIVE")
    if run_live:
        return
    skip_live = pytest.mark.skip(
        reason="Live codex tests skipped by default; pass --run-live or set ASTRA_E2E_LIVE=1."
    )
    for item in items:
        if "live" in item.keywords:
            item.add_marker(skip_live)


def _allow_missing(request: pytest.FixtureRequest) -> bool:
    return bool(request.config.getoption("--allow-missing-targets")) or _env_truthy(
        "ASTRA_E2E_ALLOW_MISSING"
    )


def _require_executable(path: Path, label: str, allow_missing: bool) -> Path:
    if not path.exists():
        msg = f"Missing E2E target {label}: {path}"
        if allow_missing:
            pytest.skip(msg)
        pytest.fail(msg)
    if not path.is_file() or not os.access(path, os.X_OK):
        msg = f"Target {label} exists but is not executable: {path}"
        if allow_missing:
            pytest.skip(msg)
        pytest.fail(msg)
    return path


def _require_dir(path: Path, label: str, allow_missing: bool) -> Path:
    if not path.is_dir():
        msg = f"Missing E2E target directory {label}: {path}"
        if allow_missing:
            pytest.skip(msg)
        pytest.fail(msg)
    return path


# ---------------------------------------------------------------------------
# Deterministic standalone fake `codex` simulator script
# ---------------------------------------------------------------------------

FAKE_CODEX_SCRIPT = r'''#!/usr/bin/env python3
"""Deterministic fake `codex` CLI executable for opaque-box E2E tests."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any


def _write_trace(record: dict[str, Any]) -> None:
    trace_file = os.environ.get("FAKE_CODEX_TRACE_FILE")
    if trace_file:
        p = Path(trace_file)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(record, indent=2), encoding="utf-8")

    log_file = os.environ.get("FAKE_CODEX_LOG")
    if log_file:
        p = Path(log_file)
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record) + "\n")


def _synthesize_from_schema(schema: dict[str, Any] | None) -> str:
    if not isinstance(schema, dict):
        return json.dumps({"answer": 4})
    props = schema.get("properties")
    required = schema.get("required") or []
    if not isinstance(props, dict):
        return json.dumps({"answer": 4})
    obj: dict[str, Any] = {}
    keys = list(required) if required else list(props.keys())
    for k in keys:
        spec = props.get(k, {}) if isinstance(props.get(k), dict) else {}
        t = spec.get("type", "string")
        if t == "integer":
            obj[k] = 4
        elif t == "number":
            obj[k] = 4.0
        elif t == "boolean":
            obj[k] = True
        elif t == "array":
            obj[k] = ["item-1"]
        elif t == "object":
            obj[k] = {}
        else:
            obj[k] = "low" if k == "risk_level" else "ok"
    return json.dumps(obj)


def _emit_jsonl(event: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(event) + "\n")
    sys.stdout.flush()


def _handle_exec(args: list[str]) -> int:
    model: str | None = None
    configs: list[str] = []
    sandbox: str | None = None
    cd_dir: str | None = None
    output_file: str | None = None
    output_schema_path: str | None = None
    json_mode = False
    ephemeral = False
    ignore_user_config = False
    ignore_rules = False
    skip_git_repo_check = False
    color_mode: str | None = None
    flags_present: list[str] = []
    positional: list[str] = []

    i = 0
    end_of_flags = False
    while i < len(args):
        tok = args[i]
        if end_of_flags:
            positional.append(tok)
            i += 1
            continue
        if tok == "--":
            end_of_flags = True
            i += 1
            continue
        if tok in {"-m", "--model"} and i + 1 < len(args):
            flags_present.append(tok)
            model = args[i + 1]
            i += 2
            continue
        if tok in {"-c", "--config"} and i + 1 < len(args):
            flags_present.append(tok)
            configs.append(args[i + 1])
            i += 2
            continue
        if tok in {"-s", "--sandbox"} and i + 1 < len(args):
            flags_present.append(tok)
            sandbox = args[i + 1]
            i += 2
            continue
        if tok in {"-C", "--cd"} and i + 1 < len(args):
            flags_present.append(tok)
            cd_dir = args[i + 1]
            i += 2
            continue
        if tok in {"-o", "--output-last-message"} and i + 1 < len(args):
            flags_present.append(tok)
            output_file = args[i + 1]
            i += 2
            continue
        if tok == "--output-schema" and i + 1 < len(args):
            flags_present.append(tok)
            output_schema_path = args[i + 1]
            i += 2
            continue
        if tok == "--color" and i + 1 < len(args):
            flags_present.append(tok)
            color_mode = args[i + 1]
            i += 2
            continue
        if tok == "--json":
            flags_present.append(tok)
            json_mode = True
            i += 1
            continue
        if tok == "--ephemeral":
            flags_present.append(tok)
            ephemeral = True
            i += 1
            continue
        if tok == "--ignore-user-config":
            flags_present.append(tok)
            ignore_user_config = True
            i += 1
            continue
        if tok == "--ignore-rules":
            flags_present.append(tok)
            ignore_rules = True
            i += 1
            continue
        if tok == "--skip-git-repo-check":
            flags_present.append(tok)
            skip_git_repo_check = True
            i += 1
            continue
        if tok == "-":
            positional.append(tok)
            i += 1
            continue
        if tok.startswith("-"):
            sys.stderr.write(f"error: unexpected argument '{tok}' found\n")
            sys.stderr.flush()
            return 2
        positional.append(tok)
        i += 1

    positional_prompt = positional[0] if positional else None
    stdin_text = ""
    if positional_prompt == "-" or (positional_prompt is None and not sys.stdin.isatty()):
        stdin_text = sys.stdin.read()

    schema_content: str | None = None
    schema_json: dict[str, Any] | None = None
    if output_schema_path:
        sp = Path(output_schema_path)
        if sp.is_file():
            schema_content = sp.read_text(encoding="utf-8")
            try:
                parsed = json.loads(schema_content)
                if isinstance(parsed, dict):
                    schema_json = parsed
            except json.JSONDecodeError:
                schema_json = None

    trace_record: dict[str, Any] = {
        "argv": sys.argv,
        "cwd": os.getcwd(),
        "stdin": stdin_text,
        "positional_prompt": positional_prompt,
        "model": model,
        "configs": configs,
        "sandbox": sandbox,
        "cd_dir": cd_dir,
        "output_file": output_file,
        "output_schema_path": output_schema_path,
        "output_schema_content": schema_content,
        "output_schema_json": schema_json,
        "json_mode": json_mode,
        "ephemeral": ephemeral,
        "ignore_user_config": ignore_user_config,
        "ignore_rules": ignore_rules,
        "skip_git_repo_check": skip_git_repo_check,
        "color_mode": color_mode,
        "flags_present": flags_present,
        "env_codex_home": os.environ.get("CODEX_HOME"),
    }
    _write_trace(trace_record)

    if cd_dir is not None and not Path(cd_dir).is_dir():
        sys.stderr.write("Error: No such file or directory (os error 2)\n")
        sys.stderr.flush()
        return 1

    mode = (
        os.environ.get("FAKE_CODEX_MODE")
        or os.environ.get("FAKE_CODEX_SCENARIO")
        or "success"
    )

    if mode == "empty_stdin" or (positional_prompt == "-" and not stdin_text):
        sys.stderr.write("No prompt provided via stdin.\n")
        sys.stderr.flush()
        return 1

    if mode == "usage_error":
        sys.stderr.write("error: unexpected argument '--fast' found\n")
        sys.stderr.flush()
        return 2

    if mode == "bad_cwd":
        sys.stderr.write("Error: No such file or directory (os error 2)\n")
        sys.stderr.flush()
        return 1

    if mode == "stderr_fail":
        msg = os.environ.get("FAKE_CODEX_STDERR", "Error: No such file or directory (os error 2)")
        sys.stderr.write(msg + "\n")
        sys.stderr.flush()
        return int(os.environ.get("FAKE_CODEX_EXIT_CODE", "1"))

    if mode == "sigkill":
        os.kill(os.getpid(), signal.SIGKILL)
        return 137

    if mode in {"sleep", "sleep_timeout", "partial_timeout"}:
        if json_mode and mode in {"sleep_timeout", "partial_timeout"}:
            _emit_jsonl(
                {
                    "type": "thread.started",
                    "thread_id": os.environ.get("FAKE_CODEX_THREAD_ID", "t-partial-123"),
                }
            )
            _emit_jsonl({"type": "turn.started"})
            _emit_jsonl(
                {
                    "type": "item.completed",
                    "item": {
                        "id": "item_partial",
                        "type": "reasoning",
                        "text": "partial reasoning before timeout",
                    },
                }
            )
        if os.environ.get("FAKE_CODEX_SPAWN_CHILD") == "1":
            child = subprocess.Popen(
                [
                    sys.executable,
                    "-c",
                    (
                        "import signal, time; "
                        "signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)"
                    ),
                ],
                stdout=sys.stdout,
                stderr=sys.stderr,
            )
            pid_file = os.environ.get("FAKE_CODEX_CHILD_PID_FILE")
            if pid_file:
                Path(pid_file).write_text(str(child.pid), encoding="utf-8")
        if os.environ.get("FAKE_CODEX_IGNORE_SIGTERM") == "1":
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
        sleep_s = float(
            os.environ.get("FAKE_CODEX_SLEEP_SEC")
            or os.environ.get("FAKE_CODEX_SLEEP_S")
            or "30"
        )
        time.sleep(sleep_s)
        return 0

    if mode == "turn_failed":
        err_msg = os.environ.get("FAKE_CODEX_ERROR_MSG", "Simulated model failure")
        if json_mode:
            _emit_jsonl(
                {
                    "type": "thread.started",
                    "thread_id": os.environ.get("FAKE_CODEX_THREAD_ID", "t-fail-123"),
                }
            )
            _emit_jsonl({"type": "turn.started"})
            if os.environ.get("FAKE_CODEX_MULTI_WARNINGS") == "1":
                _emit_jsonl(
                    {
                        "type": "item.completed",
                        "item": {
                            "id": "item_warn_1",
                            "type": "error",
                            "message": "Warning one: simulated non-fatal issue",
                        },
                    }
                )
                _emit_jsonl(
                    {
                        "type": "item.completed",
                        "item": {
                            "id": "item_warn_2",
                            "type": "error",
                            "message": "Warning two: simulated deprecation notice",
                        },
                    }
                )
            else:
                _emit_jsonl(
                    {
                        "type": "item.completed",
                        "item": {
                            "id": "item_err_0",
                            "type": "error",
                            "message": err_msg,
                        },
                    }
                )
            _emit_jsonl({"type": "error", "message": err_msg})
            _emit_jsonl({"type": "turn.failed", "error": {"message": err_msg}})
        return 1

    extra_stderr = os.environ.get("FAKE_CODEX_STDERR")
    if extra_stderr:
        sys.stderr.write(extra_stderr + "\n")
        sys.stderr.flush()

    if mode == "json_schema":
        answer = os.environ.get("FAKE_CODEX_ANSWER")
        if answer is None:
            answer = _synthesize_from_schema(schema_json)
    elif mode in {"no_last_msg_file", "missing_o_file"}:
        answer = os.environ.get("FAKE_CODEX_ANSWER", "FromJSONLOnly")
    elif mode == "last_msg_only":
        answer = os.environ.get("FAKE_CODEX_ANSWER", "FromLastMsgOnly")
    elif mode == "warning_tier" or mode == "ultrafast_warning":
        answer = os.environ.get("FAKE_CODEX_ANSWER", "Done with warning")
    elif mode == "noisy_jsonl":
        answer = os.environ.get("FAKE_CODEX_ANSWER", "CleanDespiteNoise")
    else:
        answer = os.environ.get("FAKE_CODEX_ANSWER", "OK")

    if output_file and mode not in {"no_last_msg_file", "missing_o_file"}:
        out_p = Path(output_file)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(answer, encoding="utf-8")

    thread_id = os.environ.get("FAKE_CODEX_THREAD_ID", "t-123")
    usage = {
        "input_tokens": 100,
        "cached_input_tokens": 50,
        "cache_write_input_tokens": 0,
        "output_tokens": 20,
        "reasoning_output_tokens": 12,
    }

    if json_mode:
        _emit_jsonl({"type": "thread.started", "thread_id": thread_id})
        if mode == "noisy_jsonl":
            sys.stdout.write("WARN raw diagnostic noise\n")
            sys.stdout.flush()
        _emit_jsonl({"type": "turn.started"})
        if mode in {"warning_tier", "ultrafast_warning"}:
            _emit_jsonl(
                {
                    "type": "item.completed",
                    "item": {
                        "id": "item_warn",
                        "type": "error",
                        "message": (
                            "Configured service tier `ultrafast` is not advertised as "
                            "supported for model `gpt-6.3-astra` and will be omitted "
                            "from requests."
                        ),
                    },
                }
            )
        _emit_jsonl(
            {
                "type": "item.completed",
                "item": {"id": "item_0", "type": "reasoning", "text": "thinking..."},
            }
        )
        _emit_jsonl(
            {
                "type": "item.completed",
                "item": {
                    "id": "item_1",
                    "type": "command_execution",
                    "command": "ls",
                    "aggregated_output": "",
                    "exit_code": 0,
                    "status": "completed",
                },
            }
        )
        if mode != "last_msg_only":
            _emit_jsonl(
                {
                    "type": "item.completed",
                    "item": {"id": "item_2", "type": "agent_message", "text": answer},
                }
            )
        _emit_jsonl({"type": "turn.completed", "usage": usage})
    else:
        sys.stdout.write(answer + "\n")
        sys.stdout.flush()

    return int(os.environ.get("FAKE_CODEX_EXIT_CODE", "0"))


def main(argv: list[str]) -> int:
    if len(argv) >= 2 and argv[1] == "--version":
        ver = os.environ.get("FAKE_CODEX_VERSION", "codex-cli 0.172.0")
        sys.stdout.write(ver + "\n")
        sys.stdout.flush()
        return 0

    if len(argv) >= 3 and argv[1] == "login" and argv[2] == "status":
        login_sleep = os.environ.get("FAKE_CODEX_LOGIN_SLEEP")
        if login_sleep:
            time.sleep(float(login_sleep))
        logged_in_flag = os.environ.get("FAKE_CODEX_LOGGED_IN", "1")
        rc_env = os.environ.get("FAKE_CODEX_LOGIN_RC")
        rc = int(rc_env) if rc_env is not None else (0 if logged_in_flag != "0" else 1)
        default_msg = "Logged in using ChatGPT" if rc == 0 else "Not logged in"
        msg = os.environ.get("FAKE_CODEX_LOGIN_STATUS", default_msg)
        sys.stderr.write(msg + "\n")
        sys.stderr.flush()
        return rc

    if len(argv) >= 2 and argv[1] == "exec":
        return _handle_exec(argv[2:])

    sys.stderr.write(f"error: unsupported fake codex args: {argv[1:]}\n")
    sys.stderr.flush()
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
'''


# ---------------------------------------------------------------------------
# Raw newline-delimited UTF-8 JSON-RPC 2.0 MCP Stdio Client
# ---------------------------------------------------------------------------


class McpStdioClient:
    """Minimal dependency-free stdio MCP client (newline-delimited UTF-8 JSON-RPC 2.0)."""

    def __init__(
        self,
        cmd: list[str],
        *,
        env: dict[str, str] | None = None,
        cwd: str | Path | None = None,
    ) -> None:
        self.cmd = list(cmd)
        self.proc = subprocess.Popen(
            self.cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            bufsize=1,
            env=env,
            cwd=str(cwd) if cwd is not None else None,
        )
        self._line_queue: queue.Queue[str | None] = queue.Queue()
        self._stderr_lines: list[str] = []
        self.raw_stdout_lines: list[str] = []
        self._next_id = 1
        self._closed = False

        self._stdout_thread = threading.Thread(target=self._read_stdout, daemon=True)
        self._stderr_thread = threading.Thread(target=self._read_stderr, daemon=True)
        self._stdout_thread.start()
        self._stderr_thread.start()

    def _read_stdout(self) -> None:
        assert self.proc.stdout is not None
        try:
            for line in self.proc.stdout:
                self.raw_stdout_lines.append(line)
                self._line_queue.put(line)
        finally:
            self._line_queue.put(None)

    def _read_stderr(self) -> None:
        assert self.proc.stderr is not None
        for line in self.proc.stderr:
            self._stderr_lines.append(line)

    @property
    def stderr_text(self) -> str:
        return "".join(self._stderr_lines)

    def send_raw(self, raw_line: str) -> None:
        assert self.proc.stdin is not None
        if not raw_line.endswith("\n"):
            raw_line += "\n"
        self.proc.stdin.write(raw_line)
        self.proc.stdin.flush()

    def send_json(self, payload: dict[str, Any]) -> None:
        self.send_raw(json.dumps(payload))

    def read_message(self, timeout: float = 15.0) -> dict[str, Any]:
        try:
            line = self._line_queue.get(timeout=timeout)
        except queue.Empty as exc:
            raise TimeoutError(
                f"Timed out after {timeout}s waiting for MCP stdout JSON-RPC line.\n"
                f"Stderr:\n{self.stderr_text}"
            ) from exc
        if line is None:
            raise EOFError(
                f"MCP server closed stdout unexpectedly (rc={self.proc.poll()}).\n"
                f"Stderr:\n{self.stderr_text}"
            )
        stripped = line.strip()
        try:
            parsed = json.loads(stripped)
        except json.JSONDecodeError as exc:
            raise AssertionError(
                f"Non-JSON line leaked to MCP stdout: {line!r}\nStderr:\n{self.stderr_text}"
            ) from exc
        if not isinstance(parsed, dict):
            raise AssertionError(f"Expected JSON object on MCP stdout, got: {parsed!r}")
        return parsed

    def request(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        req_id: int | None = None,
        timeout: float = 15.0,
    ) -> dict[str, Any]:
        rid = req_id if req_id is not None else self._next_id
        self._next_id = max(self._next_id + 1, rid + 1)
        msg: dict[str, Any] = {"jsonrpc": "2.0", "id": rid, "method": method}
        if params is not None:
            msg["params"] = params
        self.send_json(msg)
        deadline = time.monotonic() + timeout
        while True:
            remaining = max(0.05, deadline - time.monotonic())
            resp = self.read_message(timeout=remaining)
            if resp.get("id") == rid:
                return resp
            if time.monotonic() >= deadline:
                raise TimeoutError(
                    f"Timed out waiting for response id={rid} to {method}"
                )

    def initialize(
        self,
        *,
        protocol_version: str = "2025-03-26",
        timeout: float = 15.0,
    ) -> dict[str, Any]:
        resp = self.request(
            "initialize",
            {
                "protocolVersion": protocol_version,
                "capabilities": {},
                "clientInfo": {"name": "astra-tests-e2e", "version": "1.0.0"},
            },
            timeout=timeout,
        )
        assert "result" in resp, f"initialize failed: {resp!r}\nStderr:\n{self.stderr_text}"
        result = resp["result"]
        assert "protocolVersion" in result
        assert "serverInfo" in result
        self.send_json({"jsonrpc": "2.0", "method": "notifications/initialized"})
        return result

    def list_tools(self, *, timeout: float = 15.0) -> list[dict[str, Any]]:
        resp = self.request("tools/list", {}, timeout=timeout)
        assert "result" in resp, f"tools/list failed: {resp!r}"
        tools = resp["result"].get("tools")
        assert isinstance(tools, list)
        return tools

    def call_tool(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
        *,
        req_id: int | None = None,
        timeout: float = 15.0,
    ) -> dict[str, Any]:
        return self.request(
            "tools/call",
            {"name": name, "arguments": arguments if arguments is not None else {}},
            req_id=req_id,
            timeout=timeout,
        )

    @staticmethod
    def extract_tool_payload(resp: dict[str, Any]) -> dict[str, Any]:
        result = resp.get("result")
        assert isinstance(result, dict), f"Missing result in tool response: {resp!r}"
        sc = result.get("structuredContent")
        if isinstance(sc, dict):
            if "result" in sc and len(sc) == 1 and isinstance(sc["result"], dict):
                return sc["result"]
            return sc
        content = result.get("content") or []
        assert isinstance(content, list) and content, f"Empty tool content: {resp!r}"
        first = content[0]
        text = first.get("text") if isinstance(first, dict) else None
        assert isinstance(text, str), f"Expected text content in tool response: {resp!r}"
        parsed = json.loads(text)
        assert isinstance(parsed, dict), f"Expected JSON dict payload, got: {parsed!r}"
        return parsed

    def close(self, timeout: float = 5.0) -> int | None:
        if self._closed:
            return self.proc.returncode
        self._closed = True
        try:
            if self.proc.stdin and not self.proc.stdin.closed:
                self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=2.0)
        self._stdout_thread.join(timeout=1.0)
        self._stderr_thread.join(timeout=1.0)
        return self.proc.returncode


# ---------------------------------------------------------------------------
# Shared lightweight frontmatter & environment helpers
# ---------------------------------------------------------------------------


def parse_yaml_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """Stdlib-only YAML frontmatter parser for SKILL.md and agents/*.md."""
    normalized = text.replace("\r\n", "\n")
    if not normalized.startswith("---\n"):
        raise AssertionError("Markdown file must start with YAML frontmatter '---'")
    end_idx = normalized.find("\n---\n", 4)
    if end_idx == -1:
        if normalized.endswith("\n---"):
            end_idx = len(normalized) - 4
            body = ""
        else:
            raise AssertionError("Unterminated YAML frontmatter block")
    else:
        body = normalized[end_idx + 5 :]
    raw_fm = normalized[4:end_idx]

    data: dict[str, Any] = {}
    current_list_key: str | None = None
    lines = raw_fm.splitlines()
    idx = 0
    while idx < len(lines):
        line = lines[idx]
        idx += 1
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        list_match = re.match(r"^\s*-\s+(.*)$", line)
        if list_match and current_list_key is not None:
            val = list_match.group(1).strip().strip("'\"")
            assert isinstance(data[current_list_key], list)
            data[current_list_key].append(val)
            continue
        kv_match = re.match(r"^([A-Za-z0-9_-]+)\s*:\s*(.*)$", line)
        if not kv_match:
            continue
        key, raw_val = kv_match.group(1), kv_match.group(2).strip()
        current_list_key = None
        if raw_val in {">", "|", ">-", "|-"}:
            block_lines: list[str] = []
            while idx < len(lines) and (
                lines[idx].startswith(" ")
                or lines[idx].startswith("\t")
                or lines[idx].strip() == ""
            ):
                block_lines.append(lines[idx].strip())
                idx += 1
            data[key] = " ".join(part for part in block_lines if part).strip()
        elif raw_val == "":
            data[key] = []
            current_list_key = key
        elif raw_val.startswith("[") and raw_val.endswith("]"):
            inner = raw_val[1:-1].strip()
            data[key] = (
                [x.strip().strip("'\"") for x in inner.split(",") if x.strip()]
                if inner
                else []
            )
        elif raw_val.lower() == "true":
            data[key] = True
        elif raw_val.lower() == "false":
            data[key] = False
        else:
            data[key] = raw_val.strip("'\"")
    return data, body


def write_fake_codex(target_path: Path) -> Path:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    target_path.write_text(FAKE_CODEX_SCRIPT, encoding="utf-8")
    target_path.chmod(0o755)
    return target_path


# ---------------------------------------------------------------------------
# Runtime target fixtures (deferred resolution)
# ---------------------------------------------------------------------------


@pytest.fixture(scope="session")
def astra_repo_dir(request: pytest.FixtureRequest) -> Path:
    p = Path(os.environ.get("ASTRA_REPO_DIR", str(DEFAULT_REPO_DIR)))
    return _require_dir(p, "ASTRA_REPO_DIR", _allow_missing(request))


@pytest.fixture(scope="session")
def astra_bin(request: pytest.FixtureRequest) -> Path:
    repo = Path(os.environ.get("ASTRA_REPO_DIR", str(DEFAULT_REPO_DIR)))
    default_bin = repo / ".venv" / "bin" / "astra-subagent"
    p = Path(os.environ.get("ASTRA_BIN", str(default_bin)))
    return _require_executable(p, "ASTRA_BIN", _allow_missing(request))


@pytest.fixture(scope="session")
def astra_mcp_bin(request: pytest.FixtureRequest) -> Path:
    repo = Path(os.environ.get("ASTRA_REPO_DIR", str(DEFAULT_REPO_DIR)))
    default_bin = repo / ".venv" / "bin" / "astra-subagent-mcp"
    p = Path(os.environ.get("ASTRA_MCP_BIN", str(default_bin)))
    return _require_executable(p, "ASTRA_MCP_BIN", _allow_missing(request))


@pytest.fixture(scope="session")
def astra_python_bin(request: pytest.FixtureRequest) -> Path:
    repo = Path(os.environ.get("ASTRA_REPO_DIR", str(DEFAULT_REPO_DIR)))
    default_bin = repo / ".venv" / "bin" / "python"
    p = Path(os.environ.get("ASTRA_PYTHON_BIN", str(default_bin)))
    return _require_executable(p, "ASTRA_PYTHON_BIN", _allow_missing(request))


@pytest.fixture(scope="session")
def plugin_dir(
    request: pytest.FixtureRequest,
    tmp_path_factory: pytest.TempPathFactory,
    astra_bin: Path,
    astra_mcp_bin: Path,
) -> Path:
    explicit = os.environ.get("ASTRA_PLUGIN_DIR")
    if explicit:
        return _require_dir(Path(explicit), "ASTRA_PLUGIN_DIR", _allow_missing(request))
    if DEFAULT_PLUGIN_DIR.is_dir():
        return DEFAULT_PLUGIN_DIR
    # On clean CI environments without a preinstalled ~/.gemini plugin, install into a temp dir.
    staged = tmp_path_factory.mktemp("astra_plugin") / "astra-subagent"
    proc = subprocess.run(
        [
            str(astra_bin),
            "plugin",
            "install",
            "--plugin-dir",
            str(staged),
            "--mcp-command",
            str(astra_mcp_bin),
            "--cli-command",
            str(astra_bin),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"Failed staging plugin for E2E: {proc.stdout}\n{proc.stderr}"
    return staged


@pytest.fixture
def fake_codex(tmp_path: Path) -> Path:
    """Create primary deterministic fake `codex` binary in isolated fake_bin/."""
    return write_fake_codex(tmp_path / "fake_bin" / "codex")


@pytest.fixture
def empty_bin(tmp_path: Path) -> Path:
    d = tmp_path / "empty_bin"
    d.mkdir(parents=True, exist_ok=True)
    return d


@pytest.fixture
def make_codex_env(fake_codex: Path, tmp_path: Path):
    """Build isolated subprocess environments for fake or live codex execution."""

    def _make(
        *,
        via: str = "env",
        codex_bin: Path | str | None = None,
        extra_env: dict[str, str] | None = None,
        trace_file: Path | None = None,
        log_file: Path | None = None,
        codex_home: Path | None = None,
    ) -> dict[str, str]:
        env = dict(os.environ)
        for k in list(env):
            if k.startswith("FAKE_CODEX_") or k == "ASTRA_CODEX_BIN":
                env.pop(k, None)

        target_bin = Path(codex_bin) if codex_bin is not None else fake_codex
        if via == "env":
            env["PATH"] = "/usr/bin:/bin"
            env["ASTRA_CODEX_BIN"] = str(target_bin)
        elif via == "path":
            env["PATH"] = f"{target_bin.parent}:/usr/bin:/bin"
        elif via == "unset_empty_env":
            env["ASTRA_CODEX_BIN"] = ""
            env["PATH"] = f"{target_bin.parent}:/usr/bin:/bin"
        elif via == "missing":
            missing_dir = tmp_path / "empty_path"
            missing_dir.mkdir(parents=True, exist_ok=True)
            env["PATH"] = f"{missing_dir}:/usr/bin:/bin"
            env["ASTRA_CODEX_BIN"] = "/nonexistent/codex_binary_xyz"
        elif via == "live":
            real_bin = Path(os.environ.get("ASTRA_LIVE_CODEX_BIN", str(DEFAULT_REAL_CODEX_BIN)))
            if shutil.which("codex") is None and real_bin.exists():
                env["PATH"] = f"{real_bin.parent}:{env.get('PATH', '/usr/bin:/bin')}"
            env["ASTRA_CODEX_BIN"] = str(real_bin)
        else:
            raise ValueError(f"Unknown make_codex_env mode: {via!r}")

        if trace_file is not None:
            env["FAKE_CODEX_TRACE_FILE"] = str(trace_file)
        if log_file is not None:
            env["FAKE_CODEX_LOG"] = str(log_file)
        if codex_home is not None:
            env["CODEX_HOME"] = str(codex_home)
        if extra_env:
            env.update(extra_env)
        return env

    return _make


@pytest.fixture
def mcp_session():
    """Factory fixture spawning McpStdioClient and guaranteeing cleanup on teardown."""
    clients: list[McpStdioClient] = []

    def _spawn(
        cmd: list[str],
        *,
        env: dict[str, str] | None = None,
        cwd: str | Path | None = None,
        auto_init: bool = True,
    ) -> McpStdioClient:
        client = McpStdioClient(cmd, env=env, cwd=cwd)
        clients.append(client)
        if auto_init:
            client.initialize()
        return client

    yield _spawn

    for client in reversed(clients):
        client.close()


@pytest.fixture
def run_cli(astra_bin: Path):
    """Run `astra-subagent` CLI as an opaque subprocess."""

    def _run(
        args: list[str],
        *,
        env: dict[str, str],
        cwd: str | Path | None = None,
        input_text: str | None = None,
        stdin_devnull: bool = False,
        timeout: float = 20.0,
        bin_path: Path | None = None,
    ) -> subprocess.CompletedProcess[str]:
        exe = bin_path if bin_path is not None else astra_bin
        kwargs: dict[str, Any] = {
            "capture_output": True,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "env": env,
            "cwd": str(cwd) if cwd is not None else None,
            "timeout": timeout,
        }
        if stdin_devnull:
            kwargs["stdin"] = subprocess.DEVNULL
        elif input_text is not None:
            kwargs["input"] = input_text
        return subprocess.run([str(exe), *args], **kwargs)

    return _run


@pytest.fixture
def parse_frontmatter():
    return parse_yaml_frontmatter


@pytest.fixture
def create_fake_codex():
    return write_fake_codex


@pytest.fixture
def extract_tool_payload():
    return McpStdioClient.extract_tool_payload
