"""Command-line interface (`astra-subagent`) for delegating tasks to astra 6.3 max."""

from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any, NoReturn

from pydantic import ValidationError

from astra_subagent.codex_runner import CodexHealth, CodexRunner
from astra_subagent.config import (
    CONFIG_SCHEMA,
    config_from_env,
    init_config,
    resolve_config_path,
    set_config_value,
    unset_config_value,
)
from astra_subagent.delegator import DelegationRequest, DelegationResult, delegate_task

VALID_MODES = ("design", "explore", "math_derivation", "review", "general")
VALID_EFFORTS = ("low", "medium", "high", "xhigh", "max", "ultra", "persistent")
VALID_TIERS = ("default", "fast", "priority")
VALID_SANDBOXES = ("read-only", "workspace-write", "danger-full-access")


class _AstraArgumentParser(argparse.ArgumentParser):
    """ArgumentParser that emits valid JSON on stdout when --json is present."""

    def __init__(self, *args: Any, json_requested: bool = False, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._json_requested = json_requested

    def error(self, message: str) -> NoReturn:
        if self._json_requested:
            print(json.dumps({"ok": False, "error": message}, indent=2))
            self.exit(2, f"{self.prog}: error: {message}\n")
        super().error(message)


def _add_execution_flags(parser: argparse.ArgumentParser, *, is_dry_run_alias: bool) -> None:
    parser.add_argument(
        "--mode",
        choices=VALID_MODES,
        default="general",
        help="Delegation task mode.",
    )
    parser.add_argument(
        "--cwd",
        default=None,
        help="Working directory passed to codex -C (defaults to current working directory).",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=None,
        help="Timeout in seconds (must be > 0).",
    )
    parser.add_argument(
        "--sandbox",
        choices=VALID_SANDBOXES,
        default=None,
        help="Codex sandbox mode (default: read-only).",
    )
    parser.add_argument(
        "--context-file",
        action="append",
        dest="context_files",
        default=[],
        help="Context file path to include (repeatable).",
    )
    parser.add_argument(
        "--output-schema",
        default=None,
        help="Path to a JSON Schema file for structured output.",
    )
    parser.add_argument(
        "--prompt-file",
        default=None,
        help="Read prompt text from a file.",
    )
    if not is_dry_run_alias:
        parser.add_argument(
            "--dry-run",
            action="store_true",
            default=False,
            help="Render prompt and command trace without invoking codex.",
        )
    else:
        parser.add_argument(
            "--dry-run",
            action="store_true",
            default=True,
            help="Render prompt and command trace without invoking codex.",
        )
    parser.add_argument(
        "--json",
        action="store_true",
        default=False,
        help="Emit machine-readable JSON output.",
    )
    parser.add_argument(
        "--codex-bin",
        default=None,
        help="Explicit path to codex executable.",
    )
    parser.add_argument(
        "--model",
        default=None,
        help="Override model name (default: gpt-6.3-astra).",
    )
    parser.add_argument(
        "--reasoning-effort",
        choices=VALID_EFFORTS,
        default=None,
        help="Override model_reasoning_effort (default: max).",
    )
    parser.add_argument(
        "--speed-tier",
        choices=VALID_TIERS,
        default=None,
        help="Override service_tier (default: default).",
    )
    parser.add_argument(
        "--no-ignore-user-config",
        action="store_true",
        default=False,
        help="Do not pass --ignore-user-config to codex exec.",
    )
    parser.add_argument(
        "prompt",
        nargs="*",
        help="Task prompt text (or pass --prompt-file or pipe stdin).",
    )


def _build_parser(json_requested: bool) -> argparse.ArgumentParser:
    parser = _AstraArgumentParser(
        prog="astra-subagent",
        description="Reusable subagent CLI for astra 6.3 max via local codex CLI.",
        json_requested=json_requested,
    )
    subparsers = parser.add_subparsers(dest="subcommand", required=True)

    run_parser = subparsers.add_parser(
        "run",
        help="Run a delegation task via codex exec.",
        json_requested=json_requested,
    )
    _add_execution_flags(run_parser, is_dry_run_alias=False)

    dry_run_parser = subparsers.add_parser(
        "dry-run",
        help="Alias for `run --dry-run`.",
        json_requested=json_requested,
    )
    _add_execution_flags(dry_run_parser, is_dry_run_alias=True)

    doctor_parser = subparsers.add_parser(
        "doctor",
        help="Check codex binary availability, version, and login status.",
        json_requested=json_requested,
    )
    doctor_parser.add_argument(
        "--json",
        action="store_true",
        default=False,
        help="Emit machine-readable JSON diagnostics.",
    )
    doctor_parser.add_argument(
        "--codex-bin",
        default=None,
        help="Explicit path to codex executable.",
    )
    doctor_parser.add_argument(
        "--model",
        default=None,
        help="Model name to report in diagnostics.",
    )
    doctor_parser.add_argument(
        "--reasoning-effort",
        choices=VALID_EFFORTS,
        default=None,
        help="Reasoning effort to report in diagnostics.",
    )
    doctor_parser.add_argument(
        "--speed-tier",
        choices=VALID_TIERS,
        default=None,
        help="Speed tier to report in diagnostics.",
    )

    config_parser = subparsers.add_parser(
        "config",
        help="View or edit astra-subagent JSON configuration.",
        json_requested=json_requested,
    )
    config_parser.add_argument("--config", default=None, help="Override config.json path.")
    config_sub = config_parser.add_subparsers(dest="config_cmd", required=True)
    config_sub.add_parser(
        "show", help="Show active merged configuration.", json_requested=json_requested
    )
    config_sub.add_parser(
        "path", help="Print active config.json path.", json_requested=json_requested
    )
    config_sub.add_parser(
        "keys",
        help="List supported configuration keys and env vars.",
        json_requested=json_requested,
    )
    c_init = config_sub.add_parser(
        "init", help="Create starter config.json.", json_requested=json_requested
    )
    c_init.add_argument("--force", action="store_true", help="Overwrite existing config.json.")
    c_set = config_sub.add_parser(
        "set", help="Set a configuration value.", json_requested=json_requested
    )
    c_set.add_argument("key")
    c_set.add_argument("value")
    c_unset = config_sub.add_parser(
        "unset", help="Remove a configuration key override.", json_requested=json_requested
    )
    c_unset.add_argument("key")

    mcp_cfg_parser = subparsers.add_parser(
        "mcp-config",
        help="Print ready-to-paste MCP client configuration snippet.",
        json_requested=json_requested,
    )
    mcp_cfg_parser.add_argument(
        "--client",
        choices=("antigravity", "codex", "opencode", "claude", "cursor"),
        default="antigravity",
    )
    mcp_cfg_parser.add_argument("--command", default=None, help="Explicit astra-subagent-mcp path.")
    return parser


def _emit_usage_error(message: str, *, as_json: bool) -> int:
    if as_json:
        print(json.dumps({"ok": False, "error": message}, indent=2))
    print(f"error: {message}", file=sys.stderr)
    return 2


def _read_stdin_utf8() -> str:
    try:
        raw_stream = getattr(sys.stdin, "buffer", None)
        if raw_stream is not None:
            return raw_stream.read().decode("utf-8")
        return sys.stdin.read()
    except UnicodeDecodeError as exc:
        raise ValueError(f"Failed to decode stdin as UTF-8: {exc}") from exc


def _resolve_prompt(args: argparse.Namespace) -> str:
    has_positional = bool(args.prompt)
    has_file = args.prompt_file is not None

    if has_positional and has_file:
        raise ValueError("Provide either a positional prompt or --prompt-file, not both.")

    if has_file:
        prompt_path = Path(args.prompt_file).expanduser()
        try:
            if not prompt_path.is_file():
                raise ValueError(
                    f"--prompt-file does not exist or is not a file: {args.prompt_file}"
                )
            prompt = prompt_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise ValueError(f"Failed to read --prompt-file {args.prompt_file}: {exc}") from exc
    elif has_positional:
        if args.prompt == ["-"]:
            if sys.stdin.isatty():
                raise ValueError("Stdin prompt '-' requested, but stdin is a TTY.")
            prompt = _read_stdin_utf8()
        else:
            prompt = " ".join(args.prompt)
    elif not sys.stdin.isatty():
        prompt = _read_stdin_utf8()
    else:
        raise ValueError("No prompt provided. Pass a prompt argument, --prompt-file, or stdin.")

    if not prompt.strip():
        raise ValueError("Prompt must not be empty.")
    return prompt


def _load_output_schema(path_str: str | None) -> dict[str, Any] | None:
    if path_str is None:
        return None
    schema_path = Path(path_str).expanduser()
    try:
        if not schema_path.is_file():
            raise ValueError(f"--output-schema file does not exist or is not a file: {path_str}")
        raw = schema_path.read_text(encoding="utf-8")
        parsed = json.loads(raw)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"Invalid --output-schema JSON file {path_str}: {exc}") from exc
    if not isinstance(parsed, dict):
        raise ValueError(f"--output-schema must contain a JSON object: {path_str}")
    return parsed


def _format_health_text(health: CodexHealth) -> str:
    status = "OK" if health.ok else "UNHEALTHY"
    lines = [
        f"Astra Subagent Doctor ({status})",
        f"- Codex found: {health.codex_found}",
        f"- Codex binary: {health.codex_bin or 'not found'}",
        f"- Version: {health.version or 'unknown'}",
        f"- Logged in: {health.logged_in}",
        f"- Login status: {health.login_status or 'unknown'}",
        f"- Target model: {health.model} "
        f"(reasoning={health.reasoning_effort}, speed={health.speed_tier})",
    ]
    if health.error:
        lines.append(f"- Error: {health.error}")
    return "\n".join(lines)


def _handle_doctor(args: argparse.Namespace) -> int:
    try:
        config = config_from_env(
            codex_bin=args.codex_bin,
            model=args.model,
            reasoning_effort=args.reasoning_effort,
            speed_tier=args.speed_tier,
        )
    except (ValidationError, ValueError) as exc:
        return _emit_usage_error(str(exc), as_json=args.json)

    health = CodexRunner(config).check_health()
    if args.json:
        print(health.model_dump_json(indent=2))
    else:
        print(_format_health_text(health))
    return 0 if health.ok else 1


def _handle_run(args: argparse.Namespace) -> int:
    if args.timeout is not None and (not math.isfinite(args.timeout) or args.timeout <= 0):
        return _emit_usage_error("--timeout must be finite and > 0.", as_json=args.json)

    try:
        prompt = _resolve_prompt(args)
        output_schema = _load_output_schema(args.output_schema)
        config = config_from_env(
            codex_bin=args.codex_bin,
            model=args.model,
            reasoning_effort=args.reasoning_effort,
            speed_tier=args.speed_tier,
            sandbox=args.sandbox,
            timeout_s=args.timeout,
            ignore_user_config=False if args.no_ignore_user_config else None,
        )
        request = DelegationRequest(
            mode=args.mode,
            prompt=prompt,
            context_files=args.context_files,
            cwd=os.getcwd() if args.cwd is None else args.cwd,
            timeout_s=config.timeout_s,
            sandbox=config.sandbox,
            output_schema=output_schema,
            dry_run=(args.subcommand == "dry-run" or args.dry_run),
        )
    except (ValidationError, ValueError, OSError) as exc:
        return _emit_usage_error(str(exc), as_json=args.json)

    try:
        result = delegate_task(request, config=config)
    except OSError as exc:
        result = DelegationResult(
            ok=False,
            mode=request.mode,
            answer="",
            model=config.model,
            reasoning_effort=config.reasoning_effort,
            speed_tier=config.speed_tier,
            effective_service_tier=None,
            cwd=request.cwd or "",
            error=str(exc),
            dry_run=request.dry_run,
        )

    if args.json:
        print(result.model_dump_json(indent=2))
    else:
        print(result.to_markdown())
        if not result.ok and result.error:
            print(f"error: {result.error}", file=sys.stderr)

    if result.ok:
        return 0
    if result.timed_out:
        return 124
    return 1


def _resolve_mcp_command() -> str:
    found = shutil.which("astra-subagent-mcp")
    if found:
        return found
    candidate = Path(sys.executable).resolve().parent / "astra-subagent-mcp"
    if candidate.is_file():
        return str(candidate)
    return "astra-subagent-mcp"


def _render_mcp_snippet(client: str, command: str) -> str:
    if client == "codex":
        return f'[mcp_servers.astra-subagent]\ncommand = "{command}"\nargs = []\n'
    if client == "opencode":
        return json.dumps(
            {"mcp": {"servers": {"astra-subagent": {"type": "local", "command": [command]}}}},
            indent=2,
        )
    return json.dumps(
        {"mcpServers": {"astra-subagent": {"command": command, "args": []}}},
        indent=2,
    )


def _handle_config(args: argparse.Namespace) -> int:
    try:
        if args.config_cmd == "path":
            print(str(resolve_config_path(args.config)))
            return 0
        if args.config_cmd == "keys":
            print(json.dumps(CONFIG_SCHEMA, indent=2, ensure_ascii=False))
            return 0
        if args.config_cmd == "show":
            cfg_path = resolve_config_path(args.config)
            cfg = config_from_env(config_path=args.config)
            payload = cfg.model_dump(mode="json")
            payload["config_file"] = str(cfg_path)
            payload["config_file_exists"] = cfg_path.is_file()
            print(json.dumps(payload, indent=2, ensure_ascii=False))
            return 0
        if args.config_cmd == "init":
            path = init_config(args.config, force=args.force)
            print(json.dumps({"ok": True, "config_file": str(path)}, indent=2))
            return 0
        if args.config_cmd == "set":
            path, val = set_config_value(args.key, args.value, args.config)
            print(
                json.dumps(
                    {"ok": True, "config_file": str(path), "key": args.key, "value": val},
                    indent=2,
                    ensure_ascii=False,
                )
            )
            return 0
        if args.config_cmd == "unset":
            path = unset_config_value(args.key, args.config)
            print(json.dumps({"ok": True, "config_file": str(path), "unset": args.key}, indent=2))
            return 0
    except (ValidationError, ValueError, OSError) as exc:
        return _emit_usage_error(str(exc), as_json=True)
    return 2


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint for `astra-subagent`."""
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    json_requested = "--json" in raw_argv
    parser = _build_parser(json_requested=json_requested)
    args = parser.parse_args(raw_argv)

    if args.subcommand == "doctor":
        return _handle_doctor(args)
    if args.subcommand in {"run", "dry-run"}:
        return _handle_run(args)
    if args.subcommand == "config":
        return _handle_config(args)
    if args.subcommand == "mcp-config":
        cmd = args.command or _resolve_mcp_command()
        print(_render_mcp_snippet(args.client, cmd))
        return 0
    return _emit_usage_error(f"Unknown subcommand: {args.subcommand}", as_json=json_requested)
