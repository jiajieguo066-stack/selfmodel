"""MCP client setup helpers."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

CLIENTS = {
    "claude-code",
    "codex",
    "cursor-agent",
    "claude-desktop",
    "opencode",
    "mcp-json",
}


def stdio_entry() -> dict[str, Any]:
    return {"command": "selfmodel", "args": ["mcp"]}


def install_client(name: str, *, filename: str | None = None) -> dict[str, Any]:
    client = name.strip().lower()
    if client not in CLIENTS:
        raise ValueError(f"unknown client: {name}")
    home = Path.home()
    if client == "mcp-json":
        path = Path(filename or "selfmodel-mcp.json")
        payload = {"mcpServers": {"selfmodel": stdio_entry()}}
        path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        return {"ok": True, "client": client, "path": str(path.resolve())}
    if client == "claude-code":
        path = home / ".claude.json"
        return _merge_mcp_json(path, client)
    if client == "cursor-agent":
        path = home / ".cursor" / "mcp.json"
        return _merge_mcp_json(path, client)
    if client == "claude-desktop":
        path = home / ".config" / "Claude" / "claude_desktop_config.json"
        if sys_platform_darwin():
            path = home / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"
        return _merge_mcp_json(path, client)
    if client == "codex":
        path = home / ".codex" / "config.toml"
        return _merge_codex(path)
    if client == "opencode":
        path = home / ".config" / "opencode" / "opencode.json"
        return _merge_opencode(path)
    raise ValueError(client)


def sys_platform_darwin() -> bool:
    import sys

    return sys.platform == "darwin"


def _merge_mcp_json(path: Path, client: str) -> dict[str, Any]:
    path.parent.mkdir(parents=True, exist_ok=True)
    data: dict[str, Any] = {}
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            data = {}
    servers = data.setdefault("mcpServers", {})
    servers["selfmodel"] = stdio_entry()
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return {"ok": True, "client": client, "path": str(path)}


def _merge_codex(path: Path) -> dict[str, Any]:
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = path.read_text(encoding="utf-8") if path.exists() else ""
    block = '\n[mcp_servers.selfmodel]\ncommand = "selfmodel"\nargs = ["mcp"]\n'
    if "[mcp_servers.selfmodel]" not in existing:
        path.write_text(existing + block, encoding="utf-8")
    return {"ok": True, "client": "codex", "path": str(path)}


def _merge_opencode(path: Path) -> dict[str, Any]:
    path.parent.mkdir(parents=True, exist_ok=True)
    data: dict[str, Any] = {}
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            data = {}
    mcp = data.setdefault("mcp", {})
    mcp["selfmodel"] = {"type": "local", "command": ["selfmodel", "mcp"]}
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return {"ok": True, "client": "opencode", "path": str(path)}
