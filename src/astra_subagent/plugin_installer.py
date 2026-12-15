"""Safe, wheel-bundled Antigravity plugin installer for `astra-subagent`."""

from __future__ import annotations

import importlib.resources
import json
import os
import shutil
import time
from pathlib import Path
from typing import Any

from astra_subagent.client_config import resolve_executable

PLUGIN_NAME = "astra-subagent"
PLUGIN_ASSET_FILES: tuple[str, ...] = (
    "plugin.json",
    "README.md",
    "agents/astra-6-3-max.md",
    "skills/astra-6-3-max/SKILL.md",
    "skills/astra-6-3-max/scripts/delegate.sh",
)


def default_plugin_dir() -> Path:
    override = os.environ.get("ANTIGRAVITY_PLUGIN_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    gemini_dir = Path(
        os.environ.get("ANTIGRAVITY_GEMINI_DIR") or (Path.home() / ".gemini")
    ).expanduser()
    return gemini_dir / "config" / "plugins" / PLUGIN_NAME


def _global_antigravity_mcp_config() -> Path:
    gemini_dir = Path(
        os.environ.get("ANTIGRAVITY_GEMINI_DIR") or (Path.home() / ".gemini")
    ).expanduser()
    return gemini_dir / "config" / "mcp_config.json"


def _detect_global_mcp_collision() -> str | None:
    global_cfg = _global_antigravity_mcp_config()
    if not global_cfg.is_file():
        return None
    try:
        data = json.loads(global_cfg.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    servers = data.get("mcpServers") if isinstance(data, dict) else None
    if isinstance(servers, dict) and PLUGIN_NAME in servers:
        return (
            f"Found duplicate '{PLUGIN_NAME}' entry in {global_cfg}. "
            "Because the plugin already registers this MCP server, consider running "
            "`astra-subagent uninstall-mcp --client antigravity` to avoid duplicate tools."
        )
    return None


def _read_bundled_plugin_file(rel_path: str) -> bytes:
    root = importlib.resources.files("astra_subagent.resources").joinpath("plugin")
    node = root
    for part in rel_path.split("/"):
        node = node.joinpath(part)
    return node.read_bytes()


def install_plugin(
    *,
    plugin_dir: str | Path | None = None,
    mcp_command: str | None = None,
    cli_command: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Install the bundled Antigravity plugin from package resources into `plugin_dir`."""
    target = Path(plugin_dir).expanduser() if plugin_dir else default_plugin_dir()
    if target.is_symlink():
        raise ValueError(f"Refusing to install plugin into symlink path: {target}")

    mcp_bin = resolve_executable("astra-subagent-mcp", explicit=mcp_command)
    cli_bin = resolve_executable("astra-subagent", explicit=cli_command)
    mcp_payload = {
        "mcpServers": {
            PLUGIN_NAME: {
                "command": mcp_bin,
                "args": [],
            }
        }
    }

    warnings: list[str] = []
    collision = _detect_global_mcp_collision()
    if collision:
        warnings.append(collision)

    planned_files = [
        *PLUGIN_ASSET_FILES,
        "skills/astra-6-3-max/scripts/.astra-subagent-bin",
        "mcp_config.json",
    ]

    if dry_run:
        return {
            "ok": True,
            "action": "dry_run",
            "plugin_dir": str(target),
            "mcp_command": mcp_bin,
            "cli_command": cli_bin,
            "files": planned_files,
            "mcp_config": mcp_payload,
            "warnings": warnings,
            "next_step": f"Re-run without --dry-run to install into {target}.",
        }

    existed = target.exists()
    backup_dir: str | None = None
    if existed and target.is_dir():
        ts = time.strftime("%Y%m%d-%H%M%S")
        bak = target.with_name(f"{target.name}.bak.{ts}.{os.getpid()}")
        shutil.copytree(target, bak)
        backup_dir = str(bak)

    target.mkdir(parents=True, exist_ok=True)
    for rel_path in PLUGIN_ASSET_FILES:
        dest = target / rel_path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(_read_bundled_plugin_file(rel_path))
        if rel_path.endswith(".sh"):
            dest.chmod(0o755)

    bin_pin = target / "skills" / "astra-6-3-max" / "scripts" / ".astra-subagent-bin"
    bin_pin.write_text(cli_bin + "\n", encoding="utf-8")

    mcp_cfg_path = target / "mcp_config.json"
    tmp = mcp_cfg_path.with_name(f".mcp_config.json.tmp.{os.getpid()}")
    tmp.write_text(json.dumps(mcp_payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, mcp_cfg_path)

    result: dict[str, Any] = {
        "ok": True,
        "action": "updated" if existed else "installed",
        "plugin_dir": str(target),
        "mcp_command": mcp_bin,
        "cli_command": cli_bin,
        "files": planned_files,
        "warnings": warnings,
        "next_step": "Reload plugins or restart Antigravity to activate astra-6-3-max.",
    }
    if backup_dir:
        result["backup_dir"] = backup_dir
    return result


def plugin_status(*, plugin_dir: str | Path | None = None) -> dict[str, Any]:
    """Inspect whether the Antigravity plugin is installed and its executables are valid."""
    target = Path(plugin_dir).expanduser() if plugin_dir else default_plugin_dir()
    installed = target.is_dir() and (target / "plugin.json").is_file()
    missing_files = [
        rel for rel in (*PLUGIN_ASSET_FILES, "mcp_config.json") if not (target / rel).is_file()
    ]

    mcp_command: str | None = None
    mcp_executable = False
    version: str | None = None
    if (target / "plugin.json").is_file():
        try:
            pj = json.loads((target / "plugin.json").read_text(encoding="utf-8"))
            if isinstance(pj, dict):
                version = pj.get("version")
        except (OSError, json.JSONDecodeError):
            pass
    if (target / "mcp_config.json").is_file():
        try:
            mc = json.loads((target / "mcp_config.json").read_text(encoding="utf-8"))
            cmd = mc.get("mcpServers", {}).get(PLUGIN_NAME, {}).get("command")
            if isinstance(cmd, str) and cmd:
                mcp_command = cmd
                p = Path(cmd)
                mcp_executable = (
                    (p.is_file() and os.access(p, os.X_OK))
                    if os.path.sep in cmd
                    else bool(shutil.which(cmd))
                )
        except (OSError, json.JSONDecodeError, AttributeError):
            pass

    warnings: list[str] = []
    collision = _detect_global_mcp_collision()
    if collision:
        warnings.append(collision)

    ok = installed and not missing_files and mcp_executable
    return {
        "ok": ok,
        "installed": installed,
        "plugin_dir": str(target),
        "version": version,
        "mcp_command": mcp_command,
        "mcp_executable": mcp_executable,
        "missing_files": missing_files,
        "warnings": warnings,
    }


def uninstall_plugin(
    *,
    plugin_dir: str | Path | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Safely remove an installed Antigravity plugin directory."""
    target = Path(plugin_dir).expanduser() if plugin_dir else default_plugin_dir()
    if not target.exists():
        return {
            "ok": True,
            "action": "not_found",
            "plugin_dir": str(target),
        }
    if target.is_symlink():
        raise ValueError(f"Refusing to remove symlink plugin path: {target}")
    if not (target / "plugin.json").is_file():
        raise ValueError(
            f"Refusing to remove {target}: missing plugin.json marker."
        )
    if dry_run:
        return {
            "ok": True,
            "action": "dry_run",
            "plugin_dir": str(target),
            "next_step": f"Re-run without --dry-run to remove {target}.",
        }
    shutil.rmtree(target)
    return {
        "ok": True,
        "action": "removed",
        "plugin_dir": str(target),
    }
