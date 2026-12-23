"""Candidate ledger: machine-derived entities need distinct-session support."""

from __future__ import annotations

from typing import Any

from . import db, ids
from .timeutil import isoformat, utcnow

PROMOTION_SESSIONS = 2


def observe_candidate(
    conn,
    *,
    kind: str,
    identity: str,
    content: str,
    session_id: str,
    receipt: str,
    owner_edit: bool = False,
) -> dict[str, Any]:
    canonical = f"{kind}:{identity.casefold().strip()}"
    row = conn.execute("SELECT * FROM candidates WHERE canonical=?", (canonical,)).fetchone()
    now = isoformat(utcnow())
    if row is None:
        cid = ids.stable_id("cand", canonical)
        conn.execute(
            """
            INSERT INTO candidates(id, canonical, kind, content, identity, status, created_at)
            VALUES (?, ?, ?, ?, ?, 'pending', ?)
            """,
            (cid, canonical, kind, content, identity, now),
        )
    else:
        cid = row["id"]
    if session_id:
        conn.execute(
            """
            INSERT OR IGNORE INTO candidate_votes(candidate_id, session_id, receipt, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (cid, session_id, receipt, now),
        )
    votes = conn.execute(
        "SELECT COUNT(*) AS n FROM candidate_votes WHERE candidate_id=?",
        (cid,),
    ).fetchone()["n"]
    promote = owner_edit or votes >= PROMOTION_SESSIONS
    status = "promoted" if promote else "pending"
    conn.execute("UPDATE candidates SET status=?, content=? WHERE id=?", (status, content, cid))
    stored = db.row_to_dict(conn.execute("SELECT * FROM candidates WHERE id=?", (cid,)).fetchone()) or {}
    stored["votes"] = votes
    stored["promote"] = promote
    return stored
