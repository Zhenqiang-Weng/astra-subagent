"""Low-level subprocess wrapper and JSONL parser for `codex exec`."""

from __future__ import annotations

import json
import math
import os
import signal
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, get_args

from pydantic import BaseModel, Field

from astra_subagent.config import AstraConfig, SandboxMode, resolve_codex_bin

VALID_SANDBOXES = set(get_args(SandboxMode))
_UNSET: Any = object()
REQUIRED_EXEC_FLAGS: tuple[str, ...] = (
    "--ephemeral",
    "--ignore-user-config",
    "--ignore-rules",
    "--skip-git-repo-check",
    "--json",
    "--color",
    "--output-schema",
    "-s",
    "-o",
    "-C",
    "-m",
    "-c",
)


class CodexRunResult(BaseModel):
    """Structured result from a single `codex exec` invocation."""

    ok: bool
    exit_code: int | None = None
    timed_out: bool = False
    answer: str = ""
    thread_id: str | None = None
    model: str
    reasoning_effort: str
    speed_tier: str
    effective_service_tier: str | None = None
    usage: dict[str, int] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
    error: str | None = None
    stderr: str = ""
    events: list[dict[str, Any]] = Field(default_factory=list)
    command: list[str] = Field(default_factory=list)
    duration_s: float = 0.0
    dry_run: bool = False


class CodexHealth(BaseModel):
    """Health check diagnostics for the local `codex` CLI."""

    ok: bool
    codex_found: bool
    codex_bin: str | None = None
    version: str | None = None
    logged_in: bool = False
    login_status: str = ""
    model: str
    reasoning_effort: str
    speed_tier: str
    error: str | None = None


def _dedupe_preserve_order(items: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            result.append(item)
    return result


def _extract_error_message(value: Any) -> str | None:
    if isinstance(value, str):
        stripped = value.strip()
        return stripped if stripped else None
    if isinstance(value, dict):
        for key in ("message", "text", "error"):
            nested = value.get(key)
            if isinstance(nested, str) and nested.strip():
                return nested.strip()
    return None


def parse_jsonl_events(stdout: str) -> dict[str, Any]:
    """Parse `codex exec --json` JSONL output resiliently."""
    events: list[dict[str, Any]] = []
    thread_id: str | None = None
    agent_messages: list[str] = []
    warnings: list[str] = []
    top_errors: list[str] = []
    turn_failed_errors: list[str] = []
    usage: dict[str, int] = {}

    for raw_line in stdout.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            parsed = json.loads(line)
        except json.JSONDecodeError:
            warnings.append(f"Malformed JSONL output line: {line[:200]}")
            continue

        if not isinstance(parsed, dict):
            warnings.append(f"Unexpected non-object JSONL line: {line[:200]}")
            continue

        events.append(parsed)
        event_type = parsed.get("type")

        if event_type == "thread.started":
            tid = parsed.get("thread_id")
            if isinstance(tid, str) and tid:
                thread_id = tid
        elif event_type in {"item.started", "item.updated", "item.completed"}:
            item = parsed.get("item")
            if isinstance(item, dict):
                item_type = item.get("type")
                if item_type == "agent_message" and event_type == "item.completed":
                    text = item.get("text")
                    if isinstance(text, str):
                        agent_messages.append(text)
                elif item_type == "error":
                    msg = (
                        _extract_error_message(item.get("message"))
                        or _extract_error_message(item.get("text"))
                        or _extract_error_message(item.get("error"))
                    )
                    if msg:
                        warnings.append(msg)
        elif event_type == "turn.completed":
            raw_usage = parsed.get("usage")
            if isinstance(raw_usage, dict):
                for key, val in raw_usage.items():
                    if isinstance(val, int) and not isinstance(val, bool):
                        usage[key] = val
        elif event_type == "turn.failed":
            msg = _extract_error_message(parsed.get("error")) or _extract_error_message(
                parsed.get("message")
            )
            if msg:
                turn_failed_errors.append(msg)
        elif event_type == "error":
            msg = (
                _extract_error_message(parsed.get("message"))
                or _extract_error_message(parsed.get("error"))
                or _extract_error_message(parsed.get("text"))
            )
            if msg:
                top_errors.append(msg)

    return {
        "events": events,
        "thread_id": thread_id,
        "agent_messages": agent_messages,
        "warnings": _dedupe_preserve_order(warnings),
        "top_errors": _dedupe_preserve_order(top_errors),
        "turn_failed_errors": _dedupe_preserve_order(turn_failed_errors),
        "usage": usage,
    }


def _infer_effective_service_tier(
    speed_tier: str,
    warnings: list[str],
    *,
    dry_run: bool,
) -> str | None:
    if dry_run:
        return None
    for warning in warnings:
        lowered = warning.lower()
        if "service tier" in lowered and ("omitted" in lowered or "not advertised" in lowered):
            return "default"
    if speed_tier in {"fast", "priority"}:
        return "priority"
    return speed_tier


def _decode_stream(data: str | bytes | None) -> str:
    if data is None:
        return ""
    if isinstance(data, bytes):
        return data.decode("utf-8", errors="replace")
    return data


class CodexRunner:
    """Executes `codex exec` directly without shell interpolation."""

    def __init__(self, config: AstraConfig | None = None) -> None:
        self.config = config or AstraConfig()

    def build_command(
        self,
        *,
        cwd: str | Path | None = None,
        output_file: str | Path | None = None,
        output_schema_file: str | Path | None = None,
        sandbox: SandboxMode | None = None,
        codex_bin: str | None = None,
    ) -> list[str]:
        """Construct the exact argv list for `codex exec`."""
        if cwd is not None and not str(cwd).strip():
            raise ValueError("cwd must not be empty.")
        effective_sandbox = self.config.sandbox if sandbox is None else sandbox
        if effective_sandbox not in VALID_SANDBOXES:
            raise ValueError(
                f"Invalid sandbox {effective_sandbox!r}. "
                f"Must be one of: {', '.join(sorted(VALID_SANDBOXES))}."
            )
        binary = codex_bin if codex_bin is not None else resolve_codex_bin(self.config.codex_bin)
        resolved_cwd = str(cwd) if cwd is not None else os.getcwd()
        last_msg_path = str(output_file) if output_file is not None else "last_message.txt"

        cmd: list[str] = [binary, "exec"]
        if self.config.ephemeral:
            cmd.append("--ephemeral")
        if self.config.ignore_user_config:
            cmd.append("--ignore-user-config")
        if self.config.ignore_rules:
            cmd.append("--ignore-rules")
        if self.config.skip_git_repo_check:
            cmd.append("--skip-git-repo-check")

        cmd.extend(
            [
                "-s",
                effective_sandbox,
                "--color",
                "never",
                "--json",
                "-o",
                last_msg_path,
                "-C",
                resolved_cwd,
            ]
        )

        if output_schema_file is not None:
            cmd.extend(["--output-schema", str(output_schema_file)])

        cmd.extend(
            [
                "-m",
                self.config.model,
                "-c",
                f'model_reasoning_effort="{self.config.reasoning_effort}"',
                "-c",
                f'service_tier="{self.config.speed_tier}"',
                "-",
            ]
        )
        return cmd

    def check_health(self, timeout_s: float = 15.0) -> CodexHealth:
        """Check `codex` binary availability, `--version`, and `login status`."""
        if not math.isfinite(timeout_s) or timeout_s <= 0:
            raise ValueError("timeout_s must be finite and > 0.")
        try:
            codex_bin = resolve_codex_bin(self.config.codex_bin)
        except FileNotFoundError as exc:
            return CodexHealth(
                ok=False,
                codex_found=False,
                codex_bin=None,
                model=self.config.model,
                reasoning_effort=self.config.reasoning_effort,
                speed_tier=self.config.speed_tier,
                error=str(exc),
            )

        version_text: str | None = None
        try:
            ver_proc = subprocess.run(
                [codex_bin, "--version"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_s,
                check=False,
            )
            combined_ver = "\n".join(
                part for part in (ver_proc.stdout.strip(), ver_proc.stderr.strip()) if part
            )
            if ver_proc.returncode != 0:
                return CodexHealth(
                    ok=False,
                    codex_found=True,
                    codex_bin=codex_bin,
                    version=combined_ver or None,
                    model=self.config.model,
                    reasoning_effort=self.config.reasoning_effort,
                    speed_tier=self.config.speed_tier,
                    error=combined_ver or f"codex --version exited with {ver_proc.returncode}",
                )
            version_text = combined_ver or None
        except (subprocess.TimeoutExpired, OSError) as exc:
            return CodexHealth(
                ok=False,
                codex_found=True,
                codex_bin=codex_bin,
                model=self.config.model,
                reasoning_effort=self.config.reasoning_effort,
                speed_tier=self.config.speed_tier,
                error=f"Failed to run codex --version: {exc}",
            )

        try:
            login_proc = subprocess.run(
                [codex_bin, "login", "status"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_s,
                check=False,
            )
            # Real `codex login status` prints to stderr; inspect both streams.
            combined_login = "\n".join(
                part for part in (login_proc.stdout.strip(), login_proc.stderr.strip()) if part
            )
            lowered_login = combined_login.lower()
            logged_in = (
                login_proc.returncode == 0
                and "logged in" in lowered_login
                and "not logged in" not in lowered_login
            )
            err = (
                None
                if logged_in
                else (
                    combined_login
                    or f"codex login status exited with status {login_proc.returncode}"
                )
            )
            return CodexHealth(
                ok=logged_in,
                codex_found=True,
                codex_bin=codex_bin,
                version=version_text,
                logged_in=logged_in,
                login_status=combined_login,
                model=self.config.model,
                reasoning_effort=self.config.reasoning_effort,
                speed_tier=self.config.speed_tier,
                error=err,
            )
        except (subprocess.TimeoutExpired, OSError) as exc:
            return CodexHealth(
                ok=False,
                codex_found=True,
                codex_bin=codex_bin,
                version=version_text,
                logged_in=False,
                model=self.config.model,
                reasoning_effort=self.config.reasoning_effort,
                speed_tier=self.config.speed_tier,
                error=f"Failed to run codex login status: {exc}",
            )

    def check_flags(self, timeout_s: float = 15.0) -> dict[str, Any]:
        """Inspect `codex exec --help` to verify required flags exist without spending tokens."""
        if not math.isfinite(timeout_s) or timeout_s <= 0:
            raise ValueError("timeout_s must be finite and > 0.")
        try:
            codex_bin = resolve_codex_bin(self.config.codex_bin)
        except FileNotFoundError as exc:
            return {"ok": False, "error": str(exc), "missing_flags": list(REQUIRED_EXEC_FLAGS)}

        try:
            proc = subprocess.run(
                [codex_bin, "exec", "--help"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_s,
                check=False,
            )
        except (subprocess.TimeoutExpired, OSError) as exc:
            return {
                "ok": False,
                "error": f"Failed to run codex exec --help: {exc}",
                "missing_flags": list(REQUIRED_EXEC_FLAGS),
            }

        help_text = f"{proc.stdout}\n{proc.stderr}"
        if proc.returncode != 0:
            return {
                "ok": False,
                "error": help_text.strip() or f"codex exec --help exited with {proc.returncode}",
                "missing_flags": list(REQUIRED_EXEC_FLAGS),
            }
        missing = [flag for flag in REQUIRED_EXEC_FLAGS if flag not in help_text]
        return {
            "ok": not missing,
            "checked_flags": list(REQUIRED_EXEC_FLAGS),
            "missing_flags": missing,
        }

    def run(
        self,
        prompt: str,
        *,
        cwd: str | Path | None = None,
        timeout_s: float | None = _UNSET,
        sandbox: SandboxMode | None = None,
        output_schema: dict[str, Any] | None = None,
        dry_run: bool = False,
    ) -> CodexRunResult:
        """Execute `codex exec` (or return a zero-subprocess dry-run command trace)."""
        if not prompt or not prompt.strip():
            raise ValueError("Prompt must not be empty.")

        effective_timeout: float | None = (
            self.config.timeout_s if timeout_s is _UNSET else timeout_s
        )
        if effective_timeout is not None and (
            not math.isfinite(effective_timeout) or effective_timeout <= 0
        ):
            raise ValueError("timeout_s must be finite and > 0.")

        if cwd is not None and not str(cwd).strip():
            raise ValueError("cwd must not be empty.")

        resolved_cwd = (
            os.path.abspath(os.path.expanduser(str(cwd))) if cwd is not None else os.getcwd()
        )
        effective_sandbox = self.config.sandbox if sandbox is None else sandbox
        if effective_sandbox not in VALID_SANDBOXES:
            raise ValueError(
                f"Invalid sandbox {effective_sandbox!r}. "
                f"Must be one of: {', '.join(sorted(VALID_SANDBOXES))}."
            )

        if dry_run:
            warnings: list[str] = []
            try:
                codex_bin = resolve_codex_bin(self.config.codex_bin)
            except FileNotFoundError as exc:
                explicit_set = bool(
                    (self.config.codex_bin and self.config.codex_bin.strip())
                    or os.environ.get("ASTRA_CODEX_BIN", "").strip()
                )
                if explicit_set:
                    raise
                codex_bin = "codex"
                warnings.append(f"codex binary not resolved during dry_run: {exc}")

            schema_placeholder = "<output_schema.json>" if output_schema is not None else None
            cmd = self.build_command(
                cwd=resolved_cwd,
                output_file="<last_message.txt>",
                output_schema_file=schema_placeholder,
                sandbox=effective_sandbox,
                codex_bin=codex_bin,
            )
            return CodexRunResult(
                ok=True,
                exit_code=0,
                timed_out=False,
                answer="",
                model=self.config.model,
                reasoning_effort=self.config.reasoning_effort,
                speed_tier=self.config.speed_tier,
                effective_service_tier=None,
                warnings=warnings,
                command=cmd,
                duration_s=0.0,
                dry_run=True,
            )

        try:
            is_dir = Path(resolved_cwd).is_dir()
        except OSError as exc:
            return CodexRunResult(
                ok=False,
                exit_code=None,
                timed_out=False,
                answer="",
                model=self.config.model,
                reasoning_effort=self.config.reasoning_effort,
                speed_tier=self.config.speed_tier,
                effective_service_tier=None,
                error=f"Working directory is inaccessible ({exc}): {resolved_cwd}",
            )

        if not is_dir:
            return CodexRunResult(
                ok=False,
                exit_code=None,
                timed_out=False,
                answer="",
                model=self.config.model,
                reasoning_effort=self.config.reasoning_effort,
                speed_tier=self.config.speed_tier,
                effective_service_tier=None,
                error=f"Working directory does not exist or is not a directory: {resolved_cwd}",
            )

        codex_bin = resolve_codex_bin(self.config.codex_bin)
        started = time.monotonic()

        with tempfile.TemporaryDirectory(prefix="astra_subagent_") as tmp_dir:
            tmp_path = Path(tmp_dir)
            last_message_path = tmp_path / "last_message.txt"
            schema_path: Path | None = None
            if output_schema is not None:
                schema_path = tmp_path / "output_schema.json"
                schema_path.write_text(json.dumps(output_schema), encoding="utf-8")

            cmd = self.build_command(
                cwd=resolved_cwd,
                output_file=last_message_path,
                output_schema_file=schema_path,
                sandbox=effective_sandbox,
                codex_bin=codex_bin,
            )

            try:
                proc = subprocess.Popen(
                    cmd,
                    cwd=resolved_cwd,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    start_new_session=True,
                )
            except OSError as exc:
                return CodexRunResult(
                    ok=False,
                    exit_code=None,
                    timed_out=False,
                    answer="",
                    model=self.config.model,
                    reasoning_effort=self.config.reasoning_effort,
                    speed_tier=self.config.speed_tier,
                    effective_service_tier=None,
                    error=f"Failed to launch codex subprocess ({exc}): {resolved_cwd}",
                    command=cmd,
                    duration_s=round(time.monotonic() - started, 4),
                    dry_run=False,
                )

            timed_out = False
            exit_code: int | None = None
            try:
                stdout_text, stderr_text = proc.communicate(input=prompt, timeout=effective_timeout)
                exit_code = proc.returncode
            except subprocess.TimeoutExpired as exc:
                timed_out = True
                stdout_parts: list[str] = [_decode_stream(exc.stdout)]
                stderr_parts: list[str] = [_decode_stream(exc.stderr)]

                try:
                    os.killpg(proc.pid, signal.SIGTERM)
                except (ProcessLookupError, PermissionError):
                    pass

                try:
                    rem_out, rem_err = proc.communicate(timeout=2.0)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except (ProcessLookupError, PermissionError):
                        pass
                    rem_out, rem_err = proc.communicate()

                stdout_parts.append(_decode_stream(rem_out))
                stderr_parts.append(_decode_stream(rem_err))
                stdout_text = "".join(stdout_parts)
                stderr_text = "".join(stderr_parts)
                exit_code = None

            duration_s = round(time.monotonic() - started, 4)
            parsed = parse_jsonl_events(stdout_text)

            file_answer = ""
            if last_message_path.is_file():
                file_answer = last_message_path.read_text(
                    encoding="utf-8", errors="replace"
                ).strip()

            agent_messages: list[str] = parsed["agent_messages"]
            fallback_answer = agent_messages[-1].strip() if agent_messages else ""
            answer = file_answer if file_answer else fallback_answer

            warnings: list[str] = parsed["warnings"]
            effective_tier = _infer_effective_service_tier(
                self.config.speed_tier,
                warnings,
                dry_run=False,
            )

            error_msg: str | None = None
            if timed_out:
                to_label = f"{effective_timeout:g}s" if effective_timeout is not None else "limit"
                error_msg = f"codex exec timed out after {to_label}"
            elif exit_code != 0:
                if parsed["turn_failed_errors"]:
                    error_msg = "; ".join(parsed["turn_failed_errors"])
                elif parsed["top_errors"]:
                    error_msg = "; ".join(parsed["top_errors"])
                elif stderr_text.strip():
                    error_msg = stderr_text.strip()
                else:
                    error_msg = f"codex exec exited with status {exit_code}"

            ok = (not timed_out) and (exit_code == 0)

            return CodexRunResult(
                ok=ok,
                exit_code=exit_code,
                timed_out=timed_out,
                answer=answer,
                thread_id=parsed["thread_id"],
                model=self.config.model,
                reasoning_effort=self.config.reasoning_effort,
                speed_tier=self.config.speed_tier,
                effective_service_tier=effective_tier,
                usage=parsed["usage"],
                warnings=warnings,
                error=error_msg,
                stderr=stderr_text.strip(),
                events=parsed["events"],
                command=cmd,
                duration_s=duration_s,
                dry_run=False,
            )
