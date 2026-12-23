"""Durable Markdown memory files and SQLite memory entries."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from . import db, ids, paths
from .timeutil import isoformat, utcnow

SCHEMA_DOC = {
    "files": {
        "event-YYYY-MM-DD.md": "Session-level activity log for one UTC day.",
        "user-profile.md": "Owner identity and durable profile facts.",
        "user-preferences.md": "Habits, preferences, and working style.",
        "project-*.md": "Project-scoped facts.",
        "person-*.md": "Collaborator facts that stay outside owner behavior volumes.",
        "topic-*.md": "Topic or tool facts.",
    },
    "entry": "Each memory is an evidence-linked Markdown section with id, tags, and receipt.",
    "corrections": "Owner edits append a successor and keep the prior entry as history.",
}


def memory_path(file_name: str, root: Path | None = None) -> Path:
    safe = Path(file_name).name
    return paths.memory_dir(root) / safe


def append_markdown(file_name: str, entry: dict[str, Any], root: Path | None = None) -> Path:
    path = memory_path(file_name, root)
    path.parent.mkdir(parents=True, exist_ok=True)
    header = ""
    if not path.exists():
        header = f"# {file_name}\n\n"
    tags = ", ".join(entry.get("tags") or [])
    block = (
        f"## {entry['id']}\n"
        f"- occurred_at: {entry.get('occurred_at') or ''}\n"
        f"- receipt: {entry.get('receipt') or ''}\n"
        f"- tags: {tags}\n"
        f"- status: {entry.get('status') or 'active'}\n\n"
        f"{entry.get('content') or ''}\n\n"
    )
    existing = path.read_text(encoding="utf-8") if path.exists() else ""
    paths.write_private_text(path, existing + header + block, mode=0o600)
    return path


def write_memory(
    conn,
    *,
    content: str,
    file_name: str,
    tags: list[str] | None = None,
    occurred_at: str | None = None,
    session_id: str = "",
    source: str = "derived",
    layer: str = "event",
    supersedes: str | None = None,
    confidence: float = 0.7,
    root: Path | None = None,
    memory_id: str | None = None,
) -> dict[str, Any]:
    now = isoformat(utcnow())
    mid = memory_id or ids.new_id("mem")
    receipt = ids.receipt_for("memory", mid)
    tag_list = tags or []
    if source == "owner-edit" and "source:owner-edit" not in tag_list:
        tag_list = [*tag_list, "source:owner-edit"]
    record = {
        "id": mid,
        "file_name": file_name,
        "content": content.strip(),
        "tags": tag_list,
        "occurred_at": occurred_at or now,
        "created_at": now,
        "valid_from": occurred_at or now,
        "valid_until": None,
        "status": "active",
        "is_latest": 1,
        "supersedes": supersedes,
        "superseded_by": None,
        "confidence": confidence,
        "conflicted": 0,
        "receipt": receipt,
        "source": source,
        "session_id": session_id,
        "layer": layer,
    }
    existing = conn.execute("SELECT * FROM memories WHERE id=?", (mid,)).fetchone()
    if existing:
        item = db.row_to_dict(existing) or {}
        item["tags"] = db.loads(item.get("tags"), [])
        return item
    if supersedes:
        conn.execute(
            """
            UPDATE memories
            SET is_latest=0, status='superseded', superseded_by=?, valid_until=?
            WHERE id=?
            """,
            (mid, now, supersedes),
        )
    conn.execute(
        """
        INSERT INTO memories(
          id, file_name, content, tags, occurred_at, created_at, valid_from, valid_until,
          status, is_latest, supersedes, superseded_by, confidence, conflicted, receipt,
          source, session_id, layer
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            record["id"],
            record["file_name"],
            record["content"],
            db.dumps(record["tags"]),
            record["occurred_at"],
            record["created_at"],
            record["valid_from"],
            record["valid_until"],
            record["status"],
            record["is_latest"],
            record["supersedes"],
            record["superseded_by"],
            record["confidence"],
            record["conflicted"],
            record["receipt"],
            record["source"],
            record["session_id"],
            record["layer"],
        ),
    )
    db.upsert_fts_memory(conn, mid, file_name, record["content"], " ".join(tag_list))
    conn.execute(
        """
        INSERT OR REPLACE INTO receipts(receipt, source_kind, source_id, path, created_at, payload)
        VALUES (?, 'memory', ?, ?, ?, ?)
        """,
        (receipt, mid, file_name, now, db.dumps({"content": record["content"][:240]})),
    )
    append_markdown(file_name, record, root)
    return record


def list_memories(conn, *, include_superseded: bool = False) -> list[dict[str, Any]]:
    sql = "SELECT file_name, COUNT(*) AS entries FROM memories"
    if not include_superseded:
        sql += " WHERE is_latest=1 AND status='active'"
    sql += " GROUP BY file_name ORDER BY file_name"
    files = []
    for row in conn.execute(sql):
        files.append(
            {
                "path": row["file_name"],
                "entries": row["entries"],
                "description": SCHEMA_DOC["files"].get(
                    row["file_name"],
                    "Durable memory file.",
                ),
            }
        )
    return files


def read_memory(
    conn,
    path: str,
    *,
    since: str | None = None,
    until: str | None = None,
    tags: list[str] | None = None,
    tail_n: int | None = None,
) -> dict[str, Any]:
    rows = conn.execute(
        "SELECT * FROM memories WHERE file_name=? ORDER BY occurred_at ASC, created_at ASC",
        (Path(path).name,),
    ).fetchall()
    entries = []
    for row in rows:
        item = db.row_to_dict(row) or {}
        item["tags"] = db.loads(item.get("tags"), [])
        if since and (item.get("occurred_at") or "") < since:
            continue
        if until and (item.get("occurred_at") or "") > until:
            continue
        if tags and not set(tags) & set(item["tags"]):
            continue
        entries.append(item)
    if tail_n:
        entries = entries[-tail_n:]
    return {"path": Path(path).name, "entries": entries}


def search_memories(
    conn,
    query: str,
    *,
    top_k: int = 8,
    include_superseded: bool = False,
    since: str | None = None,
    until: str | None = None,
) -> list[dict[str, Any]]:
    match = db.fts_query(query)
    sql = """
      SELECT m.*, bm25(memories_fts) AS rank
      FROM memories_fts
      JOIN memories m ON m.id = memories_fts.memory_id
      WHERE memories_fts MATCH ?
    """
    params: list[Any] = [match]
    if not include_superseded:
        sql += " AND m.is_latest=1 AND m.status='active'"
    if since:
        sql += " AND m.occurred_at >= ?"
        params.append(since)
    if until:
        sql += " AND m.occurred_at <= ?"
        params.append(until)
    sql += " ORDER BY rank LIMIT ?"
    params.append(top_k)
    try:
        rows = conn.execute(sql, params).fetchall()
    except Exception:
        like = f"%{query}%"
        rows = conn.execute(
            "SELECT *, 0 AS rank FROM memories WHERE content LIKE ? ORDER BY occurred_at DESC LIMIT ?",
            (like, top_k),
        ).fetchall()
    results = []
    for row in rows:
        item = db.row_to_dict(row) or {}
        item["tags"] = db.loads(item.get("tags"), [])
        results.append(item)
    if len(results) < top_k:
        # Blend optional local hash embeddings when present.
        extra = dense_rerank(conn, query, exclude={item["id"] for item in results}, limit=top_k - len(results))
        results.extend(extra)
    return results[:top_k]


def dense_rerank(conn, query: str, *, exclude: set[str], limit: int) -> list[dict[str, Any]]:
    if limit <= 0:
        return []
    rows = conn.execute("SELECT object_id, vector FROM embeddings WHERE kind='memory'").fetchall()
    if not rows:
        return []
    qvec = hash_embed(query)
    scored = []
    for row in rows:
        if row["object_id"] in exclude:
            continue
        vec = db.loads(row["vector"], [])
        scored.append((cosine(qvec, vec), row["object_id"]))
    scored.sort(reverse=True)
    out = []
    for score, memory_id in scored[:limit]:
        if score <= 0:
            continue
        mem = conn.execute("SELECT * FROM memories WHERE id=?", (memory_id,)).fetchone()
        if not mem:
            continue
        item = db.row_to_dict(mem) or {}
        item["tags"] = db.loads(item.get("tags"), [])
        item["dense_score"] = score
        out.append(item)
    return out


def hash_embed(text: str, dims: int = 64) -> list[float]:
    vec = [0.0] * dims
    tokens = [tok for tok in "".join(ch.lower() if ch.isalnum() else " " for ch in text).split() if tok]
    for tok in tokens:
        vec[hash(tok) % dims] += 1.0
    norm = sum(v * v for v in vec) ** 0.5 or 1.0
    return [v / norm for v in vec]


def cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    return sum(x * y for x, y in zip(a, b, strict=False))


def backfill_embeddings(conn) -> int:
    from .timeutil import isoformat, utcnow

    now = isoformat(utcnow())
    count = 0
    for row in conn.execute("SELECT id, content FROM memories WHERE is_latest=1"):
        conn.execute(
            """
            INSERT INTO embeddings(object_id, kind, vector, model, updated_at)
            VALUES (?, 'memory', ?, 'local-hash', ?)
            ON CONFLICT(object_id) DO UPDATE SET vector=excluded.vector, updated_at=excluded.updated_at
            """,
            (row["id"], db.dumps(hash_embed(row["content"])), now),
        )
        count += 1
    return count
