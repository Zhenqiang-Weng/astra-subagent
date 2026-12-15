"""Stdio MCP server (`astra-subagent-mcp`) for delegating tasks to astra 6.3 max."""

from __future__ import annotations

import logging
import math
import sys
from typing import Any, get_args

from pydantic import ValidationError

from astra_subagent.codex_runner import CodexRunner
from astra_subagent.config import AstraConfig, SandboxMode, config_from_env
from astra_subagent.delegator import DelegationRequest, TaskMode, delegate_task

try:
    from mcp.server.mcpserver import MCPServer
    from mcp.server.mcpserver.exceptions import ToolError
except ImportError:  # pragma: no cover - fallback for mcp < 2.0
    from mcp.server.fastmcp import FastMCP as MCPServer  # type: ignore[no-redef]

    try:
        from mcp.server.fastmcp.exceptions import ToolError  # type: ignore[no-redef]
    except ImportError:
        ToolError = ValueError  # type: ignore[misc,assignment]

VALID_MODES = set(get_args(TaskMode))
VALID_SANDBOXES = set(get_args(SandboxMode))

SERVER_INSTRUCTIONS = """\
Reusable subagent MCP server connecting calling agents to astra 6.3 max
via the local codex CLI.

Use `astra_health` to verify local `codex` installation and authentication.
Use `delegate_to_astra` for design, exploratory reasoning, mathematical derivations,
code/architecture reviews, or general deep-reasoning tasks.
"""


def _configure_logging() -> None:
    """Route all logging strictly to stderr so stdout remains pure JSON-RPC."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        stream=sys.stderr,
        force=True,
    )


def create_server(
    config: AstraConfig | None = None,
    runner: CodexRunner | None = None,
) -> MCPServer:
    """Create and configure the `astra-subagent` MCP server."""
    server = MCPServer(
        name="astra-subagent",
        instructions=SERVER_INSTRUCTIONS,
    )

    @server.tool()
    def delegate_to_astra(
        prompt: str,
        mode: str = "general",
        cwd: str | None = None,
        context_files: list[str] | None = None,
        timeout_s: float | None = None,
        sandbox: str | None = None,
        dry_run: bool = False,
        output_schema: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Delegate a design, exploration, math derivation, review, or general task
        to `astra 6.3 max` via the local `codex` CLI.
        """
        if not prompt or not prompt.strip():
            raise ToolError("prompt must not be empty.")
        if cwd is not None and not cwd.strip():
            raise ToolError("cwd must not be empty.")
        if mode not in VALID_MODES:
            raise ToolError(
                f"Invalid mode {mode!r}. Must be one of: {', '.join(sorted(VALID_MODES))}."
            )
        if sandbox is not None and sandbox not in VALID_SANDBOXES:
            raise ToolError(
                f"Invalid sandbox {sandbox!r}. "
                f"Must be one of: {', '.join(sorted(VALID_SANDBOXES))}."
            )
        if timeout_s is not None and (not math.isfinite(timeout_s) or timeout_s <= 0):
            raise ToolError("timeout_s must be finite and > 0.")

        try:
            active_config = config or (runner.config if runner is not None else config_from_env())
            effective_timeout = active_config.timeout_s if timeout_s is None else timeout_s
            effective_sandbox = active_config.sandbox if sandbox is None else sandbox
            request = DelegationRequest(
                mode=mode,  # type: ignore[arg-type]
                prompt=prompt,
                context_files=list(context_files or []),
                cwd=cwd,
                timeout_s=effective_timeout,
                sandbox=effective_sandbox,  # type: ignore[arg-type]
                output_schema=output_schema,
                dry_run=dry_run,
            )
            result = delegate_task(request, config=active_config, runner=runner)
        except (ValidationError, ValueError, OSError) as exc:
            raise ToolError(str(exc)) from exc
        return result.model_dump(mode="json")

    @server.tool()
    def astra_health() -> dict[str, Any]:
        """Check local `codex` CLI binary resolution, version, and authentication status."""
        try:
            active_config = config or (runner.config if runner is not None else config_from_env())
            active_runner = runner or CodexRunner(active_config)
            health = active_runner.check_health()
        except (ValidationError, ValueError, OSError) as exc:
            raise ToolError(str(exc)) from exc
        return health.model_dump(mode="json")

    return server


def main() -> None:
    """Stdio MCP entrypoint for `astra-subagent-mcp`."""
    _configure_logging()
    if sys.stdin.isatty():
        sys.stderr.write(
            "astra-subagent-mcp: waiting for MCP JSON-RPC requests on stdio.\n"
            "Tip: Run `astra-subagent doctor` to verify codex, "
            "`astra-subagent plugin install` for Antigravity, or `astra-subagent --help`.\n"
        )
        sys.stderr.flush()
    create_server().run(transport="stdio")


if __name__ == "__main__":
    main()
