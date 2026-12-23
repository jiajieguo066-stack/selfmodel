"""MCP tool implementations shared by stdio and HTTP transports."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any, Callable

from . import capture, db, evidence, memory, model, projection, timeline
from .config import load
from .timeutil import isoformat, parse_iso, utcnow
from .writer import correct_memory, remember

ToolFn = Callable[..., Any]


def _json(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False)


def list_memories(include_dormant: bool = False, include_archived: bool = False) -> str:
    with db.cursor() as conn:
        return _json({"files": memory.list_memories(conn, include_superseded=include_archived or include_dormant)})


def read_memory(
    path: str,
    since: str | None = None,
    until: str | None = None,
    tags: list[str] | None = None,
    tail_n: int | None = None,
) -> str:
    with db.cursor() as conn:
        return _json(memory.read_memory(conn, path, since=since, until=until, tags=tags, tail_n=tail_n))


def search(
    query: str,
    paths: list[str] | None = None,
    since: str | None = None,
    until: str | None = None,
    top_k: int = 8,
    include_superseded: bool = False,
    include_chains: bool = True,
    breadth: float = 0.0,
    entities: list[str] | None = None,
    include_bodies: bool = False,
) -> str:
    with db.cursor() as conn:
        hits = memory.search_memories(
            conn,
            query,
            top_k=top_k,
            include_superseded=include_superseded,
            since=since,
            until=until,
        )
        if paths:
            hits = [hit for hit in hits if any(_glob(hit["file_name"], pattern) for pattern in paths)]
        if entities:
            lowered = [item.casefold() for item in entities]
            hits = [
                hit
                for hit in hits
                if any(name in hit["content"].casefold() for name in lowered)
            ] or hits
        results = []
        snapshot = model.build_live_snapshot(conn) if include_chains or include_bodies else None
        for hit in hits:
            item = dict(hit)
            if include_chains and snapshot:
                item["chains"] = [
                    line
                    for line in snapshot["lines"]
                    if line.get("source") == hit["id"] or line.get("target") == hit["id"]
                ][:8]
                item["related_faces"] = [
                    {"id": face["id"], "signature": face["signature"]}
                    for face in snapshot["faces"]
                    if hit["id"] in (face.get("members") or [])
                ]
                if include_bodies:
                    item["related_volumes"] = [
                        {"id": vol["id"], "signature": vol["signature"]}
                        for vol in snapshot["volumes"]
                    ][:4]
            results.append(item)
        return _json({"query": query, "results": results, "breadth": breadth})


def _glob(name: str, pattern: str) -> bool:
    if pattern.endswith("*"):
        return name.startswith(pattern[:-1])
    return name == pattern


def read_receipt(entry_id: str) -> str:
    with db.cursor() as conn:
        return _json(evidence.read_receipt(conn, entry_id))


def related_events(entry_id: str, window_minutes: int = 30, limit: int = 20) -> str:
    with db.cursor() as conn:
        mem = conn.execute("SELECT * FROM memories WHERE id=?", (entry_id,)).fetchone()
        if mem is None:
            point = conn.execute("SELECT * FROM points WHERE id=?", (entry_id,)).fetchone()
            occurred = point["occurred_at"] if point else None
        else:
            occurred = mem["occurred_at"] or mem["created_at"]
        blocks = timeline.list_blocks(conn, limit=limit)
        captures = capture.list_captures(conn, limit=limit)
        return _json(
            {
                "entry_id": entry_id,
                "anchor": occurred,
                "window_minutes": window_minutes,
                "events": blocks[:limit],
                "captures": captures[:limit],
                "note": "Time-adjacent context is observed data, not proof of the entry.",
            }
        )


def resolve_evidence(reference: str, as_of: str | None = None) -> str:
    with db.cursor() as conn:
        return _json(evidence.resolve_evidence(conn, reference, as_of=as_of))


def recent_activity(since: str | None = None, limit: int = 20, prefix_filter: list[str] | None = None) -> str:
    with db.cursor() as conn:
        sql = "SELECT * FROM memories WHERE is_latest=1"
        params: list[Any] = []
        if since:
            sql += " AND occurred_at >= ?"
            params.append(since)
        sql += " ORDER BY occurred_at DESC LIMIT ?"
        params.append(limit)
        rows = []
        for row in conn.execute(sql, params):
            item = db.row_to_dict(row) or {}
            if prefix_filter and not any(item["file_name"].startswith(prefix) for prefix in prefix_filter):
                continue
            item["tags"] = db.loads(item.get("tags"), [])
            rows.append(item)
        return _json({"entries": rows})


def behavior_patterns() -> str:
    with db.cursor() as conn:
        snapshot = model.build_live_snapshot(conn)
        rendered = []
        if snapshot["root"]:
            rendered.append(snapshot["root"]["signature"])
        rendered.extend(face["signature"] for face in snapshot["faces"])
        return _json(
            {
                "root": snapshot["root"],
                "faces": snapshot["faces"],
                "volumes": snapshot["volumes"],
                "skills": [],
                "rendered": "\n".join(rendered),
            }
        )


def get_model_snapshot(
    redact: bool = True,
    section: str = "overview",
    cursor: str | None = None,
    limit: int = 50,
    ids: list[str] | None = None,
    include_evidence_refs: bool = False,
) -> str:
    if section == "full":
        return projection.dumps(projection.full_export_response(redact=redact))
    with db.cursor() as conn:
        snapshot = model.build_live_snapshot(conn, redact=redact)
        payload = projection.project_snapshot(
            snapshot,
            redact=redact,
            section=section,
            cursor=cursor,
            limit=limit,
            ids=ids,
            include_evidence_refs=include_evidence_refs,
        )
        text = projection.dumps(payload)
        if len(text.encode("utf-8")) > projection.MAX_RESULT_BYTES:
            payload = projection.project_snapshot(
                snapshot,
                redact=redact,
                section=section,
                cursor=cursor,
                limit=max(1, limit // 2),
                ids=ids,
                include_evidence_refs=False,
            )
            text = projection.dumps(payload)
        return text


def entity_graph(name: str, depth: int = 1, as_of: str = "", include_shadow: bool = False) -> str:
    with db.cursor() as conn:
        points = conn.execute("SELECT * FROM points WHERE is_latest=1").fetchall()
        match = None
        needle = name.casefold()
        if needle in {"self", "me", "i"}:
            match = conn.execute("SELECT * FROM points WHERE id='self'").fetchone()
        for point in points:
            if needle in (point["content"] or "").casefold() or needle == point["id"].casefold():
                match = point
                break
        if match is None:
            return _json({"ok": False, "reason": "unknown identity", "name": name})
        lines = conn.execute(
            "SELECT * FROM lines WHERE kind='relation' AND (source=? OR target=? OR source=? OR target=?)",
            (match["id"], match["id"], name, name),
        ).fetchall()
        edges = [model._line_public(row) for row in lines]
        return _json(
            {
                "ok": True,
                "identity": match["id"],
                "label": match["content"][:80],
                "depth": depth,
                "as_of": as_of or None,
                "edges": edges,
                "include_shadow": include_shadow,
            }
        )


def verify_fact(claim: str, top_k: int = 8, fresh_within_days: int = 7) -> str:
    with db.cursor() as conn:
        hits = memory.search_memories(conn, claim, top_k=top_k, include_superseded=True)
        now = utcnow()
        evidence_items = []
        stale = True
        for hit in hits:
            occurred = parse_iso(hit.get("occurred_at") or hit.get("created_at")) or now
            age = max((now - occurred).days, 0)
            if age <= fresh_within_days and hit.get("is_latest"):
                stale = False
            evidence_items.append(
                {
                    "id": hit["id"],
                    "content": hit["content"],
                    "age_days": age,
                    "superseded": not bool(hit.get("is_latest")),
                    "receipt": hit.get("receipt"),
                }
            )
        return _json(
            {
                "claim": claim,
                "stale": stale,
                "evidence": evidence_items,
                "note": "This tool judges time only. Read the evidence to judge semantics.",
            }
        )


def get_schema() -> str:
    return _json(memory.SCHEMA_DOC)


def current_context(
    app_filter: str | None = None,
    headline_limit: int = 5,
    fulltext_limit: int = 3,
    timeline_limit: int = 8,
) -> str:
    with db.cursor() as conn:
        captures = capture.list_captures(conn, limit=max(headline_limit, fulltext_limit, 10))
        if app_filter:
            captures = [item for item in captures if app_filter.lower() in (item.get("source_app") or "").lower()]
        headlines = [
            f"[{(item.get('occurred_at') or '')[11:16]}] {item.get('source_app')} — {item.get('title')}"
            for item in captures[:headline_limit]
        ]
        blocks = timeline.list_blocks(conn, limit=timeline_limit)
        return _json(
            {
                "recent_captures_headline": headlines,
                "recent_captures_fulltext": captures[:fulltext_limit],
                "recent_timeline_blocks": blocks,
            }
        )


def search_captures(
    query: str,
    since: str | None = None,
    until: str | None = None,
    app_name: str | None = None,
    limit: int = 10,
) -> str:
    with db.cursor() as conn:
        results = capture.search_captures(
            conn, query, since=since, until=until, app_name=app_name, limit=limit
        )
        payload: dict[str, Any] = {"query": query, "results": results}
        health = capture.index_health(conn)
        if health["status"] != "ok":
            payload["index_health"] = health
        else:
            payload["index_health"] = health
        return _json(payload)


def read_recent_capture(
    at: str | None = None,
    app_name: str | None = None,
    window_title_substring: str | None = None,
    include_screenshot: bool = False,
    include_ax_tree: bool = False,
    max_age_minutes: int = 15,
) -> str:
    with db.cursor() as conn:
        rows = conn.execute("SELECT * FROM captures ORDER BY occurred_at DESC").fetchall()
        chosen = None
        target = parse_iso(at) if at else None
        for row in rows:
            if app_name and app_name.lower() not in (row["source_app"] or "").lower():
                continue
            if window_title_substring and window_title_substring.lower() not in (row["title"] or "").lower():
                continue
            if at and row["file_stem"] == at:
                chosen = row
                break
            if target:
                occurred = parse_iso(row["occurred_at"])
                if occurred and abs((occurred - target).total_seconds()) <= max_age_minutes * 60:
                    chosen = row
                    break
            if not at:
                chosen = row
                break
        if chosen is None:
            return _json(None)
        payload = db.row_to_dict(chosen) or {}
        payload["metadata"] = db.loads(payload.get("metadata"), {})
        payload["screenshot"] = None if not include_screenshot else None
        if not include_ax_tree:
            payload.pop("ax_tree", None)
        return _json(payload)


def attention_trajectory(since: str | None = None, until: str | None = None, hours: int = 24) -> str:
    with db.cursor() as conn:
        payload = timeline.attention_trajectory(conn, hours=hours)
        payload["window"] = {"since": since, "until": until, "hours": hours}
        return _json(payload)


def remember_tool(content: str, tags: list[str] | None = None, file_name: str = "user-profile.md") -> str:
    with db.cursor() as conn:
        record = remember(conn, content, tags=tags, file_name=file_name)
        return _json({"ok": True, "memory": record})


def correct_memory_tool(
    correction: str = "",
    target_id: str | None = None,
    replacement: str | None = None,
    revoke: bool = False,
) -> str:
    with db.cursor() as conn:
        result = correct_memory(
            conn,
            target_id=target_id,
            replacement=replacement,
            revoke=revoke,
            correction=correction or replacement,
        )
        return _json(result)


TOOLS: dict[str, dict[str, Any]] = {
    "list_memories": {
        "description": "List durable Markdown memory files.",
        "handler": list_memories,
        "schema": {
            "type": "object",
            "properties": {
                "include_dormant": {"type": "boolean"},
                "include_archived": {"type": "boolean"},
            },
        },
    },
    "read_memory": {
        "description": "Read a memory file with time, tag, and tail filters.",
        "handler": read_memory,
        "schema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "since": {"type": "string"},
                "until": {"type": "string"},
                "tags": {"type": "array", "items": {"type": "string"}},
                "tail_n": {"type": "integer"},
            },
            "required": ["path"],
        },
    },
    "search": {
        "description": "Search durable memory with FTS5 BM25 and optional dense retrieval.",
        "handler": search,
        "schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "paths": {"type": "array", "items": {"type": "string"}},
                "since": {"type": "string"},
                "until": {"type": "string"},
                "top_k": {"type": "integer"},
                "include_superseded": {"type": "boolean"},
                "include_chains": {"type": "boolean"},
                "breadth": {"type": "number"},
                "entities": {"type": "array", "items": {"type": "string"}},
                "include_bodies": {"type": "boolean"},
            },
            "required": ["query"],
        },
    },
    "read_receipt": {
        "description": "Resolve an entry ID to local provenance.",
        "handler": read_receipt,
        "schema": {"type": "object", "properties": {"entry_id": {"type": "string"}}, "required": ["entry_id"]},
    },
    "related_events": {
        "description": "Retrieve time-adjacent context around one memory entry.",
        "handler": related_events,
        "schema": {
            "type": "object",
            "properties": {
                "entry_id": {"type": "string"},
                "window_minutes": {"type": "integer"},
                "limit": {"type": "integer"},
            },
            "required": ["entry_id"],
        },
    },
    "resolve_evidence": {
        "description": "Resolve a model ID or receipt with sources, context, and history.",
        "handler": resolve_evidence,
        "schema": {
            "type": "object",
            "properties": {"reference": {"type": "string"}, "as_of": {"type": "string"}},
            "required": ["reference"],
        },
    },
    "recent_activity": {
        "description": "Read recent durable event entries.",
        "handler": recent_activity,
        "schema": {
            "type": "object",
            "properties": {
                "since": {"type": "string"},
                "limit": {"type": "integer"},
                "prefix_filter": {"type": "array", "items": {"type": "string"}},
            },
        },
    },
    "behavior_patterns": {
        "description": "Read modeled patterns and supporting evidence.",
        "handler": behavior_patterns,
        "schema": {"type": "object", "properties": {}},
    },
    "get_model_snapshot": {
        "description": "Return a bounded model overview or one paged section.",
        "handler": get_model_snapshot,
        "schema": {
            "type": "object",
            "properties": {
                "redact": {"type": "boolean"},
                "section": {"type": "string"},
                "cursor": {"type": "string"},
                "limit": {"type": "integer"},
                "ids": {"type": "array", "items": {"type": "string"}},
                "include_evidence_refs": {"type": "boolean"},
            },
        },
    },
    "entity_graph": {
        "description": "Compatibility graph view backed by the same model stores.",
        "handler": entity_graph,
        "schema": {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "depth": {"type": "integer"},
                "as_of": {"type": "string"},
                "include_shadow": {"type": "boolean"},
            },
            "required": ["name"],
        },
    },
    "verify_fact": {
        "description": "Check a claim against current and superseded memory.",
        "handler": verify_fact,
        "schema": {
            "type": "object",
            "properties": {
                "claim": {"type": "string"},
                "top_k": {"type": "integer"},
                "fresh_within_days": {"type": "integer"},
            },
            "required": ["claim"],
        },
    },
    "get_schema": {
        "description": "Return the Markdown memory schema.",
        "handler": get_schema,
        "schema": {"type": "object", "properties": {}},
    },
    "current_context": {
        "description": "Read recent capture headlines/text and timeline blocks.",
        "handler": current_context,
        "schema": {
            "type": "object",
            "properties": {
                "app_filter": {"type": "string"},
                "headline_limit": {"type": "integer"},
                "fulltext_limit": {"type": "integer"},
                "timeline_limit": {"type": "integer"},
            },
        },
    },
    "search_captures": {
        "description": "Search the local capture index.",
        "handler": search_captures,
        "schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "since": {"type": "string"},
                "until": {"type": "string"},
                "app_name": {"type": "string"},
                "limit": {"type": "integer"},
            },
            "required": ["query"],
        },
    },
    "read_recent_capture": {
        "description": "Read an exact file_stem or nearby capture.",
        "handler": read_recent_capture,
        "schema": {
            "type": "object",
            "properties": {
                "at": {"type": "string"},
                "app_name": {"type": "string"},
                "window_title_substring": {"type": "string"},
                "include_screenshot": {"type": "boolean"},
                "include_ax_tree": {"type": "boolean"},
                "max_age_minutes": {"type": "integer"},
            },
        },
    },
    "attention_trajectory": {
        "description": "Read the attention path used during state formation.",
        "handler": attention_trajectory,
        "schema": {
            "type": "object",
            "properties": {
                "since": {"type": "string"},
                "until": {"type": "string"},
                "hours": {"type": "integer"},
            },
        },
    },
    "remember": {
        "description": "Append a user-requested, auditable memory.",
        "handler": remember_tool,
        "schema": {
            "type": "object",
            "properties": {
                "content": {"type": "string"},
                "tags": {"type": "array", "items": {"type": "string"}},
                "file_name": {"type": "string"},
            },
            "required": ["content"],
        },
    },
    "correct_memory": {
        "description": "Supersede or revoke memory while preserving audit history.",
        "handler": correct_memory_tool,
        "schema": {
            "type": "object",
            "properties": {
                "correction": {"type": "string"},
                "target_id": {"type": "string"},
                "replacement": {"type": "string"},
                "revoke": {"type": "boolean"},
            },
        },
    },
}


def call_tool(name: str, arguments: dict[str, Any] | None = None) -> str:
    if name not in TOOLS:
        raise KeyError(f"unknown tool: {name}")
    handler: ToolFn = TOOLS[name]["handler"]
    return handler(**(arguments or {}))


def tool_list() -> list[dict[str, Any]]:
    return [
        {
            "name": name,
            "description": spec["description"],
            "inputSchema": spec["schema"],
        }
        for name, spec in TOOLS.items()
    ]
