#!/usr/bin/env bash
set -euo pipefail

# Install the bundled Antigravity plugin into ~/.gemini/config/plugins/astra-subagent
# with resolved binary paths for this machine.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
TARGET_DIR="${ANTIGRAVITY_PLUGIN_DIR:-$HOME/.gemini/config/plugins/astra-subagent}"

if [[ -n "${ASTRA_SUBAGENT_MCP_BIN:-}" ]]; then
  MCP_BIN="$ASTRA_SUBAGENT_MCP_BIN"
elif [[ -x "$REPO_DIR/.venv/bin/astra-subagent-mcp" ]]; then
  MCP_BIN="$REPO_DIR/.venv/bin/astra-subagent-mcp"
elif command -v astra-subagent-mcp >/dev/null 2>&1; then
  MCP_BIN="$(command -v astra-subagent-mcp)"
else
  MCP_BIN="astra-subagent-mcp"
fi

mkdir -p "$TARGET_DIR"
cp -R "$SCRIPT_DIR/agents" "$TARGET_DIR/"
cp -R "$SCRIPT_DIR/skills" "$TARGET_DIR/"
cp "$SCRIPT_DIR/plugin.json" "$TARGET_DIR/plugin.json"
chmod +x "$TARGET_DIR/skills/astra-6-3-max/scripts/delegate.sh"

cat > "$TARGET_DIR/mcp_config.json" <<EOF
{
  "mcpServers": {
    "astra-subagent": {
      "command": "$MCP_BIN",
      "args": []
    }
  }
}
EOF

echo "Installed astra-subagent plugin to: $TARGET_DIR"
echo "MCP command: $MCP_BIN"
echo "Restart Antigravity (or reload plugins) to activate."
