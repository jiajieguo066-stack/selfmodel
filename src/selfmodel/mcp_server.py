"""MCP JSON-RPC server for stdio and Streamable HTTP."""

from __future__ import annotations

import json
import sys
from typing import Any

from . import __version__, mcp_tools
from .config import load

PROTOCOL_VERSION = "2024-11-05"


def handle_rpc(message: dict[str, Any]) -> dict[str, Any] | None:
    method = message.get("method")
    msg_id = message.get("id")
    if method is None:
        return _error(msg_id, -32600, "invalid request")
    if msg_id is None and str(method).startswith("notifications/"):
        return None
    try:
        if method == "initialize":
            result = {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "selfmodel", "version": __version__},
            }
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": mcp_tools.tool_list()}
        elif method == "tools/call":
            params = message.get("params") or {}
            name = params.get("name")
            arguments = params.get("arguments") or {}
            text = mcp_tools.call_tool(name, arguments)
            result = {"content": [{"type": "text", "text": text}], "isError": False}
        elif method in {"notifications/initialized", "initialized"}:
            return None
        else:
            return _error(msg_id, -32601, f"method not found: {method}")
        if msg_id is None:
            return None
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}
    except Exception as exc:  # noqa: BLE001
        if msg_id is None:
            return None
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "content": [{"type": "text", "text": json.dumps({"error": str(exc)})}],
                "isError": True,
            },
        }


def _error(msg_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def _read_stdio_message() -> dict[str, Any] | None:
    header = b""
    while True:
        line = sys.stdin.buffer.readline()
        if not line:
            return None
        if line in {b"\r\n", b"\n"}:
            break
        header += line
        if line.startswith(b"{") or line.startswith(b"["):
            return json.loads(line.decode("utf-8"))
    length = 0
    for raw in header.decode("utf-8", errors="replace").splitlines():
        if raw.lower().startswith("content-length:"):
            length = int(raw.split(":", 1)[1].strip())
    if length <= 0:
        return None
    body = sys.stdin.buffer.read(length)
    if not body:
        return None
    return json.loads(body.decode("utf-8"))


def _write_stdio_message(payload: dict[str, Any]) -> None:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    sys.stdout.buffer.write(f"Content-Length: {len(body)}\r\n\r\n".encode("ascii") + body)
    sys.stdout.buffer.flush()


def run_stdio() -> None:
    load()
    while True:
        try:
            message = _read_stdio_message()
        except json.JSONDecodeError:
            continue
        if message is None:
            break
        if isinstance(message, list):
            for item in message:
                response = handle_rpc(item)
                if response is not None:
                    _write_stdio_message(response)
            continue
        response = handle_rpc(message)
        if response is not None:
            _write_stdio_message(response)
