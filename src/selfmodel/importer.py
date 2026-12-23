"""Read-only, idempotent Markdown / Obsidian / Notion importer."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import frontmatter

from . import capture, db, ids, paths
from .timeutil import isoformat, parse_iso, utcnow

MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_DOCUMENTS = 2000
MAX_TOTAL_BYTES = 128 * 1024 * 1024
TEXT_SUFFIXES = {".md", ".markdown", ".txt"}
WIKILINK_RE = re.compile(r"\[\[([^\]|#]+)(?:[|#][^\]]*)?\]\]")
TAG_RE = re.compile(r"(?:^|[\s(])#([A-Za-z][\w/-]{0,40})")
NOTION_ID_RE = re.compile(r"\s+[0-9a-f]{32}$", re.IGNORECASE)
DATE_IN_NAME_RE = re.compile(r"(20\d{2}-\d{2}-\d{2})")


@dataclass
class ImportResult:
    imported: int = 0
    unchanged: int = 0
    skipped: int = 0
    capture_ids: list[str] = field(default_factory=list)
    source_type: str = "folder"
    reasons: list[str] = field(default_factory=list)


def detect_source_type(path: Path) -> str:
    if (path / ".obsidian").is_dir():
        return "obsidian"
    names = [child.name for child in path.rglob("*.md")]
    if any(NOTION_ID_RE.search(Path(name).stem) for name in names[:50]):
        return "notion"
    return "folder"


def _is_hidden(path: Path, root: Path) -> bool:
    try:
        relative = path.relative_to(root)
    except ValueError:
        return True
    return any(part.startswith(".") for part in relative.parts)


def _safe_read(path: Path) -> str | None:
    flags = os.O_RDONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(path, flags)
    except OSError:
        return None
    try:
        before = os.fstat(fd)
        if before.st_size > MAX_FILE_BYTES:
            return None
        data = os.read(fd, MAX_FILE_BYTES + 1)
        after = os.fstat(fd)
        if before.st_mtime_ns != after.st_mtime_ns or before.st_size != after.st_size:
            return None
        if len(data) > MAX_FILE_BYTES:
            return None
        return data.decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    finally:
        os.close(fd)


def _occurred_at(path: Path, meta: dict[str, Any], text: str) -> str:
    for key in ("occurred_at", "date", "created", "created_at", "updated"):
        parsed = parse_iso(str(meta.get(key) or ""))
        if parsed:
            return isoformat(parsed)
    match = DATE_IN_NAME_RE.search(path.name) or DATE_IN_NAME_RE.search(text[:200])
    if match:
        parsed = parse_iso(match.group(1) + "T09:00:00+00:00")
        if parsed:
            return isoformat(parsed)
    return isoformat(utcnow())


def _extract_tags(meta: dict[str, Any], body: str) -> list[str]:
    tags: list[str] = []
    raw = meta.get("tags") or meta.get("tag") or []
    if isinstance(raw, str):
        tags.extend(part.strip().lstrip("#") for part in re.split(r"[,\s]+", raw) if part.strip())
    elif isinstance(raw, list):
        tags.extend(str(item).strip().lstrip("#") for item in raw if str(item).strip())
    tags.extend(TAG_RE.findall(body))
    seen: set[str] = set()
    ordered: list[str] = []
    for tag in tags:
        key = tag.casefold()
        if key and key not in seen:
            seen.add(key)
            ordered.append(tag)
    return ordered


def parse_document(path: Path, source_type: str) -> dict[str, Any]:
    raw = _safe_read(path)
    if raw is None:
        raise ValueError(f"unreadable: {path}")
    meta: dict[str, Any] = {}
    body = raw
    if path.suffix.lower() in {".md", ".markdown"}:
        try:
            post = frontmatter.loads(raw)
            meta = dict(post.metadata or {})
            body = post.content
        except Exception:
            body = raw
    title = str(meta.get("title") or path.stem)
    if source_type == "notion":
        title = NOTION_ID_RE.sub("", title).strip() or path.stem
    tags = _extract_tags(meta, body)
    links = [item.strip() for item in WIKILINK_RE.findall(body)]
    aliases = meta.get("aliases") or []
    if isinstance(aliases, str):
        aliases = [aliases]
    return {
        "title": title,
        "text": body.strip() or raw.strip(),
        "metadata": {
            "frontmatter": {str(k): _jsonable(v) for k, v in meta.items()},
            "tags": tags,
            "wikilinks": links,
            "aliases": [str(a) for a in aliases],
            "source_type": source_type,
            "relative_name": path.name,
        },
        "occurred_at": _occurred_at(path, meta, raw),
        "content_hash": ids.sha256_text(raw),
    }


def _jsonable(value: Any) -> Any:
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, list):
        return [_jsonable(item) for item in value]
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    return str(value)


def _refuse_private_root(source: Path, root: Path) -> None:
    source_res = source.resolve()
    root_res = root.resolve()
    if source_res == root_res or root_res in source_res.parents or source_res in root_res.parents:
        raise ValueError("refusing to import the SelfModel data root or a parent of it")


def import_data(
    source: Path,
    *,
    source_type: str | None = None,
    root: Path | None = None,
) -> ImportResult:
    target_root = paths.ensure_root(root)
    source = source.expanduser().resolve()
    if not source.exists():
        raise FileNotFoundError(source)
    if source.is_file():
        folder = source.parent
        files = [source]
    else:
        folder = source
        files = []
    _refuse_private_root(folder, target_root)
    detected = source_type or detect_source_type(folder)
    if detected not in {"folder", "obsidian", "notion"}:
        raise ValueError("source_type must be folder, obsidian, or notion")
    result = ImportResult(source_type=detected)
    if not files:
        for dirpath, dirnames, filenames in os.walk(folder, followlinks=False):
            current = Path(dirpath)
            dirnames[:] = [
                name
                for name in dirnames
                if not name.startswith(".") and name != ".obsidian" and not (current / name).is_symlink()
            ]
            for name in filenames:
                path = current / name
                if path.is_symlink() or _is_hidden(path, folder):
                    result.skipped += 1
                    continue
                if path.suffix.lower() not in TEXT_SUFFIXES:
                    result.skipped += 1
                    continue
                if path.name.lower() == "readme.md":
                    result.skipped += 1
                    continue
                files.append(path)
    files = sorted(files)
    total_bytes = 0
    with db.cursor(target_root) as conn:
        for path in files:
            if result.imported + result.unchanged >= MAX_DOCUMENTS:
                result.skipped += 1
                result.reasons.append("document limit reached")
                break
            try:
                size = path.stat().st_size
            except OSError:
                result.skipped += 1
                continue
            if size > MAX_FILE_BYTES:
                result.skipped += 1
                continue
            total_bytes += size
            if total_bytes > MAX_TOTAL_BYTES:
                result.skipped += 1
                result.reasons.append("byte limit reached")
                break
            try:
                parsed = parse_document(path, detected)
            except ValueError:
                result.skipped += 1
                continue
            source_path = str(path)
            existing = conn.execute(
                "SELECT content_hash, capture_id FROM import_files WHERE source_path = ?",
                (source_path,),
            ).fetchone()
            if existing and existing["content_hash"] == parsed["content_hash"]:
                result.unchanged += 1
                continue
            capture_id = ids.stable_id("cap", source_path, parsed["content_hash"])
            record = capture.normalize_observation(
                {
                    "id": capture_id,
                    "device": "import",
                    "source_app": detected,
                    "event_kind": "document",
                    "title": parsed["title"],
                    "text": parsed["text"],
                    "occurred_at": parsed["occurred_at"],
                    "sensitivity": "private",
                    "metadata": parsed["metadata"],
                    "source_path": source_path,
                    "content_hash": parsed["content_hash"],
                    "file_stem": capture_id.replace(":", "-"),
                    "imported": True,
                },
                imported=True,
            )
            capture.persist_capture(conn, record, target_root)
            conn.execute(
                """
                INSERT INTO import_files(source_path, content_hash, source_type, imported_at, capture_id, status)
                VALUES (?, ?, ?, ?, ?, 'imported')
                ON CONFLICT(source_path) DO UPDATE SET
                  content_hash=excluded.content_hash,
                  imported_at=excluded.imported_at,
                  capture_id=excluded.capture_id,
                  status='imported'
                """,
                (source_path, parsed["content_hash"], detected, isoformat(utcnow()), capture_id),
            )
            result.imported += 1
            result.capture_ids.append(capture_id)
    from .pipeline import form_pending_state

    form_pending_state(target_root)
    return result
