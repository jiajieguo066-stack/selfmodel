"""Deterministic session cutting over ordered captures."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from . import db, ids
from .config import Config, load
from .timeutil import isoformat, parse_iso, utcnow


def cut_sessions(conn, config: Config | None = None) -> list[str]:
    cfg = config or load()
    gap = timedelta(minutes=cfg.session.gap_minutes)
    soft = timedelta(minutes=cfg.session.soft_cut_minutes)
    max_dur = timedelta(hours=cfg.session.max_session_hours)
    captures = conn.execute("SELECT * FROM captures ORDER BY occurred_at ASC, id ASC").fetchall()
    if not captures:
        return []

    sessions: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None

    def close_current(end_time: str) -> None:
        nonlocal current
        if current is None:
            return
        current["end_time"] = end_time
        current["status"] = "ended"
        sessions.append(current)
        current = None

    for row in captures:
        occurred = parse_iso(row["occurred_at"]) or utcnow()
        stamp = isoformat(occurred)
        app = row["source_app"] or "unknown"
        if current is None:
            current = {
                "id": ids.stable_id("ses", stamp, row["id"]),
                "start_time": stamp,
                "end_time": stamp,
                "status": "active",
                "apps": [app],
                "capture_ids": [row["id"]],
                "last_app": app,
                "last_app_since": occurred,
                "last_time": occurred,
            }
            continue
        last_time = current["last_time"]
        start_time = parse_iso(current["start_time"]) or occurred
        idle = occurred - last_time >= gap
        too_long = occurred - start_time >= max_dur
        unrelated = app != current["last_app"] and (occurred - current["last_app_since"]) >= soft
        recent_apps = {item for item in current["apps"][-4:]}
        multi_app = len(recent_apps) >= 2
        if idle or too_long or (unrelated and not multi_app):
            close_current(isoformat(last_time))
            current = {
                "id": ids.stable_id("ses", stamp, row["id"]),
                "start_time": stamp,
                "end_time": stamp,
                "status": "active",
                "apps": [app],
                "capture_ids": [row["id"]],
                "last_app": app,
                "last_app_since": occurred,
                "last_time": occurred,
            }
            continue
        current["capture_ids"].append(row["id"])
        if app not in current["apps"]:
            current["apps"].append(app)
        if app != current["last_app"]:
            current["last_app"] = app
            current["last_app_since"] = occurred
        current["last_time"] = occurred
        current["end_time"] = stamp

    if current is not None:
        close_current(isoformat(current["last_time"]))

    session_ids: list[str] = []
    for item in sessions:
        existing = conn.execute("SELECT id, modeled_at FROM sessions WHERE id = ?", (item["id"],)).fetchone()
        conn.execute(
            """
            INSERT INTO sessions(id, start_time, end_time, status, apps_used, capture_ids, flush_end, modeled_at)
            VALUES (?, ?, ?, 'ended', ?, ?, ?, NULL)
            ON CONFLICT(id) DO UPDATE SET
              end_time=excluded.end_time,
              apps_used=excluded.apps_used,
              capture_ids=excluded.capture_ids,
              status=CASE WHEN sessions.modeled_at IS NULL THEN 'ended' ELSE sessions.status END
            """,
            (
                item["id"],
                item["start_time"],
                item["end_time"],
                db.dumps(item["apps"]),
                db.dumps(item["capture_ids"]),
                item["end_time"],
            ),
        )
        for capture_id in item["capture_ids"]:
            conn.execute("UPDATE captures SET session_id = ? WHERE id = ?", (item["id"], capture_id))
        session_ids.append(item["id"])
        _ = existing
    return session_ids


def list_sessions(conn) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM sessions ORDER BY start_time ASC").fetchall()
    result = []
    for row in rows:
        item = db.row_to_dict(row) or {}
        item["apps_used"] = db.loads(item.get("apps_used"), [])
        item["capture_ids"] = db.loads(item.get("capture_ids"), [])
        result.append(item)
    return result
