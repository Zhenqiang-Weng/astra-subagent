# Astra 6.3 Max Subagent Plugin for Antigravity

This plugin registers the `astra-6-3-max` subagent, matching skill, and `astra-subagent` stdio MCP server inside Antigravity.

## Defaults

- **Model**: `gpt-6.3-astra`
- **Reasoning effort**: `max`
- **Service tier**: `default`
- **Sandbox**: `read-only`
- **Timeout**: unlimited (`null`) by default

## Installation

Recommended (works after `uv tool install astra-subagent` or from source):

```bash
astra-subagent plugin install
```

Check installation status or remove cleanly:

```bash
astra-subagent plugin status
astra-subagent plugin uninstall
```

Reload or restart Antigravity after installing to activate the subagent and MCP server.
