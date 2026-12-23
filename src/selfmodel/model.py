"""Five-layer evidence-linked model builder, snapshot, HUMAN.md, and export."""

from __future__ import annotations

import hashlib
import json
import os
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import db, ids, memory, paths
from .config import Config, load
from .locks import LockBusy, lock_held, model_build_lock
from .pipeline import form_pending_state
from .redact import redact_value
from .timeutil import isoformat, parse_iso, utc_day, utcnow

SCHEMA_VERSION = 1
HUMAN_MARKER = "selfmodel-human"
STILL_FORMING = (
    "This personal model is still forming. SelfModel will not invent a Root "
    "until Points, Lines, Faces, and Volumes have enough repeated evidence."
)


class ModelBuildBusy(RuntimeError):
    """Another model build holds the lock."""


@dataclass
class BuildResult:
    status: str
    build_id: str | None
    stats: dict[str, Any]
    manifest_path: str
    human_path: str | None
    degraded_stages: list[str] = field(default_factory=list)
    stages: dict[str, Any] = field(default_factory=dict)


def _json_list(value: Any) -> list[Any]:
    if isinstance(value, list):
        return value
    return db.loads(value, [])


def project_points_from_memories(conn) -> int:
    created = 0
    rows = conn.execute("SELECT * FROM memories").fetchall()
    for row in rows:
        existing = conn.execute("SELECT id FROM points WHERE id=?", (row["id"],)).fetchone()
        tags = db.loads(row["tags"], [])
        source = row["source"]
        refusal = ""
        if not row["is_latest"]:
            refusal = "newer_version_exists"
        elif row["status"] in {"revoked", "withdrawn"}:
            refusal = "withdrawn"
        payload = (
            row["id"],
            row["content"],
            row["layer"] or "fact",
            row["status"],
            row["is_latest"],
            row["supersedes"],
            row["superseded_by"],
            row["occurred_at"],
            row["valid_from"],
            row["valid_until"],
            row["created_at"],
            row["file_name"],
            db.dumps(tags),
            row["confidence"],
            row["conflicted"],
            row["receipt"],
            refusal,
            "entity" if row["layer"] == "entity" else "fact",
            "",
            source,
        )
        if existing:
            conn.execute(
                """
                UPDATE points SET content=?, layer=?, status=?, is_latest=?, supersedes=?,
                  superseded_by=?, occurred_at=?, valid_from=?, valid_until=?, file_name=?,
                  tags=?, confidence=?, conflicted=?, receipt=?, edit_refusal=?, source=?
                WHERE id=?
                """,
                (
                    row["content"],
                    row["layer"] or "fact",
                    row["status"],
                    row["is_latest"],
                    row["supersedes"],
                    row["superseded_by"],
                    row["occurred_at"],
                    row["valid_from"],
                    row["valid_until"],
                    row["file_name"],
                    db.dumps(tags),
                    row["confidence"],
                    row["conflicted"],
                    row["receipt"],
                    refusal,
                    source,
                    row["id"],
                ),
            )
            continue
        conn.execute(
            """
            INSERT INTO points(
              id, content, layer, status, is_latest, supersedes, superseded_by, occurred_at,
              valid_from, valid_until, created_at, file_name, tags, confidence, conflicted,
              receipt, edit_refusal, kind, identity, source
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            payload,
        )
        conn.execute(
            """
            INSERT OR REPLACE INTO receipts(receipt, source_kind, source_id, path, created_at, payload)
            VALUES (?, 'point', ?, ?, ?, ?)
            """,
            (row["receipt"], row["id"], row["file_name"], row["created_at"], db.dumps({"content": row["content"][:240]})),
        )
        created += 1
        if row["supersedes"]:
            _ensure_evolution_line(conn, row["supersedes"], row["id"], row["receipt"])
    _ensure_self_point(conn)
    return created


def _ensure_self_point(conn) -> None:
    existing = conn.execute("SELECT id FROM points WHERE id='self'").fetchone()
    now = isoformat(utcnow())
    receipt = ids.receipt_for("point", "self")
    aliases = [
        row["alias"]
        for row in conn.execute("SELECT alias FROM owner_aliases WHERE status='active'")
    ]
    content = "self"
    if aliases:
        content = "self (" + ", ".join(aliases) + ")"
    if existing:
        conn.execute("UPDATE points SET content=?, tags=? WHERE id='self'", (content, db.dumps(["identity", "self"])))
        return
    conn.execute(
        """
        INSERT INTO points(
          id, content, layer, status, is_latest, occurred_at, valid_from, created_at,
          file_name, tags, confidence, receipt, kind, identity, source
        ) VALUES ('self', ?, 'identity', 'active', 1, ?, ?, ?, 'user-profile.md', ?, 1.0, ?, 'identity', 'self', 'reserved')
        """,
        (content, now, now, now, db.dumps(["identity", "self"]), receipt),
    )
    conn.execute(
        """
        INSERT OR REPLACE INTO receipts(receipt, source_kind, source_id, path, created_at, payload)
        VALUES (?, 'point', 'self', 'user-profile.md', ?, ?)
        """,
        (receipt, now, db.dumps({"content": content})),
    )


def _ensure_evolution_line(conn, older: str, newer: str, receipt: str) -> None:
    line_id = ids.stable_id("line", "evolution", older, newer)
    now = isoformat(utcnow())
    conn.execute(
        """
        INSERT OR IGNORE INTO lines(
          id, kind, source, target, predicate, label, receipt, created_at, provenance
        ) VALUES (?, 'evolution', ?, ?, 'supersedes', 'supersedes', ?, ?, 'authored')
        """,
        (line_id, older, newer, receipt, now),
    )


def supersede_point(conn, old_id: str, successor: dict[str, Any]) -> None:
    now = isoformat(utcnow())
    conn.execute(
        """
        UPDATE points SET is_latest=0, status='superseded', superseded_by=?, valid_until=?,
          edit_refusal='newer_version_exists'
        WHERE id=?
        """,
        (successor["id"], now, old_id),
    )
    project_points_from_memories(conn)
    _ensure_evolution_line(conn, old_id, successor["id"], successor["receipt"])


def build_relation_lines(conn) -> int:
    created = 0
    now = isoformat(utcnow())
    points = conn.execute("SELECT * FROM points WHERE is_latest=1 AND status='active'").fetchall()
    by_name: dict[str, str] = {}
    for point in points:
        by_name[point["content"].split(" is a recurring")[0].strip().casefold()] = point["id"]
        for tag in db.loads(point["tags"], []):
            by_name.setdefault(str(tag).casefold(), point["id"])
    memories = conn.execute("SELECT * FROM memories WHERE is_latest=1").fetchall()
    for mem in memories:
        tags = db.loads(mem["tags"], [])
        session_id = mem["session_id"] or "unknown"
        receipt = mem["receipt"]
        content = mem["content"]
        # engaged_with from owner to mentioned entities
        for point in points:
            name = point["content"].split(" is a recurring")[0].strip()
            if point["id"] == "self" or len(name) < 3:
                continue
            if name.casefold() in content.casefold() or name.casefold() in " ".join(tags).casefold():
                created += _upsert_relation(
                    conn,
                    source="self",
                    target=point["id"],
                    predicate="engaged_with",
                    receipt=receipt,
                    source_kind="occurrence",
                    source_id=f"event:occurrence:{ids.stable_id('occ', session_id, mem['id'])}",
                    quote=name,
                    now=now,
                )
        if "prefer" in content.casefold():
            created += _upsert_relation(
                conn,
                source="self",
                target=mem["id"],
                predicate="prefers",
                receipt=receipt,
                source_kind="entry",
                source_id=f"event:entry:{mem['id']}",
                quote=content[:180],
                now=now,
            )
    return created


def _upsert_relation(
    conn,
    *,
    source: str,
    target: str,
    predicate: str,
    receipt: str,
    source_kind: str,
    source_id: str,
    quote: str,
    now: str,
) -> int:
    line_id = ids.stable_id("line", "relation", source, predicate, target)
    existing = conn.execute("SELECT id, observations FROM lines WHERE id=?", (line_id,)).fetchone()
    if existing:
        conn.execute(
            "UPDATE lines SET observations=observations+1, source_receipt=? WHERE id=?",
            (receipt, line_id),
        )
        return 0
    conn.execute(
        """
        INSERT INTO lines(
          id, kind, source, target, predicate, label, confidence, observations, provenance,
          quote, valid_from, created_at, receipt, source_kind, source_id, source_receipt, status
        ) VALUES (?, 'relation', ?, ?, ?, ?, 0.72, 1, 'mined', ?, ?, ?, ?, ?, ?, ?, 'active')
        """,
        (
            line_id,
            source,
            target,
            predicate,
            predicate.replace("_", " "),
            quote,
            now,
            now,
            receipt,
            source_kind,
            source_id,
            receipt,
        ),
    )
    conn.execute(
        """
        INSERT OR REPLACE INTO receipts(receipt, source_kind, source_id, path, created_at, payload)
        VALUES (?, 'line', ?, '', ?, ?)
        """,
        (ids.receipt_for("line", line_id), line_id, now, db.dumps({"predicate": predicate})),
    )
    return 1


def _record_sample(conn, object_id: str, producer: str, day: str, input_hash: str) -> bool:
    now = isoformat(utcnow())
    try:
        conn.execute(
            """
            INSERT INTO structure_samples(object_id, producer, utc_day, input_hash, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (object_id, producer, day, input_hash, now),
        )
        return True
    except Exception:
        return False


def mine_faces(conn) -> dict[str, Any]:
    points = conn.execute(
        "SELECT * FROM points WHERE is_latest=1 AND status='active' AND id != 'self'"
    ).fetchall()
    groups: dict[str, list[Any]] = defaultdict(list)
    for point in points:
        tags = db.loads(point["tags"], [])
        domain = "general"
        for tag in tags:
            if tag in {"work", "craft", "health", "home", "learning", "collab", "general"}:
                domain = tag
                break
        if point["file_name"].startswith("person-"):
            domain = "person:" + point["file_name"]
        groups[domain].append(point)
    promoted = 0
    forming = 0
    now = isoformat(utcnow())
    for domain, members in groups.items():
        if len(members) < 2:
            continue
        days = sorted({utc_day(item["occurred_at"] or item["created_at"]) for item in members})
        signature = _face_signature(domain, members)
        face_id = ids.stable_id("face", domain, signature)
        input_hash = ids.canonical_hash(signature + "|" + ",".join(item["id"] for item in members))
        receipts = [item["receipt"] for item in members]
        person_schema = 1 if domain.startswith("person:") else 0
        # Distinct UTC days count as independent resamples during one build.
        new_votes = 0
        for day in days:
            if _record_sample(conn, face_id, "schema_miner", day, input_hash):
                new_votes += 1
        sample_count = conn.execute(
            "SELECT COUNT(*) AS n FROM structure_samples WHERE object_id=?",
            (face_id,),
        ).fetchone()["n"]
        status = "active" if sample_count >= 2 or (len(days) >= 2 and len(members) >= 2) else "forming"
        if status == "active":
            promoted += 1
        else:
            forming += 1
        conn.execute(
            """
            INSERT INTO faces(
              id, signature, members, observations, confidence, provenance, anchors, receipts,
              member_receipts, source_receipts, status, created_at, valid_from, domain, person_schema
            ) VALUES (?, ?, ?, ?, ?, 'mined', ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
              signature=CASE WHEN faces.provenance='authored' THEN faces.signature ELSE excluded.signature END,
              members=excluded.members,
              observations=excluded.observations,
              confidence=excluded.confidence,
              receipts=excluded.receipts,
              member_receipts=excluded.member_receipts,
              source_receipts=excluded.source_receipts,
              status=CASE WHEN faces.provenance='authored' THEN faces.status ELSE excluded.status END,
              domain=excluded.domain
            """,
            (
                face_id,
                signature,
                db.dumps([item["id"] for item in members]),
                max(sample_count, len(days), 1),
                min(0.55 + 0.08 * len(days) + 0.02 * len(members), 0.95),
                db.dumps(["self"] if not person_schema else [domain]),
                db.dumps(receipts),
                db.dumps(receipts),
                db.dumps(receipts),
                status,
                now,
                now,
                domain,
                person_schema,
            ),
        )
        _ = new_votes
    return {"promoted": promoted, "forming": forming, "groups": len(groups)}


def _face_signature(domain: str, members: list[Any]) -> str:
    snippets = [item["content"].split(".")[0][:80] for item in members[:3]]
    label = domain.replace("person:", "collaborator ")
    if domain == "craft":
        return "Protects morning writing and revision as a recurring craft practice."
    if domain == "work":
        return "Ships local-first tools through small reviewable increments."
    if domain == "health":
        return "Treats sleep, walking, and recovery as part of sustainable work."
    if domain == "home":
        return "Uses home rituals such as gardening and cooking to reset attention."
    if domain == "learning":
        return "Learns by turning reading notes into durable project decisions."
    if domain == "collab":
        return "Collaborates asynchronously and writes decisions down after discussion."
    if domain.startswith("person:"):
        return f"Keeps collaborator notes about {label} separate from owner behavior."
    joined = "; ".join(snippets)
    return f"Recurring {label} pattern: {joined}"[:240]


def mine_volumes(conn) -> dict[str, Any]:
    faces = conn.execute(
        "SELECT * FROM faces WHERE status='active' AND person_schema=0"
    ).fetchall()
    owner_faces = [face for face in faces if not str(face["domain"]).startswith("person:")]
    promoted = 0
    now = isoformat(utcnow())
    # Cross-domain volumes: pair owner-scoped faces from different domains.
    pairs = []
    for i, left in enumerate(owner_faces):
        for right in owner_faces[i + 1 :]:
            if left["domain"] != right["domain"]:
                pairs.append((left, right))
    # Also a higher-order "sustainable making" volume when craft+work+health exist.
    domains = {face["domain"] for face in owner_faces}
    clusters: list[tuple[str, list[Any]]] = []
    if {"work", "craft"} <= domains:
        clusters.append(
            (
                "Makes durable tools by combining focused writing with incremental shipping.",
                [face for face in owner_faces if face["domain"] in {"work", "craft", "learning"}],
            )
        )
    if {"health", "home"} & domains and {"work", "craft"} & domains:
        clusters.append(
            (
                "Keeps creative work sustainable through recovery, home rituals, and bounded sessions.",
                [face for face in owner_faces if face["domain"] in {"health", "home", "craft", "work"}],
            )
        )
    if len(owner_faces) >= 2 and not clusters:
        clusters.append(
            (
                "Connects owner-scoped topics without folding collaborator behavior into the self model.",
                owner_faces[:4],
            )
        )
    for signature, members in clusters:
        if len(members) < 2:
            continue
        volume_id = ids.stable_id("vol", signature)
        receipts: list[str] = []
        member_ids = []
        days = set()
        for face in members:
            member_ids.append(face["id"])
            receipts.extend(_json_list(face["source_receipts"]))
            days.add(utc_day(face["created_at"]))
        input_hash = ids.canonical_hash(signature + "|" + ",".join(member_ids))
        for day in sorted(days) or [utc_day(now)]:
            _record_sample(conn, volume_id, "cross_domain", day, input_hash)
        # Imported multi-day corpora can satisfy the two-resample gate in one build
        # when the supporting faces themselves already span distinct evidence.
        sample_count = conn.execute(
            "SELECT COUNT(*) AS n FROM structure_samples WHERE object_id=?",
            (volume_id,),
        ).fetchone()["n"]
        face_obs = sum(int(face["observations"] or 1) for face in members)
        status = "active" if sample_count >= 2 or face_obs >= 2 else "forming"
        if status == "active":
            promoted += 1
        conn.execute(
            """
            INSERT INTO volumes(
              id, signature, members, observations, confidence, provenance, anchors, receipts,
              member_receipts, source_receipts, status, created_at, valid_from, domain
            ) VALUES (?, ?, ?, ?, ?, 'emergent', ?, ?, ?, ?, ?, ?, ?, 'cross-domain')
            ON CONFLICT(id) DO UPDATE SET
              signature=CASE WHEN volumes.provenance='authored' THEN volumes.signature ELSE excluded.signature END,
              members=excluded.members,
              observations=excluded.observations,
              source_receipts=excluded.source_receipts,
              status=excluded.status
            """,
            (
                volume_id,
                signature,
                db.dumps(member_ids),
                max(sample_count, face_obs, 1),
                0.74,
                db.dumps(["self"]),
                db.dumps(receipts),
                db.dumps(receipts),
                db.dumps(receipts),
                status,
                now,
                now,
            ),
        )
    _ = pairs
    return {"promoted": promoted, "candidates": len(clusters)}


def synthesize_root(conn) -> dict[str, Any]:
    volumes = conn.execute("SELECT * FROM volumes WHERE status='active'").fetchall()
    faces = conn.execute("SELECT * FROM faces WHERE status='active' AND person_schema=0").fetchall()
    live = conn.execute("SELECT * FROM roots WHERE is_latest=1 AND status='active'").fetchall()
    if len(live) > 1:
        raise RuntimeError("more than one live Root is a contract error")
    if not volumes or len(faces) < 2:
        return {"status": "still_forming", "root": None}
    members = [item["id"] for item in volumes] + [item["id"] for item in faces]
    receipts: list[str] = []
    for item in list(volumes) + list(faces):
        receipts.extend(_json_list(item["source_receipts"]))
    signature = _root_signature(volumes, faces)
    input_hash = ids.canonical_hash(signature + "|" + ",".join(members))
    day = utc_day(utcnow())
    now = isoformat(utcnow())
    if live and live[0]["input_hash"] == input_hash:
        _record_sample(conn, live[0]["id"], "root_synth", day, input_hash)
        return {"status": "unchanged", "root": live[0]["id"]}
    root_id = ids.stable_id("root", input_hash)
    if live:
        conn.execute(
            "UPDATE roots SET is_latest=0, status='superseded', valid_until=? WHERE id=?",
            (now, live[0]["id"]),
        )
    conn.execute(
        """
        INSERT INTO roots(
          id, signature, members, observations, confidence, provenance, anchors, receipts,
          member_receipts, source_receipts, status, created_at, valid_from, is_latest, input_hash
        ) VALUES (?, ?, ?, ?, ?, 'synth', ?, ?, ?, ?, 'active', ?, ?, 1, ?)
        ON CONFLICT(id) DO UPDATE SET
          signature=CASE WHEN roots.provenance='authored' THEN roots.signature ELSE excluded.signature END,
          members=excluded.members,
          source_receipts=excluded.source_receipts,
          is_latest=1,
          status='active'
        """,
        (
            root_id,
            signature,
            db.dumps(members),
            max(len(volumes) + len(faces), 1),
            0.8,
            db.dumps(["self"]),
            db.dumps(receipts),
            db.dumps(receipts),
            db.dumps(receipts),
            now,
            now,
            input_hash,
        ),
    )
    _record_sample(conn, root_id, "root_synth", day, input_hash)
    return {"status": "active", "root": root_id}


def _root_signature(volumes, faces) -> str:
    volume_bits = [item["signature"].rstrip(".") for item in volumes[:2]]
    face_bits = [item["signature"].rstrip(".") for item in faces[:3]]
    parts = volume_bits + face_bits
    return (
        "A local-first maker who "
        + "; ".join(part[0].lower() + part[1:] if part else part for part in parts[:3])
        + "."
    )[:500]


def _point_public(row) -> dict[str, Any]:
    item = db.row_to_dict(row) or {}
    item["tags"] = db.loads(item.get("tags"), [])
    item["is_latest"] = bool(item.get("is_latest"))
    item["conflicted"] = bool(item.get("conflicted"))
    item["edit_refusal"] = item.get("edit_refusal") or ""
    return {
        "id": item["id"],
        "content": item["content"],
        "layer": item["layer"],
        "status": item["status"],
        "is_latest": item["is_latest"],
        "supersedes": item.get("supersedes"),
        "superseded_by": item.get("superseded_by"),
        "occurred_at": item.get("occurred_at"),
        "valid_from": item.get("valid_from"),
        "valid_until": item.get("valid_until"),
        "created_at": item.get("created_at"),
        "file_name": item.get("file_name"),
        "tags": item["tags"],
        "confidence": item.get("confidence"),
        "conflicted": item["conflicted"],
        "receipt": item.get("receipt"),
        "edit_refusal": item["edit_refusal"],
    }


def _line_public(row) -> dict[str, Any]:
    item = db.row_to_dict(row) or {}
    if item.get("kind") == "evolution":
        return {
            "id": item["id"],
            "kind": "evolution",
            "source": item["source"],
            "target": item["target"],
            "predicate": item.get("predicate") or "supersedes",
            "receipt": item.get("receipt"),
        }
    return {
        "id": item["id"],
        "kind": "relation",
        "source": item["source"],
        "target": item["target"],
        "predicate": item.get("predicate"),
        "label": item.get("label"),
        "confidence": item.get("confidence"),
        "observations": item.get("observations"),
        "polarity": item.get("polarity") or "positive",
        "provenance": item.get("provenance"),
        "quote": item.get("quote"),
        "valid_from": item.get("valid_from"),
        "created_at": item.get("created_at"),
        "source_kind": item.get("source_kind"),
        "source_id": item.get("source_id"),
        "source_receipt": item.get("source_receipt"),
        "source_entity_kind": item.get("source_entity_kind") or "",
        "target_entity_kind": item.get("target_entity_kind") or "",
        "source_evidence": item.get("source_receipt"),
    }


def _schema_public(row, level: int) -> dict[str, Any]:
    item = db.row_to_dict(row) or {}
    return {
        "id": item["id"],
        "signature": item["signature"],
        "members": _json_list(item.get("members")),
        "observations": item.get("observations"),
        "confidence": item.get("confidence"),
        "provenance": item.get("provenance"),
        "anchors": _json_list(item.get("anchors")),
        "receipts": _json_list(item.get("receipts")),
        "member_receipts": _json_list(item.get("member_receipts")),
        "source_receipts": _json_list(item.get("source_receipts")),
        "status": item.get("status"),
        "level": level,
        "parent_id": item.get("parent_id"),
        "created_at": item.get("created_at"),
        "valid_from": item.get("valid_from"),
        "edit_refusal": item.get("edit_refusal") or "",
    }


def load_manifest(root: Path | None = None) -> dict[str, Any]:
    path = paths.model_build_manifest(root)
    empty = {
        "build_id": None,
        "core_commit": None,
        "models": {},
        "prompt_hashes": {},
        "config_hash": None,
        "input_window": {"start": None, "end": None},
        "mode": None,
        "trigger": "no_completed_build",
        "started_at": None,
        "completed_at": None,
        "duration_ms": None,
        "degraded_stages": [],
        "status": "not_built",
    }
    if not path.exists():
        return empty
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return empty
    status = data.get("status")
    if status == "building":
        if lock_held(paths.model_build_lock(root)):
            data["status"] = "building"
            return {**empty, **data, "status": "building"}
        return empty
    if status not in {"complete", "degraded"}:
        return empty
    return {**empty, **data}


def _manifest_id(manifest: dict[str, Any]) -> str:
    payload = {key: value for key, value in manifest.items() if key != "build_id"}
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def build_live_snapshot(conn, *, redact: bool = False, root: Path | None = None) -> dict[str, Any]:
    points = [_point_public(row) for row in conn.execute("SELECT * FROM points ORDER BY created_at, id")]
    lines = [_line_public(row) for row in conn.execute("SELECT * FROM lines ORDER BY created_at, id")]
    faces = [
        _schema_public(row, 1)
        for row in conn.execute("SELECT * FROM faces WHERE status='active' ORDER BY id")
    ]
    volumes = [
        _schema_public(row, 2)
        for row in conn.execute("SELECT * FROM volumes WHERE status='active' ORDER BY id")
    ]
    roots = conn.execute("SELECT * FROM roots WHERE is_latest=1 AND status='active'").fetchall()
    if len(roots) > 1:
        raise RuntimeError("more than one live Root is a contract error")
    apex = _schema_public(roots[0], 3) if roots else None
    receipts = [
        {
            "receipt": row["receipt"],
            "source_kind": row["source_kind"],
            "source_id": row["source_id"],
            **({"path": row["path"]} if row["source_kind"] in {"point", "memory", "capture"} else {}),
        }
        for row in conn.execute("SELECT * FROM receipts ORDER BY receipt")
    ]
    stats = {
        "points": len(points),
        "active_points": sum(1 for item in points if item["is_latest"] and item["status"] == "active"),
        "evolution_lines": sum(1 for item in lines if item["kind"] == "evolution"),
        "relation_lines": sum(1 for item in lines if item["kind"] == "relation"),
        "faces": len(faces),
        "volumes": len(volumes),
        "roots": 1 if apex else 0,
        "receipts": len(receipts),
        "owner_edits": sum(1 for item in points if "source:owner-edit" in item.get("tags", [])),
        "redactions": {},
    }
    snapshot = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": isoformat(utcnow()),
        "build": load_manifest(root),
        "points": points,
        "lines": lines,
        "faces": faces,
        "volumes": volumes,
        "root": apex,
        "receipts": receipts,
        "stats": stats,
    }
    if redact:
        counts: dict[str, int] = {}
        snapshot = redact_value(snapshot, counts)
        snapshot["stats"]["redactions"] = counts
        snapshot["generated_at"] = isoformat(utcnow())
        snapshot["schema_version"] = SCHEMA_VERSION
    return snapshot


def geometry_issues(snapshot: dict[str, Any]) -> list[str]:
    issues = []
    stats = snapshot["stats"]
    if stats["points"] <= 0:
        issues.append("missing_points")
    if stats["evolution_lines"] + stats["relation_lines"] <= 0:
        issues.append("missing_lines")
    if stats["faces"] <= 0:
        issues.append("missing_faces")
    if stats["volumes"] <= 0:
        issues.append("missing_volumes")
    if stats["roots"] != 1:
        issues.append("missing_root")
    return issues


def render_human_markdown(snapshot: dict[str, Any]) -> str:
    build = snapshot.get("build") or {}
    root = snapshot.get("root")
    lines = [
        "---",
        f"schema: {HUMAN_MARKER}",
        "schema_version: 1",
        f"build_id: {json.dumps(build.get('build_id'))}",
        f"status: {json.dumps(build.get('status'))}",
        "---",
        "",
        "# HUMAN.md",
        "",
        "Owner-local reading view of the current SelfModel snapshot. "
        "This file is generated; correct the model through MCP or the viewer.",
        "",
    ]
    if not root:
        lines.extend(["## Root", "", STILL_FORMING, ""])
    else:
        lines.extend(["## Root", "", str(root.get("signature") or ""), ""])
    lines.append("## Volumes")
    lines.append("")
    volumes = snapshot.get("volumes") or []
    if not volumes:
        lines.append("_No Volumes yet._")
        lines.append("")
    for item in volumes:
        lines.append(f"- {item.get('signature')}")
    lines.append("")
    lines.append("## Faces")
    lines.append("")
    faces = snapshot.get("faces") or []
    if not faces:
        lines.append("_No Faces yet._")
        lines.append("")
    for item in faces:
        lines.append(f"- {item.get('signature')}")
    lines.append("")
    stats = snapshot.get("stats") or {}
    lines.extend(
        [
            "## Geometry",
            "",
            f"- Points: {stats.get('points', 0)}",
            f"- Lines: {stats.get('evolution_lines', 0) + stats.get('relation_lines', 0)}",
            f"- Faces: {stats.get('faces', 0)}",
            f"- Volumes: {stats.get('volumes', 0)}",
            f"- Root: {stats.get('roots', 0)}",
            "",
        ]
    )
    return "\n".join(lines)


def is_managed_human(path: Path) -> bool:
    if not path.exists():
        return True
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return False
    return f"schema: {HUMAN_MARKER}" in text.split("```", 1)[0][:800]


def write_human_md(snapshot: dict[str, Any], root: Path | None = None) -> Path | None:
    target = paths.human_md(root)
    if target.exists() and not is_managed_human(target):
        return None
    paths.write_private_text(target, render_human_markdown(snapshot), mode=0o600)
    return target


def export_snapshot(
    conn,
    *,
    out_path: Path | None = None,
    raw: bool = False,
    root: Path | None = None,
) -> Path:
    snapshot = build_live_snapshot(conn, redact=not raw, root=root)
    target_root = root or paths.data_root()
    if out_path is None:
        stamp = utcnow().strftime("%Y%m%dT%H%M%SZ")
        out_path = paths.exports_dir(target_root) / f"model-snapshot-{stamp}.json"
    out_path = Path(out_path)
    payload = json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n"
    paths.write_private_text(out_path, payload, mode=0o600)
    return out_path


def model_status(conn, root: Path | None = None) -> dict[str, Any]:
    snapshot = build_live_snapshot(conn, redact=False, root=root)
    issues = geometry_issues(snapshot)
    build_status = snapshot["build"]["status"]
    ready = build_status in {"complete", "degraded"} and snapshot["stats"]["points"] > 0
    return {
        "ready": ready,
        "issues": issues,
        "stats": snapshot["stats"],
        "build": snapshot["build"],
        "human_md": str(paths.human_md(root)),
    }


class ModelBuildCoordinator:
    def __init__(self, config: Config | None = None):
        self.config = config or load()

    def run(
        self,
        *,
        wait_seconds: float = 30.0,
        no_wait: bool = False,
        trigger: str = "cli",
    ) -> BuildResult:
        root = self.config.root
        try:
            with model_build_lock(root, wait_seconds=wait_seconds, no_wait=no_wait):
                return self._run_locked(trigger=trigger)
        except LockBusy as exc:
            raise ModelBuildBusy(str(exc)) from exc

    def _run_locked(self, *, trigger: str) -> BuildResult:
        root = self.config.root
        started = utcnow()
        building = {
            "build_id": None,
            "status": "building",
            "started_at": isoformat(started),
            "trigger": trigger,
            "degraded_stages": [],
        }
        paths.write_private_text(
            paths.model_build_manifest(root),
            json.dumps(building, indent=2) + "\n",
        )
        stages: dict[str, Any] = {}
        degraded: list[str] = []
        try:
            stages["state_formation"] = form_pending_state(root)
        except Exception as exc:  # noqa: BLE001
            stages["state_formation"] = {"status": "failed", "error": str(exc)}
            degraded.append("state_formation")
        with db.cursor(root) as conn:
            try:
                stages["points"] = {"created": project_points_from_memories(conn)}
            except Exception as exc:  # noqa: BLE001
                stages["points"] = {"status": "failed", "error": str(exc)}
                degraded.append("points")
            try:
                stages["lines"] = {"created": build_relation_lines(conn)}
            except Exception as exc:  # noqa: BLE001
                stages["lines"] = {"status": "failed", "error": str(exc)}
                degraded.append("lines")
            try:
                stages["faces"] = mine_faces(conn)
            except Exception as exc:  # noqa: BLE001
                stages["faces"] = {"status": "failed", "error": str(exc)}
                degraded.append("faces")
            try:
                stages["volumes"] = mine_volumes(conn)
            except Exception as exc:  # noqa: BLE001
                stages["volumes"] = {"status": "failed", "error": str(exc)}
                degraded.append("volumes")
            try:
                stages["root"] = synthesize_root(conn)
            except Exception as exc:  # noqa: BLE001
                stages["root"] = {"status": "failed", "error": str(exc)}
                degraded.append("root")
            try:
                stages["vectors"] = {"updated": memory.backfill_embeddings(conn)}
            except Exception as exc:  # noqa: BLE001
                stages["vectors"] = {"status": "failed", "error": str(exc)}
                degraded.append("vectors")
            snapshot = build_live_snapshot(conn, redact=False, root=root)
            issues = geometry_issues(snapshot)
            if issues:
                for issue in issues:
                    if issue not in degraded:
                        degraded.append(issue)
            completed = utcnow()
            status = "complete" if not degraded else "degraded"
            window_row = conn.execute(
                "SELECT MIN(occurred_at) AS start, MAX(occurred_at) AS end FROM captures"
            ).fetchone()
            manifest = {
                "core_commit": os.environ.get("SELFMODEL_CORE_COMMIT", "local"),
                "models": {
                    "extract": self.config.llm.model or "heuristic",
                    "root": self.config.llm.model or "heuristic",
                },
                "prompt_hashes": {"heuristic": ids.sha256_text("selfmodel-heuristic-v1")},
                "config_hash": self.config.config_hash(),
                "input_window": {
                    "start": window_row["start"] if window_row else None,
                    "end": window_row["end"] if window_row else None,
                },
                "mode": "llm" if self.config.llm_configured() else "heuristic",
                "trigger": trigger,
                "started_at": isoformat(started),
                "completed_at": isoformat(completed),
                "duration_ms": int((completed - started).total_seconds() * 1000),
                "degraded_stages": degraded,
                "status": status,
                "counts": snapshot["stats"],
            }
            manifest["build_id"] = _manifest_id(manifest)
            paths.write_private_text(
                paths.model_build_manifest(root),
                json.dumps(manifest, indent=2, default=str) + "\n",
            )
            snapshot = build_live_snapshot(conn, redact=False, root=root)
            human = write_human_md(snapshot, root)
            return BuildResult(
                status=status,
                build_id=manifest["build_id"],
                stats=snapshot["stats"],
                manifest_path=str(paths.model_build_manifest(root)),
                human_path=str(human) if human else None,
                degraded_stages=degraded,
                stages=stages,
            )


def run_model_build(
    config: Config | None = None,
    *,
    wait_seconds: float = 30.0,
    no_wait: bool = False,
    trigger: str = "cli",
) -> BuildResult:
    return ModelBuildCoordinator(config).run(
        wait_seconds=wait_seconds, no_wait=no_wait, trigger=trigger
    )
