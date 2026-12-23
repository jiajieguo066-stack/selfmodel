"""Group captures into wall-clock one-minute timeline blocks."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

from . import db, ids
from .config import Config, load
from .timeutil import floor_minute, isoformat, parse_iso, utcnow


def _block_id(start: str, end: str) -> str:
    return ids.stable_id("tl", start, end)


def produce_blocks(conn, config: Config | None = None) -> int:
    cfg = config or load()
    window = timedelta(minutes=cfg.timeline.window_minutes)
    rows = conn.execute("SELECT * FROM captures ORDER BY occurred_at ASC").fetchall()
    if not rows:
        return 0
    grouped: dict[tuple[str, str], list[Any]] = {}
    for row in rows:
        occurred = parse_iso(row["occurred_at"]) or utcnow()
        start = floor_minute(occurred)
        # Align imported documents that share a timestamp into the same minute,
        # but keep authored evidence verbatim.
        end = start + window
        key = (isoformat(start), isoformat(end))
        grouped.setdefault(key, []).append(row)
    created = 0
    now = isoformat(utcnow())
    for (start, end), items in grouped.items():
        existing = conn.execute(
            "SELECT id FROM timeline_blocks WHERE start_time = ? AND end_time = ?",
            (start, end),
        ).fetchone()
        entries = []
        apps: list[str] = []
        capture_ids: list[str] = []
        surfaces: list[str] = []
        for item in items:
            title = item["title"] or item["source_app"]
            text = (item["text"] or "").strip()
            authored = text if len(text) <= 4000 else text[:4000]
            entry = f"[{item['source_app']}] {title}: {authored}".strip()
            entries.append(entry)
            if item["source_app"] and item["source_app"] not in apps:
                apps.append(item["source_app"])
            capture_ids.append(item["id"])
            if title:
                surfaces.append(title)
        payload = (
            db.dumps(entries),
            db.dumps(apps),
            db.dumps(capture_ids),
            len(capture_ids),
            surfaces[0] if surfaces else "",
            "imported" if any(item["imported"] for item in items) else "heuristic",
        )
        if existing:
            conn.execute(
                """
                UPDATE timeline_blocks
                SET entries=?, apps_used=?, capture_ids=?, capture_count=?,
                    attention_surface=?, normalization_status=?
                WHERE id=?
                """,
                (*payload, existing["id"]),
            )
            continue
        conn.execute(
            """
            INSERT INTO timeline_blocks(
              id, start_time, end_time, entries, apps_used, capture_ids, capture_count,
              attention_surface, normalization_status, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (_block_id(start, end), start, end, *payload, now),
        )
        created += 1
    return created


def list_blocks(conn, *, limit: int = 50) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM timeline_blocks ORDER BY start_time DESC LIMIT ?",
        (limit,),
    ).fetchall()
    result = []
    for row in rows:
        item = db.row_to_dict(row) or {}
        item["entries"] = db.loads(item.get("entries"), [])
        item["apps_used"] = db.loads(item.get("apps_used"), [])
        item["capture_ids"] = db.loads(item.get("capture_ids"), [])
        result.append(item)
    return result


def attention_trajectory(conn, *, hours: int = 24) -> dict[str, Any]:
    rows = conn.execute(
        "SELECT start_time, end_time, attention_surface, apps_used FROM timeline_blocks ORDER BY start_time ASC"
    ).fetchall()
    trajectory = []
    dwell: dict[str, float] = {}
    for row in rows:
        surface = row["attention_surface"] or (db.loads(row["apps_used"], ["unknown"]) or ["unknown"])[0]
        start = parse_iso(row["start_time"])
        end = parse_iso(row["end_time"])
        minutes = 1.0
        if start and end:
            minutes = max((end - start).total_seconds() / 60.0, 1.0)
        dwell[surface] = dwell.get(surface, 0.0) + minutes
        trajectory.append(
            {
                "surface": surface,
                "start": row["start_time"],
                "end": row["end_time"],
                "dwell_minutes": minutes,
            }
        )
    by_dwell = [
        {"surface": name, "dwell_minutes": minutes}
        for name, minutes in sorted(dwell.items(), key=lambda item: (-item[1], item[0]))
    ]
    return {"hours": hours, "by_dwell": by_dwell[:20], "trajectory": trajectory[-100:]}
