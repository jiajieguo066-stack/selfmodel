"""Capture normalization, buffer persistence, and ingest."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from . import db, ids, paths
from .timeutil import isoformat, parse_iso, utcnow

ALLOWED_SENSITIVITY = {"public", "normal", "private", "secret"}
MAX_TEXT = 200_000


class IngestError(ValueError):
    """Invalid observation payload."""


def normalize_observation(payload: dict[str, Any], *, imported: bool = False) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise IngestError("observation must be an object")
    text = str(payload.get("text") or "")
    title = str(payload.get("title") or "")
    if not text.strip() and not title.strip():
        raise IngestError("observation requires title or text")
    if len(text) > MAX_TEXT:
        raise IngestError("observation text exceeds 200000 characters")
    occurred = parse_iso(str(payload.get("occurred_at") or "")) or utcnow()
    sensitivity = str(payload.get("sensitivity") or "normal").strip().lower() or "normal"
    if sensitivity not in ALLOWED_SENSITIVITY:
        raise IngestError("sensitivity must be public, normal, private, or secret")
    metadata = payload.get("metadata") or {}
    if not isinstance(metadata, dict):
        raise IngestError("metadata must be an object")
    capture_id = str(payload.get("id") or ids.new_id("cap"))
    file_stem = str(payload.get("file_stem") or capture_id.replace(":", "-"))
    record = {
        "id": capture_id,
        "occurred_at": isoformat(occurred),
        "received_at": isoformat(utcnow()),
        "device": str(payload.get("device") or "local"),
        "source_app": str(payload.get("source_app") or "unknown"),
        "event_kind": str(payload.get("event_kind") or "observation"),
        "title": title.strip(),
        "text": text,
        "sensitivity": sensitivity,
        "metadata": metadata,
        "source_path": str(payload.get("source_path") or ""),
        "content_hash": str(payload.get("content_hash") or ids.sha256_text(title + "\n" + text)),
        "file_stem": file_stem,
        "session_id": str(payload.get("session_id") or ""),
        "imported": 1 if imported or payload.get("imported") else 0,
    }
    return record


def write_buffer(record: dict[str, Any], root: Path | None = None) -> Path:
    target_root = paths.ensure_root(root)
    path = paths.capture_buffer_dir(target_root) / f"{record['file_stem']}.json"
    paths.write_private_text(path, json.dumps(record, ensure_ascii=False, indent=2) + "\n")
    return path


def persist_capture(conn, record: dict[str, Any], root: Path | None = None) -> dict[str, Any]:
    write_buffer(record, root)
    conn.execute(
        """
        INSERT INTO captures(
          id, occurred_at, received_at, device, source_app, event_kind, title, text,
          sensitivity, metadata, source_path, content_hash, file_stem, session_id, imported
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET
          occurred_at=excluded.occurred_at,
          title=excluded.title,
          text=excluded.text,
          metadata=excluded.metadata,
          content_hash=excluded.content_hash,
          session_id=excluded.session_id
        """,
        (
            record["id"],
            record["occurred_at"],
            record["received_at"],
            record["device"],
            record["source_app"],
            record["event_kind"],
            record["title"],
            record["text"],
            record["sensitivity"],
            db.dumps(record["metadata"]),
            record["source_path"],
            record["content_hash"],
            record["file_stem"],
            record["session_id"],
            record["imported"],
        ),
    )
    db.upsert_fts_capture(conn, record["id"], record["title"], record["text"], record["source_app"])
    receipt = ids.receipt_for("capture", record["id"])
    conn.execute(
        """
        INSERT OR REPLACE INTO receipts(receipt, source_kind, source_id, path, created_at, payload)
        VALUES (?, 'capture', ?, ?, ?, ?)
        """,
        (
            receipt,
            record["id"],
            record.get("source_path") or record["file_stem"],
            record["received_at"],
            db.dumps({"title": record["title"], "occurred_at": record["occurred_at"]}),
        ),
    )
    record = dict(record)
    record["receipt"] = receipt
    return record


def ingest_observation(payload: dict[str, Any], root: Path | None = None) -> dict[str, Any]:
    record = normalize_observation(payload, imported=False)
    with db.cursor(root) as conn:
        stored = persist_capture(conn, record, root)
    from .pipeline import form_pending_state

    form_pending_state(root)
    return stored


def list_captures(conn, *, limit: int = 50) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM captures ORDER BY occurred_at DESC LIMIT ?",
        (limit,),
    ).fetchall()
    return db.rows_to_dicts(rows)


def search_captures(
    conn,
    query: str,
    *,
    since: str | None = None,
    until: str | None = None,
    app_name: str | None = None,
    limit: int = 10,
) -> list[dict[str, Any]]:
    match = db.fts_query(query)
    sql = """
      SELECT c.*, bm25(captures_fts) AS rank
      FROM captures_fts
      JOIN captures c ON c.id = captures_fts.capture_id
      WHERE captures_fts MATCH ?
    """
    params: list[Any] = [match]
    if since:
        sql += " AND c.occurred_at >= ?"
        params.append(since)
    if until:
        sql += " AND c.occurred_at <= ?"
        params.append(until)
    if app_name:
        sql += " AND lower(c.source_app) LIKE ?"
        params.append(f"%{app_name.lower()}%")
    sql += " ORDER BY rank LIMIT ?"
    params.append(limit)
    try:
        rows = conn.execute(sql, params).fetchall()
    except Exception:
        rows = conn.execute(
            """
            SELECT * FROM captures
            WHERE (title LIKE ? OR text LIKE ?)
            ORDER BY occurred_at DESC LIMIT ?
            """,
            (f"%{query}%", f"%{query}%", limit),
        ).fetchall()
    results = []
    for row in rows:
        item = db.row_to_dict(row) or {}
        snippet = (item.get("text") or "")[:240]
        item["snippet"] = snippet
        results.append(item)
    return results


def index_health(conn, root: Path | None = None) -> dict[str, Any]:
    buffer_dir = paths.capture_buffer_dir(root)
    buffer_count = len(list(buffer_dir.glob("*.json"))) if buffer_dir.exists() else 0
    capture_count = conn.execute("SELECT COUNT(*) AS n FROM captures").fetchone()["n"]
    fts_count = conn.execute("SELECT COUNT(*) AS n FROM captures_fts").fetchone()["n"]
    backlog = max(0, buffer_count - capture_count)
    status = "ok"
    note = ""
    if fts_count < capture_count:
        status = "degraded"
        note = "capture FTS index is behind the capture table"
    elif backlog:
        status = "degraded"
        note = "unindexed capture-buffer files remain"
    return {
        "status": status,
        "index": "captures_fts",
        "capture_state": capture_count,
        "index_backlog": backlog + max(0, capture_count - fts_count),
        "note": note,
    }
