#!/usr/bin/env bash
set -euo pipefail

# Install the bundled Antigravity plugin into ~/.gemini/config/plugins/astra-subagent.
# Prefers `astra-subagent plugin install` when installed; falls back to safe Python JSON copy.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

if [[ -x "$REPO_DIR/.venv/bin/astra-subagent" ]]; then
  exec "$REPO_DIR/.venv/bin/astra-subagent" plugin install "$@"
elif command -v astra-subagent >/dev/null 2>&1; then
  exec astra-subagent plugin install "$@"
fi

TARGET_DIR="${ANTIGRAVITY_PLUGIN_DIR:-$HOME/.gemini/config/plugins/astra-subagent}"
MCP_BIN="${ASTRA_SUBAGENT_MCP_BIN:-$(command -v astra-subagent-mcp || echo astra-subagent-mcp)}"
CLI_BIN="${ASTRA_SUBAGENT_BIN:-$(command -v astra-subagent || echo astra-subagent)}"

mkdir -p "$TARGET_DIR"
cp -R "$SCRIPT_DIR/agents" "$TARGET_DIR/"
cp -R "$SCRIPT_DIR/skills" "$TARGET_DIR/"
cp "$SCRIPT_DIR/plugin.json" "$TARGET_DIR/plugin.json"
cp "$SCRIPT_DIR/README.md" "$TARGET_DIR/README.md"
chmod +x "$TARGET_DIR/skills/astra-6-3-max/scripts/delegate.sh"
printf '%s\n' "$CLI_BIN" > "$TARGET_DIR/skills/astra-6-3-max/scripts/.astra-subagent-bin"

python3 - "$TARGET_DIR/mcp_config.json" "$MCP_BIN" <<'PY'
import json, sys
out_path, mcp_bin = sys.argv[1], sys.argv[2]
payload = {"mcpServers": {"astra-subagent": {"command": mcp_bin, "args": []}}}
with open(out_path, "w", encoding="utf-8") as fh:
    json.dump(payload, fh, indent=2, ensure_ascii=False)
    fh.write("\n")
PY

echo "Installed astra-subagent plugin to: $TARGET_DIR"
echo "MCP command: $MCP_BIN"
echo "Restart Antigravity (or reload plugins) to activate."
