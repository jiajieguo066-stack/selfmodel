"""State formation: capture → timeline → session → writer."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from . import db, session, timeline, writer
from .config import load


def form_pending_state(root: Path | None = None) -> dict[str, Any]:
    cfg = load(root)
    with db.cursor(cfg.root) as conn:
        blocks = timeline.produce_blocks(conn, cfg)
        session_ids = session.cut_sessions(conn, cfg)
        reduced = writer.reduce_pending(conn, cfg, cfg.root)
    return {
        "timeline_blocks_created": blocks,
        "sessions": session_ids,
        "reduced": reduced,
    }
