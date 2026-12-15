# astra-subagent

[English](README.md) | [中文](README_zh.md)

A standalone, project-agnostic Python package, CLI (`astra-subagent`), stdio **MCP server** (`astra-subagent-mcp`), and **Antigravity plugin** for delegating design, exploratory reasoning, mathematical derivations, and critical technical reviews to **`gpt-6.3-astra`** (`reasoning_effort="max"`, `service_tier="default"`) — or any Codex model you configure — via the local `codex` CLI without manual copy-paste relay.

## Features

- **Verified `codex exec` invocation**:
  - Default model: `-m gpt-6.3-astra` (customizable to any Codex model)
  - Default reasoning effort: `-c model_reasoning_effort="max"`
  - Default speed tier: `-c service_tier="default"` (fast mode disabled by default; optional `"fast"` / `"priority"` override supported)
  - Clean isolation defaults: `--ephemeral`, `--ignore-user-config`, `--ignore-rules`, `--skip-git-repo-check`, `-s read-only`, `--color never`
  - Safe prompt delivery via `stdin` (`-`) so prompts with leading dashes, quotes, or multi-line math/code are never misinterpreted as CLI flags
  - Dual output capture (`--json` JSONL event stream + `-o <last_message_file>`) with resilient parsing of token usage (`reasoning_output_tokens`), exit-`0` warnings (`effective_service_tier` fallback detection), `turn.failed` errors, and process-group timeouts (`SIGTERM` -> `SIGKILL` + partial output recovery)
- **Structured Delegation Engine**: Task modes (`design`, `explore`, `math_derivation`, `review`, `general`), `context_files` loading with truncation & graceful missing/binary warnings, optional `--output-schema`, zero-subprocess `dry_run` command trace, and JSON/Markdown rendering.
- **Persistent JSON Config + Env + CLI Overrides**: Customize defaults cleanly via `~/.config/astra-subagent/config.json`, `ASTRA_*` env vars, or CLI flags.
- **Stdio MCP Server (`astra-subagent-mcp`)**: Exposes `delegate_to_astra` and `astra_health` over stdio MCP (`mcp>=2.0` `MCPServer` with `FastMCP` fallback).
- **Bundled Antigravity Plugin**: Ready-to-install plugin under [`plugin/`](plugin/) with subagent descriptor, skill, CLI fallback script, and `plugin/install.sh`.

## Setup

Requires Python `>=3.11` (recommended `3.12`) and the local `codex` CLI.

```bash
uv sync --python 3.12
# Or install globally:
uv tool install .
```

Verify installation and `codex` authentication:

```bash
.venv/bin/astra-subagent doctor --json
```

### Optional: Install the Antigravity Plugin

```bash
./plugin/install.sh
```

## Configuration

Precedence (highest to lowest): **CLI flags / explicit overrides > `ASTRA_*` environment variables > `~/.config/astra-subagent/config.json` > Built-in defaults**.

Manage settings interactively via CLI:

```bash
# Create starter ~/.config/astra-subagent/config.json
astra-subagent config init

# Inspect active merged configuration
astra-subagent config show

# Customize model, reasoning effort, timeout, sandbox, or codex_bin
astra-subagent config set model gpt-6.3-astra
astra-subagent config set reasoning_effort max
astra-subagent config set timeout_s 450
astra-subagent config set sandbox read-only

# Remove an override
astra-subagent config unset timeout_s

# List all supported keys and env vars
astra-subagent config keys
```

### Configuration Keys & Environment Variables

| Config Key | Environment Variable | Default | Description |
| :--- | :--- | :--- | :--- |
| `codex_bin` | `ASTRA_CODEX_BIN` | auto-discovered | Explicit path to `codex` binary (invalid path raises `FileNotFoundError`) |
| `model` | `ASTRA_MODEL` | `gpt-6.3-astra` | Codex model identifier |
| `reasoning_effort` | `ASTRA_REASONING_EFFORT` | `max` | `low`, `medium`, `high`, `xhigh`, `max`, `ultra`, `persistent` |
| `speed_tier` | `ASTRA_SPEED_TIER` | `default` | `default`, `fast`, `priority` |
| `sandbox` | `ASTRA_SANDBOX` | `read-only` | `read-only`, `workspace-write`, `danger-full-access` |
| `timeout_s` | `ASTRA_TIMEOUT_S` | `300.0` | Finite execution timeout in seconds (`> 0`) |
| `ephemeral` | `ASTRA_EPHEMERAL` | `true` | Pass `--ephemeral` to `codex exec` |
| `ignore_user_config` | `ASTRA_IGNORE_USER_CONFIG` | `true` | Pass `--ignore-user-config` (avoids `config.toml` conflicts while keeping `$CODEX_HOME/auth.json`) |
| `ignore_rules` | `ASTRA_IGNORE_RULES` | `true` | Pass `--ignore-rules` |
| `skip_git_repo_check` | `ASTRA_SKIP_GIT_REPO_CHECK` | `true` | Pass `--skip-git-repo-check` |

Point to a custom config file via `ASTRA_CONFIG_FILE=/path/to/config.json`.

Binary discovery order: explicit `--codex-bin` -> `ASTRA_CODEX_BIN` -> config file `codex_bin` -> `PATH` (`codex`) -> `/opt/homebrew/bin/codex`, `/usr/local/bin/codex`, `/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex`.

## MCP Server (`astra-subagent-mcp`)

Print ready-to-paste config snippets for your MCP client:

```bash
astra-subagent mcp-config --client antigravity
astra-subagent mcp-config --client codex
astra-subagent mcp-config --client opencode
astra-subagent mcp-config --client claude
```

Exposed MCP tools:
- `astra_health() -> dict[str, Any]`
- `delegate_to_astra(prompt, mode="general", cwd=None, context_files=None, timeout_s=None, sandbox=None, dry_run=False, output_schema=None) -> dict[str, Any]`

## CLI Usage

```bash
# 1. Health check
astra-subagent doctor --json

# 2. Dry-run command trace (zero subprocesses, zero tokens)
astra-subagent dry-run --mode math_derivation --json "Derive Euler-Lagrange equation"

# 3. Run delegated reasoning task
astra-subagent run --mode design --cwd /path/to/repo --context-file README.md "Design a lock-free ring buffer"

# 4. Pipe prompt from stdin or enforce JSON Schema output
printf "Check invariants in this module" | astra-subagent run --mode review --json
astra-subagent run --mode explore --prompt-file prompt.txt --output-schema schema.json --json
```

**Exit codes**: `0` (success / dry-run), `1` (runtime failure / unhealthy doctor), `2` (usage/validation error), `124` (timeout).

## Python API

```python
from astra_subagent import DelegationRequest, delegate_task

result = delegate_task(
    DelegationRequest(
        mode="math_derivation",
        prompt="Derive the Euler-Lagrange equation from Hamilton's principle.",
        cwd=".",
        timeout_s=180.0,
    )
)
if result.ok:
    print(result.answer)
```

## Testing

```bash
.venv/bin/pytest -v
```

## License

[MIT](LICENSE)
