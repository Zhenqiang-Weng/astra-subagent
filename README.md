<!-- mcp-name: io.github.Zhenqiang-Weng/astra-subagent -->

# astra-subagent

[English](README.md) | [中文](README_zh.md)

[![CI](https://github.com/Zhenqiang-Weng/astra-subagent/actions/workflows/ci.yml/badge.svg)](https://github.com/Zhenqiang-Weng/astra-subagent/actions/workflows/ci.yml) [![astra-subagent MCP server](https://glama.ai/mcp/servers/Zhenqiang-Weng/astra-subagent/badges/score.svg)](https://glama.ai/mcp/servers/Zhenqiang-Weng/astra-subagent)

[![Indexed on TensorBlock MCP Index](https://mcp-index.tensorblock.co/v1/servers/github-zhenqiang-weng-astra-subagent-a317969b/badge.svg)](https://www.tensorblock.co/mcp/servers/github-zhenqiang-weng-astra-subagent-a317969b)

![astra-subagent](docs/social-preview.png)

**Delegate deep reasoning, architecture design, mathematical derivations, and critical code reviews to `gpt-6.3-astra` (`reasoning_effort="max"`, `service_tier="default"`) — or any Codex model — straight from your AI coding agent via CLI, stdio MCP, or a one-command Antigravity plugin.**

Zero manual copy-paste relay, zero project hardcoding, and unlimited default task duration (with optional per-call deadlines). Works with **Antigravity**, **Codex CLI**, **Claude Code**, **Cursor**, and **OpenCode**.

## 60-Second Quick Start

Requires **Python `>= 3.11`** (macOS or Linux) and a logged-in local `codex` CLI (`codex login`).

### 1. Install

```bash
uv tool install git+https://github.com/Zhenqiang-Weng/astra-subagent.git
```

### 2. Verify `codex` & Required Flags (Zero Tokens)

```bash
astra-subagent doctor --check-flags
astra-subagent dry-run --mode math_derivation "Derive the Euler-Lagrange equation"
```

### 3. Connect to Your Agent

- **Antigravity (recommended — installs subagent + skill + MCP together):**

  ```bash
  astra-subagent plugin install
  astra-subagent plugin status
  ```

  *(Do **not** also run `install-mcp --client antigravity` when using the plugin, to avoid duplicate MCP tools; `plugin install` automatically warns if a duplicate exists.)*

- **Other MCP Clients (Codex CLI, Claude Code, Cursor, OpenCode):**

  ```bash
  astra-subagent install-mcp --client codex     # ~/.codex/config.toml (sets tool_timeout_sec = 3600)
  astra-subagent install-mcp --client claude    # ~/.claude.json
  astra-subagent install-mcp --client cursor    # ~/.cursor/mcp.json
  astra-subagent install-mcp --client opencode  # ~/.config/opencode/opencode.json
  ```

  Add `--dry-run` to preview changes first, or use `astra-subagent mcp-config --client <client>` to print a snippet manually. Remove cleanly via `astra-subagent uninstall-mcp --client <client>` or `astra-subagent plugin uninstall`.

### 4. Ask Your Agent

> *"Delegate an architecture and failure-mode review of `src/core.py` to `astra 6.3 max` using `mode='review'`."*

## Key Features

- **Verified `codex exec` Invocation**:
  - Default model: `-m gpt-6.3-astra` (customizable to any Codex model)
  - Default reasoning effort: `-c model_reasoning_effort="max"`
  - Default speed tier: `-c service_tier="default"` (optional `"fast"` / `"priority"` override)
  - Clean isolation defaults: `--ephemeral`, `--ignore-user-config`, `--ignore-rules`, `--skip-git-repo-check`, `-s read-only`, `--color never`
  - Safe prompt delivery via `stdin` (`-`) so prompts with leading dashes, quotes, or multi-line math/code are never misparsed as CLI flags
  - Dual output capture (`--json` JSONL event stream + `-o <last_message_file>`) with resilient parsing of `reasoning_output_tokens`, exit-`0` warnings (`effective_service_tier` fallback detection), `turn.failed` errors, and process-group timeout cleanup (`SIGTERM` -> `SIGKILL` + partial output recovery)
- **No Artificial Timeout Cap by Default**:
  - `timeout_s` defaults to `null` (unlimited) so deep multi-minute reasoning never aborts prematurely. Pass `--timeout <seconds>` / `timeout_s` only when a deadline is desired, or `--no-timeout` to override an env/config cap.
- **Wheel-Bundled Antigravity Plugin**:
  - Ships inside the Python wheel (`astra-subagent plugin install|status|uninstall`) with fixed `inheritMcp: true` subagent frontmatter (no invalid static MCP tool IDs) and pinned binary resolution for GUI environments.
- **Structured Delegation Engine**:
  - 5 task modes (`design`, `explore`, `math_derivation`, `review`, `general`), `context_files` loading with truncation & binary/missing warnings, `--output-schema` JSON Schema enforcement, zero-subprocess `dry_run`, and JSON/Markdown output.
- **Stdio MCP Server (`astra-subagent serve` / `astra-subagent-mcp`)**:
  - Exposes `astra_health` and `delegate_to_astra` over stdio MCP (`mcp` 2.x `MCPServer` with 1.x `FastMCP` fallback).

## CLI & MCP Reference

### Exposed MCP Tools

- `astra_health() -> dict[str, Any]` — Check `codex` binary resolution, version, and authentication status.
- `delegate_to_astra(prompt, mode="general", cwd=None, context_files=None, timeout_s=None, sandbox=None, dry_run=False, output_schema=None) -> dict[str, Any]` — Run a structured reasoning delegation task.

### Common CLI Commands

```bash
astra-subagent --version
astra-subagent doctor [--check-flags] [--json]
astra-subagent dry-run --mode math_derivation --json "Derive Euler-Lagrange equation"
astra-subagent run --mode design --cwd /path/to/repo --context-file README.md "Design a lock-free ring buffer"
astra-subagent run --no-timeout --mode review --prompt-file prompt.txt --output-schema schema.json --json
astra-subagent serve                                  # Run stdio MCP server (same as astra-subagent-mcp)
astra-subagent plugin install | status | uninstall    # Manage bundled Antigravity plugin
astra-subagent install-mcp --client <client> [--dry-run] [--replace]
astra-subagent uninstall-mcp --client <client> [--dry-run]
astra-subagent mcp-config --client <client>
astra-subagent config init | show | path | keys | set <key> <value> | unset <key>
```

**Exit codes**: `0` (success / dry-run), `1` (runtime failure / unhealthy doctor), `2` (usage/validation error), `124` (timeout).

## Configuration

Precedence (highest to lowest): **CLI flags / explicit overrides > `ASTRA_*` environment variables > `~/.config/astra-subagent/config.json` > Built-in defaults**.

| Config Key | Environment Variable | Default | Description |
| :--- | :--- | :--- | :--- |
| `codex_bin` | `ASTRA_CODEX_BIN` | auto-discovered | Explicit path to `codex` binary (invalid path raises `FileNotFoundError`) |
| `model` | `ASTRA_MODEL` | `gpt-6.3-astra` | Codex model identifier |
| `reasoning_effort` | `ASTRA_REASONING_EFFORT` | `max` | `low`, `medium`, `high`, `xhigh`, `max`, `ultra`, `persistent` |
| `speed_tier` | `ASTRA_SPEED_TIER` | `default` | `default`, `fast`, `priority` |
| `sandbox` | `ASTRA_SANDBOX` | `read-only` | `read-only`, `workspace-write`, `danger-full-access` |
| `timeout_s` | `ASTRA_TIMEOUT_S` | `null` | Optional timeout in seconds (`null` / `unlimited` = no timeout cap) |
| `ephemeral` | `ASTRA_EPHEMERAL` | `true` | Pass `--ephemeral` to `codex exec` |
| `ignore_user_config` | `ASTRA_IGNORE_USER_CONFIG` | `true` | Pass `--ignore-user-config` (avoids `config.toml` conflicts while keeping auth) |
| `ignore_rules` | `ASTRA_IGNORE_RULES` | `true` | Pass `--ignore-rules` |
| `skip_git_repo_check` | `ASTRA_SKIP_GIT_REPO_CHECK` | `true` | Pass `--skip-git-repo-check` |

Point to a custom config file via `ASTRA_CONFIG_FILE=/path/to/config.json` or `--config`. See [examples/config.example.json](examples/config.example.json).

## Choosing Between `astra-subagent` and `antigravity-bridge`

| Direction | Tool | Purpose |
| :--- | :--- | :--- |
| **Antigravity / any agent -> Codex (`gpt-6.3-astra`)** | **`astra-subagent`** (this repo) | Delegate deep reasoning, math derivations, and code reviews to `codex exec`. |
| **Codex / Claude / OpenCode -> Antigravity IDE** | [`antigravity-bridge`](https://github.com/Zhenqiang-Weng/antigravity-bridge) | Drive live Antigravity IDE sessions from external coding agents. |

## Development & Testing

```bash
uv sync --python 3.12
uv run ruff check --no-cache src tests
uv run pytest -v                 # Unit & adversarial suite (no live tokens spent)
uv run pytest tests_e2e -q       # Opaque-box E2E suite (auto-stages plugin on clean CI)
```

## Inspect on Glama

View `astra-subagent` on the [Glama MCP Server Directory](https://glama.ai/mcp/servers/Zhenqiang-Weng/astra-subagent) to:

- browse the server's tools and check its quality score
- test the server online using [MCP Inspector](https://glama.ai/mcp/inspector)

## License

MIT — see [LICENSE](LICENSE).
