"""Incremental reducer: durable event memories and evidence-gated deltas."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from . import db, extract, ids, memory
from .candidates import observe_candidate
from .config import Config, load
from .timeutil import isoformat, parse_iso, utc_day, utcnow


def _event_file(occurred_at: str) -> str:
    return f"event-{utc_day(occurred_at)}.md"


def _already_written(conn, session_id: str) -> bool:
    row = conn.execute(
        "SELECT modeled_at, status FROM sessions WHERE id=?",
        (session_id,),
    ).fetchone()
    return bool(row and row["modeled_at"])


def reduce_session(conn, session_id: str, config: Config, root: Path | None = None) -> dict[str, Any]:
    session = conn.execute("SELECT * FROM sessions WHERE id=?", (session_id,)).fetchone()
    if session is None:
        return {"session_id": session_id, "written": 0, "skipped": True}
    if session["modeled_at"]:
        return {"session_id": session_id, "written": 0, "idempotent": True}
    capture_ids = db.loads(session["capture_ids"], [])
    captures = []
    for capture_id in capture_ids:
        row = conn.execute("SELECT * FROM captures WHERE id=?", (capture_id,)).fetchone()
        if row:
            captures.append(row)
    written = 0
    for row in captures:
        metadata = db.loads(row["metadata"], {})
        extracted = extract.extract_from_text(row["title"], row["text"], metadata)
        extracted = extract.maybe_llm_enrich(config, row["title"], row["text"], extracted)
        summary = _session_summary(row, extracted)
        event = memory.write_memory(
            conn,
            content=summary,
            file_name=_event_file(row["occurred_at"]),
            tags=["event", extracted["domain"], *(extracted.get("tags") or [])][:12],
            occurred_at=row["occurred_at"],
            session_id=session_id,
            source="imported" if row["imported"] else "derived",
            layer="event",
            root=root,
            memory_id=ids.stable_id("mem", "event", session_id, row["id"]),
        )
        written += 1
        _apply_extraction(conn, row, extracted, event, session_id, root)
        for alias in extracted.get("owner_aliases") or []:
            _record_alias(conn, alias, session_id)
    now = isoformat(utcnow())
    conn.execute(
        "UPDATE sessions SET status='reduced', modeled_at=?, flush_end=? WHERE id=?",
        (now, session["end_time"], session_id),
    )
    return {"session_id": session_id, "written": written, "idempotent": False}


def _session_summary(row, extracted: dict[str, Any]) -> str:
    facts = extracted.get("facts") or []
    lead = facts[0] if facts else (row["text"] or row["title"])[:280]
    entities = ", ".join(item["name"] for item in extracted.get("entities") or [])[:200]
    suffix = f" Involving: {entities}." if entities else ""
    return f"[{row['source_app']}] {row['title']}: {lead}{suffix}".strip()


def _file_for_entity(kind: str, name: str, domain: str) -> str:
    slug = "".join(ch.lower() if ch.isalnum() else "-" for ch in name).strip("-") or "item"
    if kind == "person":
        return f"person-{slug}.md"
    if domain == "work":
        return f"project-{slug}.md"
    if domain in {"craft", "health"}:
        return "user-preferences.md"
    return f"topic-{slug}.md"


def _apply_extraction(conn, row, extracted: dict[str, Any], event: dict[str, Any], session_id: str, root) -> None:
    receipt = event["receipt"]
    for fact in extracted.get("facts") or []:
        file_name = "user-profile.md" if extracted.get("first_person") else _event_file(row["occurred_at"])
        if extracted.get("domain") in {"craft", "health"}:
            file_name = "user-preferences.md"
        candidate = observe_candidate(
            conn,
            kind="assertion",
            identity=ids.canonical_hash(fact)[:16],
            content=fact,
            session_id=session_id,
            receipt=receipt,
        )
        if candidate["promote"]:
            memory.write_memory(
                conn,
                content=fact,
                file_name=file_name,
                tags=["fact", extracted["domain"], "source:heuristic"],
                occurred_at=row["occurred_at"],
                session_id=session_id,
                source="derived",
                layer="fact",
                root=root,
                memory_id=ids.stable_id("mem", "fact", candidate["id"]),
            )
    for entity in extracted.get("entities") or []:
        candidate = observe_candidate(
            conn,
            kind=entity["kind"],
            identity=entity["name"],
            content=f"{entity['name']} appears in owner evidence.",
            session_id=session_id,
            receipt=receipt,
        )
        if candidate["promote"]:
            memory.write_memory(
                conn,
                content=f"{entity['name']} is a recurring {entity['kind']} in the owner's notes.",
                file_name=_file_for_entity(entity["kind"], entity["name"], extracted["domain"]),
                tags=["entity", entity["kind"], extracted["domain"]],
                occurred_at=row["occurred_at"],
                session_id=session_id,
                source="derived",
                layer="entity",
                root=root,
                memory_id=ids.stable_id("mem", "entity", candidate["id"]),
            )


def _record_alias(conn, alias: str, session_id: str) -> None:
    now = isoformat(utcnow())
    row = conn.execute("SELECT * FROM owner_aliases WHERE alias=?", (alias.casefold(),)).fetchone()
    evidence = []
    if row:
        evidence = db.loads(row["evidence"], [])
    if session_id and session_id not in evidence:
        evidence.append(session_id)
    status = "active" if len(evidence) >= 1 else "pending"
    # Explicit first-person identity statements promote immediately.
    conn.execute(
        """
        INSERT INTO owner_aliases(alias, status, evidence, created_at)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(alias) DO UPDATE SET status=excluded.status, evidence=excluded.evidence
        """,
        (alias.casefold(), status, db.dumps(evidence), now),
    )


def reduce_pending(conn, config: Config | None = None, root: Path | None = None) -> dict[str, Any]:
    cfg = config or load(root)
    sessions = conn.execute(
        "SELECT id FROM sessions WHERE modeled_at IS NULL ORDER BY start_time ASC"
    ).fetchall()
    results = [reduce_session(conn, row["id"], cfg, root) for row in sessions]
    return {"sessions": len(results), "results": results}


def remember(
    conn,
    content: str,
    *,
    tags: list[str] | None = None,
    file_name: str = "user-profile.md",
    root: Path | None = None,
) -> dict[str, Any]:
    record = memory.write_memory(
        conn,
        content=content,
        file_name=file_name,
        tags=[*(tags or []), "source:owner-edit"],
        source="owner-edit",
        layer="fact",
        confidence=0.95,
        root=root,
    )
    observe_candidate(
        conn,
        kind="assertion",
        identity=ids.canonical_hash(content)[:16],
        content=content,
        session_id="owner-edit",
        receipt=record["receipt"],
        owner_edit=True,
    )
    from .model import project_points_from_memories

    project_points_from_memories(conn)
    return record


def correct_memory(
    conn,
    *,
    target_id: str | None = None,
    replacement: str | None = None,
    revoke: bool = False,
    correction: str | None = None,
    root: Path | None = None,
) -> dict[str, Any]:
    target = None
    if target_id:
        target = conn.execute("SELECT * FROM memories WHERE id=?", (target_id,)).fetchone()
        if target is None:
            target = conn.execute("SELECT * FROM points WHERE id=?", (target_id,)).fetchone()
    if target is None and correction:
        hits = memory.search_memories(conn, correction, top_k=1, include_superseded=False)
        if hits:
            target = conn.execute("SELECT * FROM memories WHERE id=?", (hits[0]["id"],)).fetchone()
    if target is None:
        return {"ok": False, "reason": "no matching memory", "applied": []}
    now = isoformat(utcnow())
    if revoke:
        conn.execute(
            "UPDATE memories SET status='revoked', is_latest=0, valid_until=? WHERE id=?",
            (now, target["id"]),
        )
        conn.execute(
            "UPDATE points SET status='revoked', is_latest=0, valid_until=?, edit_refusal='withdrawn' WHERE id=?",
            (now, target["id"]),
        )
        return {"ok": True, "reason": "revoked", "applied": [target["id"]], "id": target["id"]}
    text = (replacement or correction or "").strip()
    if not text:
        return {"ok": False, "reason": "replacement required", "applied": []}
    file_name = target["file_name"] if "file_name" in target.keys() else "user-profile.md"
    successor = memory.write_memory(
        conn,
        content=text,
        file_name=file_name,
        tags=["source:owner-edit", "authored"],
        occurred_at=now,
        source="owner-edit",
        layer="fact",
        supersedes=target["id"] if "file_name" in target.keys() else None,
        confidence=0.98,
        root=root,
    )
    from .model import project_points_from_memories, supersede_point

    if conn.execute("SELECT id FROM points WHERE id=?", (target["id"],)).fetchone():
        supersede_point(conn, target["id"], successor)
    else:
        project_points_from_memories(conn)
    return {"ok": True, "reason": "superseded", "applied": [target["id"], successor["id"]], "id": successor["id"]}
