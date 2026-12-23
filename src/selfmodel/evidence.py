"""Progressive evidence resolver for receipts and model objects."""

from __future__ import annotations

from typing import Any

from . import db
from .timeutil import parse_iso


def _label_for_point(row) -> str:
    content = (row["content"] or "").strip().splitlines()[0]
    return content[:80] or row["id"]


def resolve_evidence(conn, reference: str, *, as_of: str | None = None) -> dict[str, Any]:
    ref = (reference or "").strip()
    cutoff = parse_iso(as_of) if as_of else None
    if not ref:
        return _missing(ref, "empty reference")

    receipt = conn.execute("SELECT * FROM receipts WHERE receipt=?", (ref,)).fetchone()
    if receipt:
        nested = resolve_evidence(conn, receipt["source_id"], as_of=as_of)
        nested["receipt"] = ref
        nested["reference"] = ref
        if nested.get("status") != "missing":
            nested["label"] = nested.get("label") or receipt["source_kind"]
        return nested

    point = conn.execute("SELECT * FROM points WHERE id=?", (ref,)).fetchone()
    if point:
        return _resolve_point(conn, point, cutoff)

    memory = conn.execute("SELECT * FROM memories WHERE id=?", (ref,)).fetchone()
    if memory:
        return _resolve_memory(conn, memory, cutoff)

    line = conn.execute("SELECT * FROM lines WHERE id=?", (ref,)).fetchone()
    if line:
        return _resolve_line(conn, line, cutoff)

    for table, kind in (("faces", "face"), ("volumes", "volume"), ("roots", "root")):
        row = conn.execute(f"SELECT * FROM {table} WHERE id=?", (ref,)).fetchone()
        if row:
            return _resolve_schema(conn, row, kind, cutoff)

    capture = conn.execute("SELECT * FROM captures WHERE id=? OR file_stem=?", (ref, ref)).fetchone()
    if capture:
        return _resolve_capture(conn, capture, cutoff)

    return _missing(ref, "unknown reference")


def _missing(reference: str, reason: str) -> dict[str, Any]:
    return {
        "status": "missing",
        "label": "Evidence unavailable",
        "reference": reference,
        "reason": reason,
        "sources": [],
        "context": [],
        "history": [],
    }


def _within_cutoff(stamp: str | None, cutoff) -> bool:
    if cutoff is None or not stamp:
        return True
    parsed = parse_iso(stamp)
    if parsed is None:
        return True
    return parsed <= cutoff


def _nearby_captures(conn, occurred_at: str | None, cutoff) -> list[dict[str, Any]]:
    if not occurred_at:
        rows = conn.execute("SELECT * FROM captures ORDER BY occurred_at DESC LIMIT 3").fetchall()
    else:
        rows = conn.execute(
            """
            SELECT * FROM captures
            WHERE occurred_at BETWEEN datetime(?, '-30 minutes') AND datetime(?, '+30 minutes')
            ORDER BY occurred_at ASC LIMIT 6
            """,
            (occurred_at, occurred_at),
        ).fetchall()
        if not rows:
            rows = conn.execute(
                "SELECT * FROM captures ORDER BY abs(julianday(occurred_at) - julianday(?)) ASC LIMIT 3",
                (occurred_at,),
            ).fetchall()
    context = []
    for row in rows:
        if not _within_cutoff(row["occurred_at"], cutoff):
            continue
        context.append(
            {
                "label": row["title"] or row["source_app"] or "capture",
                "reference": row["id"],
                "kind": "capture",
                "occurred_at": row["occurred_at"],
                "note": "Nearby capture; not direct proof.",
            }
        )
    return context


def _resolve_point(conn, point, cutoff) -> dict[str, Any]:
    history = []
    if point["supersedes"]:
        pred = conn.execute("SELECT * FROM points WHERE id=?", (point["supersedes"],)).fetchone()
        if pred and _within_cutoff(pred["valid_from"] or pred["created_at"], cutoff):
            history.append(
                {
                    "label": _label_for_point(pred),
                    "reference": pred["id"],
                    "relation": "supersedes",
                }
            )
    if point["superseded_by"]:
        succ = conn.execute("SELECT * FROM points WHERE id=?", (point["superseded_by"],)).fetchone()
        if succ and _within_cutoff(succ["valid_from"] or succ["created_at"], cutoff):
            history.append(
                {
                    "label": _label_for_point(succ),
                    "reference": succ["id"],
                    "relation": "superseded_by",
                }
            )
    sources = [
        {
            "label": "Memory receipt",
            "reference": point["receipt"],
            "kind": "receipt",
        }
    ]
    memory = conn.execute("SELECT * FROM memories WHERE id=?", (point["id"],)).fetchone()
    if memory:
        sources.append(
            {
                "label": memory["file_name"],
                "reference": memory["id"],
                "kind": "memory",
            }
        )
        if memory["session_id"]:
            sources.append(
                {
                    "label": "Session",
                    "reference": memory["session_id"],
                    "kind": "session",
                }
            )
            caps = conn.execute(
                "SELECT * FROM captures WHERE session_id=? ORDER BY occurred_at ASC LIMIT 5",
                (memory["session_id"],),
            ).fetchall()
            for cap in caps:
                if _within_cutoff(cap["occurred_at"], cutoff):
                    sources.append(
                        {
                            "label": cap["title"] or cap["id"],
                            "reference": cap["id"],
                            "kind": "capture",
                        }
                    )
    return {
        "status": "ok",
        "kind": "point",
        "label": _label_for_point(point),
        "reference": point["id"],
        "content": point["content"],
        "sources": sources,
        "context": _nearby_captures(conn, point["occurred_at"], cutoff),
        "history": history,
        "receipt": point["receipt"],
    }


def _resolve_memory(conn, memory, cutoff) -> dict[str, Any]:
    return {
        "status": "ok",
        "kind": "memory",
        "label": (memory["content"] or "")[:80],
        "reference": memory["id"],
        "content": memory["content"],
        "sources": [{"label": "Receipt", "reference": memory["receipt"], "kind": "receipt"}],
        "context": _nearby_captures(conn, memory["occurred_at"], cutoff),
        "history": [],
        "receipt": memory["receipt"],
        "path": memory["file_name"],
    }


def _resolve_line(conn, line, cutoff) -> dict[str, Any]:
    sources = []
    if line["source_receipt"]:
        sources.append({"label": "Source receipt", "reference": line["source_receipt"], "kind": "receipt"})
    sources.append({"label": str(line["source"]), "reference": line["source"], "kind": "endpoint"})
    sources.append({"label": str(line["target"]), "reference": line["target"], "kind": "endpoint"})
    return {
        "status": "ok",
        "kind": "line",
        "label": line["label"] or line["predicate"] or line["kind"],
        "reference": line["id"],
        "sources": sources,
        "context": [],
        "history": [],
        "source_kind": line["source_kind"],
        "source_id": line["source_id"],
        "source_receipt": line["source_receipt"],
    }


def _resolve_schema(conn, row, kind: str, cutoff) -> dict[str, Any]:
    members = db.loads(row["members"], [])
    sources = []
    for member in members[:20]:
        sources.append({"label": str(member), "reference": str(member), "kind": "member"})
    for receipt in db.loads(row["source_receipts"], [])[:20]:
        sources.append({"label": "Member receipt", "reference": receipt, "kind": "receipt"})
    return {
        "status": "ok",
        "kind": kind,
        "label": (row["signature"] or "")[:80],
        "reference": row["id"],
        "content": row["signature"],
        "sources": sources,
        "context": [],
        "history": [],
    }


def _resolve_capture(conn, capture, cutoff) -> dict[str, Any]:
    if not _within_cutoff(capture["occurred_at"], cutoff):
        return _missing(capture["id"], "after as_of cutoff")
    return {
        "status": "ok",
        "kind": "capture",
        "label": capture["title"] or capture["source_app"],
        "reference": capture["id"],
        "content": capture["text"],
        "sources": [
            {
                "label": capture["source_path"] or capture["file_stem"],
                "reference": ids_receipt(capture["id"]),
                "kind": "receipt",
            }
        ],
        "context": [],
        "history": [],
        "occurred_at": capture["occurred_at"],
    }


def ids_receipt(capture_id: str) -> str:
    from .ids import receipt_for

    return receipt_for("capture", capture_id)


def read_receipt(conn, entry_id: str) -> dict[str, Any]:
    resolved = resolve_evidence(conn, entry_id)
    memory = conn.execute("SELECT * FROM memories WHERE id=?", (entry_id,)).fetchone()
    if memory:
        resolved["superseded"] = not bool(memory["is_latest"])
        resolved["nearby_captures"] = resolved.get("context") or []
    return resolved
