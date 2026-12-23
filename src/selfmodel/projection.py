"""Bounded MCP projection of the canonical model snapshot."""

from __future__ import annotations

import base64
import hashlib
import json
import struct
from typing import Any

PROJECTION_SCHEMA_VERSION = 1
DEFAULT_SECTION = "overview"
DEFAULT_PAGE_LIMIT = 50
MAX_PAGE_LIMIT = 100
MAX_RESULT_BYTES = 64 * 1024
PAGE_SECTIONS = ("points", "lines", "faces", "volumes", "root", "receipts")
_CURSOR_STRUCT = struct.Struct(">BBQ32s")


def dumps(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def result_bytes(payload: dict[str, Any]) -> int:
    return len(dumps(payload).encode("utf-8"))


def full_export_response(*, redact: bool) -> dict[str, Any]:
    command = "selfmodel model export --out ./model-snapshot.json"
    if not redact:
        command += " --raw"
    return {
        "projection_schema_version": PROJECTION_SCHEMA_VERSION,
        "model_schema_version": 1,
        "section": "full",
        "canonical_snapshot_complete": False,
        "redacted": redact,
        "error": {
            "code": "full_snapshot_not_available_over_mcp",
            "message": "Full model snapshots are exported to a local file, not returned in one MCP result.",
        },
        "full_export": {"cli": command},
    }


def _compact_schema(item: dict[str, Any] | None, include_evidence_refs: bool) -> dict[str, Any] | None:
    if not item:
        return None
    compact = {
        "id": item.get("id"),
        "signature": item.get("signature"),
        "observations": item.get("observations"),
        "confidence": item.get("confidence"),
        "provenance": item.get("provenance"),
        "status": item.get("status"),
        "level": item.get("level"),
        "edit_refusal": item.get("edit_refusal") or "",
        "member_count": len(item.get("members") or []),
        "receipt_count": len(item.get("source_receipts") or item.get("receipts") or []),
    }
    if include_evidence_refs:
        compact["members"] = item.get("members") or []
        compact["source_receipts"] = item.get("source_receipts") or []
    return compact


def _section_items(snapshot: dict[str, Any], section: str) -> list[dict[str, Any]]:
    if section == "root":
        root = snapshot.get("root")
        return [root] if root else []
    return list(snapshot.get(section) or [])


def _item_key(item: dict[str, Any]) -> str:
    return str(item.get("id") or item.get("receipt") or "")


def encode_cursor(section: str, ordinal: int, key: str) -> str:
    digest = hashlib.sha256(key.encode("utf-8")).digest()
    packed = _CURSOR_STRUCT.pack(1, PAGE_SECTIONS.index(section) + 1, ordinal, digest)
    return base64.urlsafe_b64encode(packed).decode("ascii").rstrip("=")


def decode_cursor(cursor: str, section: str) -> int:
    padded = cursor + "=" * (-len(cursor) % 4)
    packed = base64.urlsafe_b64decode(padded.encode("ascii"))
    version, code, ordinal, _digest = _CURSOR_STRUCT.unpack(packed)
    if version != 1 or PAGE_SECTIONS[code - 1] != section:
        raise ValueError("stale or invalid cursor")
    return int(ordinal)


def _fit_page(envelope: dict[str, Any], items: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    kept: list[dict[str, Any]] = []
    for index, item in enumerate(items):
        trial = dict(envelope)
        trial["items"] = [*kept, item]
        if result_bytes(trial) <= MAX_RESULT_BYTES:
            kept.append(item)
            continue
        if not kept:
            error = {
                "code": "item_exceeds_budget",
                "message": "One object exceeds the 64 KiB MCP payload budget.",
                "resume_cursor": envelope.get("paging", {}).get("next_cursor"),
            }
            return [], error
        break
    return kept, None


def project_snapshot(
    snapshot: dict[str, Any],
    *,
    redact: bool,
    section: str = DEFAULT_SECTION,
    cursor: str | None = None,
    limit: int = DEFAULT_PAGE_LIMIT,
    ids: list[str] | None = None,
    include_evidence_refs: bool = False,
) -> dict[str, Any]:
    section = section or DEFAULT_SECTION
    if section == "full":
        return full_export_response(redact=redact)
    stats = snapshot.get("stats") or {}
    coverage = {
        "points": stats.get("points", 0),
        "lines": (stats.get("evolution_lines", 0) + stats.get("relation_lines", 0)),
        "faces": stats.get("faces", 0),
        "volumes": stats.get("volumes", 0),
        "roots": stats.get("roots", 0),
        "receipts": stats.get("receipts", 0),
    }
    if section == "overview":
        payload = {
            "projection_schema_version": PROJECTION_SCHEMA_VERSION,
            "model_schema_version": snapshot.get("schema_version", 1),
            "section": "overview",
            "generated_at": snapshot.get("generated_at"),
            "build": snapshot.get("build"),
            "model_stats": stats,
            "root": _compact_schema(snapshot.get("root"), include_evidence_refs),
            "faces": [_compact_schema(item, include_evidence_refs) for item in snapshot.get("faces") or []],
            "volumes": [_compact_schema(item, include_evidence_refs) for item in snapshot.get("volumes") or []],
            "coverage": {
                "returned": ["build", "model_stats", "root", "faces", "volumes"],
                "omitted": ["points", "lines", "receipts"],
                "canonical_totals": coverage,
            },
            "paging": None,
            "full_export": {"cli": "selfmodel model export --out ./model-snapshot.json"},
            "redacted": redact,
        }
        if result_bytes(payload) > MAX_RESULT_BYTES:
            payload["faces"] = payload["faces"][:8]
            payload["volumes"] = payload["volumes"][:8]
        return payload

    if section not in PAGE_SECTIONS:
        raise ValueError(f"unknown section: {section}")
    items = _section_items(snapshot, section)
    if ids:
        wanted = set(ids[:20])
        selected = [item for item in items if _item_key(item) in wanted]
        envelope = {
            "projection_schema_version": PROJECTION_SCHEMA_VERSION,
            "model_schema_version": snapshot.get("schema_version", 1),
            "section": section,
            "items": selected,
            "coverage": coverage,
            "redacted": redact,
        }
        fitted, error = _fit_page(envelope, selected)
        envelope["items"] = fitted
        if error:
            envelope["error"] = error
        return envelope

    start = 0
    if cursor:
        start = decode_cursor(cursor, section) + 1
    limit = max(1, min(int(limit or DEFAULT_PAGE_LIMIT), MAX_PAGE_LIMIT))
    page = items[start : start + limit]
    next_cursor = None
    if start + len(page) < len(items) and page:
        next_cursor = encode_cursor(section, start + len(page) - 1, _item_key(page[-1]))
    envelope = {
        "projection_schema_version": PROJECTION_SCHEMA_VERSION,
        "model_schema_version": snapshot.get("schema_version", 1),
        "section": section,
        "items": page,
        "paging": {
            "limit": limit,
            "returned": len(page),
            "next_cursor": next_cursor,
            "total": len(items),
        },
        "coverage": coverage,
        "redacted": redact,
    }
    fitted, error = _fit_page(envelope, page)
    envelope["items"] = fitted
    envelope["paging"]["returned"] = len(fitted)
    if fitted and start + len(fitted) < len(items):
        envelope["paging"]["next_cursor"] = encode_cursor(
            section, start + len(fitted) - 1, _item_key(fitted[-1])
        )
    if error:
        envelope["error"] = error
        if start + 1 < len(items):
            envelope["error"]["resume_cursor"] = encode_cursor(section, start, _item_key(items[start]))
    # Drop evidence arrays unless requested, to keep pages small.
    if not include_evidence_refs and section in {"faces", "volumes", "root"}:
        compact_items = []
        for item in envelope["items"]:
            compact_items.append(_compact_schema(item, False) or item)
        envelope["items"] = compact_items
    while envelope["items"] and result_bytes(envelope) > MAX_RESULT_BYTES:
        envelope["items"].pop()
        envelope["paging"]["returned"] = len(envelope["items"])
        if envelope["items"]:
            last_index = start + len(envelope["items"]) - 1
            envelope["paging"]["next_cursor"] = encode_cursor(
                section, last_index, _item_key(envelope["items"][-1] if "id" in envelope["items"][-1] or "receipt" in envelope["items"][-1] else items[last_index])
            )
    return envelope
