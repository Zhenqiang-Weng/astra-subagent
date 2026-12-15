#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PINNED_BIN_FILE="$SCRIPT_DIR/.astra-subagent-bin"

if [[ -n "${ASTRA_SUBAGENT_BIN:-}" ]]; then
  BIN="$ASTRA_SUBAGENT_BIN"
elif [[ -f "$PINNED_BIN_FILE" ]]; then
  BIN="$(tr -d '\r\n' < "$PINNED_BIN_FILE")"
elif command -v astra-subagent >/dev/null 2>&1; then
  BIN="$(command -v astra-subagent)"
else
  REPO_CANDIDATE="$(cd "$SCRIPT_DIR/../../../.." && pwd)/.venv/bin/astra-subagent"
  BIN="$REPO_CANDIDATE"
fi

has_json=false
for arg in "$@"; do
  if [[ "$arg" == "--json" ]]; then
    has_json=true
    break
  fi
done

if [[ ! -f "$BIN" || ! -x "$BIN" ]]; then
  msg="astra-subagent binary not found or not executable: $BIN"
  echo "error: $msg" >&2
  if [[ "$has_json" == true ]]; then
    escaped_msg="${msg//\\/\\\\}"
    escaped_msg="${escaped_msg//\"/\\\"}"
    escaped_msg="${escaped_msg//$'\n'/\\n}"
    escaped_msg="${escaped_msg//$'\r'/\\r}"
    escaped_msg="${escaped_msg//$'\t'/\\t}"
    printf '{"ok":false,"error":"%s"}\n' "$escaped_msg"
  fi
  exit 127
fi

if [[ $# -eq 0 ]]; then
  if [[ -t 0 ]]; then
    exec "$BIN" --help
  else
    exec "$BIN" run
  fi
fi

case "$1" in
  run|dry-run|doctor|config|mcp-config|install-mcp|uninstall-mcp|plugin|serve|-h|--help|-V|--version)
    exec "$BIN" "$@"
    ;;
  *)
    exec "$BIN" run "$@"
    ;;
esac
