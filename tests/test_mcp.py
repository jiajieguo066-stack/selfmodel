from __future__ import annotations

import json
from pathlib import Path

from selfmodel import importer, mcp_tools, model, projection
from selfmodel.mcp_server import handle_rpc


def _ready(root: Path, sample_notes: Path) -> None:
    importer.import_data(sample_notes, root=root)
    model.run_model_build()


def test_all_mcp_tools_are_callable(root: Path, sample_notes: Path) -> None:
    _ready(root, sample_notes)
    names = {item["name"] for item in mcp_tools.tool_list()}
    required = {
        "list_memories",
        "read_memory",
        "search",
        "read_receipt",
        "related_events",
        "resolve_evidence",
        "recent_activity",
        "behavior_patterns",
        "get_model_snapshot",
        "entity_graph",
        "verify_fact",
        "get_schema",
        "current_context",
        "search_captures",
        "read_recent_capture",
        "attention_trajectory",
        "remember",
        "correct_memory",
    }
    assert required <= names
    listed = json.loads(mcp_tools.list_memories())
    assert listed["files"]
    path = listed["files"][0]["path"]
    memory = json.loads(mcp_tools.read_memory(path))
    assert memory["entries"]
    entry_id = memory["entries"][0]["id"]
    search = json.loads(mcp_tools.search("runtime", include_chains=True))
    assert "results" in search
    receipt = json.loads(mcp_tools.read_receipt(entry_id))
    assert receipt["reference"]
    related = json.loads(mcp_tools.related_events(entry_id))
    assert "events" in related
    resolved = json.loads(mcp_tools.resolve_evidence(entry_id))
    assert "sources" in resolved and "context" in resolved and "history" in resolved
    assert json.loads(mcp_tools.recent_activity())["entries"]
    patterns = json.loads(mcp_tools.behavior_patterns())
    assert "faces" in patterns
    overview = json.loads(mcp_tools.get_model_snapshot())
    assert overview["section"] == "overview"
    assert overview["projection_schema_version"] == 1
    assert "points" not in overview
    graph = json.loads(mcp_tools.entity_graph("self"))
    assert graph["ok"] is True
    fact = json.loads(mcp_tools.verify_fact("I prefer quiet mornings"))
    assert "evidence" in fact
    schema = json.loads(mcp_tools.get_schema())
    assert "files" in schema
    context = json.loads(mcp_tools.current_context())
    assert "recent_timeline_blocks" in context
    captures = json.loads(mcp_tools.search_captures("SelfModel"))
    assert "index_health" in captures
    recent = json.loads(mcp_tools.read_recent_capture())
    assert recent is None or recent.get("id")
    trajectory = json.loads(mcp_tools.attention_trajectory())
    assert "trajectory" in trajectory
    remembered = json.loads(mcp_tools.remember_tool("Owner wrote this on purpose."))
    assert remembered["ok"] is True
    corrected = json.loads(
        mcp_tools.correct_memory_tool(
            target_id=remembered["memory"]["id"],
            replacement="Owner wrote this on purpose, then corrected it.",
        )
    )
    assert corrected["ok"] is True


def test_snapshot_pagination_and_byte_budget(root: Path, sample_notes: Path) -> None:
    _ready(root, sample_notes)
    first = json.loads(mcp_tools.get_model_snapshot(section="points", limit=2))
    assert first["section"] == "points"
    assert len(first["items"]) <= 2
    encoded = json.dumps(first, ensure_ascii=False, separators=(",", ":"))
    assert len(encoded.encode("utf-8")) <= projection.MAX_RESULT_BYTES
    if first["paging"]["next_cursor"]:
        second = json.loads(
            mcp_tools.get_model_snapshot(section="points", limit=2, cursor=first["paging"]["next_cursor"])
        )
        assert second["items"]
        assert second["items"][0]["id"] != first["items"][0]["id"]
    full = json.loads(mcp_tools.get_model_snapshot(section="full"))
    assert full["canonical_snapshot_complete"] is False
    assert "selfmodel model export" in full["full_export"]["cli"]
    ids = [item["id"] for item in first["items"][:1]]
    focused = json.loads(mcp_tools.get_model_snapshot(section="points", ids=ids))
    assert focused["items"][0]["id"] == ids[0]


def test_stdio_rpc_initialize_and_list(root: Path) -> None:
    init = handle_rpc({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert init["result"]["serverInfo"]["name"] == "selfmodel"
    listed = handle_rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    names = {tool["name"] for tool in listed["result"]["tools"]}
    assert "search" in names
    called = handle_rpc(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "get_schema", "arguments": {}},
        }
    )
    assert called["result"]["content"][0]["type"] == "text"
