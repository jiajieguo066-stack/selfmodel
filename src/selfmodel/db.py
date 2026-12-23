"""SQLite storage: WAL, FTS5, sessions, model geometry, and provenance."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from . import paths

SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;
PRAGMA busy_timeout=5000;

CREATE TABLE IF NOT EXISTS meta (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS captures (
  id TEXT PRIMARY KEY,
  occurred_at TEXT NOT NULL,
  received_at TEXT NOT NULL,
  device TEXT NOT NULL DEFAULT '',
  source_app TEXT NOT NULL DEFAULT '',
  event_kind TEXT NOT NULL DEFAULT '',
  title TEXT NOT NULL DEFAULT '',
  text TEXT NOT NULL DEFAULT '',
  sensitivity TEXT NOT NULL DEFAULT 'normal',
  metadata TEXT NOT NULL DEFAULT '{}',
  source_path TEXT NOT NULL DEFAULT '',
  content_hash TEXT NOT NULL DEFAULT '',
  file_stem TEXT NOT NULL DEFAULT '',
  session_id TEXT NOT NULL DEFAULT '',
  imported INTEGER NOT NULL DEFAULT 0
);

CREATE VIRTUAL TABLE IF NOT EXISTS captures_fts USING fts5(
  capture_id UNINDEXED,
  title,
  text,
  source_app,
  tokenize = 'porter'
);

CREATE TABLE IF NOT EXISTS import_files (
  source_path TEXT PRIMARY KEY,
  content_hash TEXT NOT NULL,
  source_type TEXT NOT NULL,
  imported_at TEXT NOT NULL,
  capture_id TEXT NOT NULL,
  status TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS timeline_blocks (
  id TEXT PRIMARY KEY,
  start_time TEXT NOT NULL,
  end_time TEXT NOT NULL,
  entries TEXT NOT NULL,
  apps_used TEXT NOT NULL,
  capture_ids TEXT NOT NULL,
  capture_count INTEGER NOT NULL DEFAULT 0,
  attention_surface TEXT NOT NULL DEFAULT '',
  normalization_status TEXT NOT NULL DEFAULT 'imported',
  created_at TEXT NOT NULL,
  UNIQUE(start_time, end_time)
);

CREATE TABLE IF NOT EXISTS sessions (
  id TEXT PRIMARY KEY,
  start_time TEXT NOT NULL,
  end_time TEXT,
  status TEXT NOT NULL,
  apps_used TEXT NOT NULL DEFAULT '[]',
  capture_ids TEXT NOT NULL DEFAULT '[]',
  flush_end TEXT,
  modeled_at TEXT,
  retry_count INTEGER NOT NULL DEFAULT 0,
  last_error TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS memories (
  id TEXT PRIMARY KEY,
  file_name TEXT NOT NULL,
  content TEXT NOT NULL,
  tags TEXT NOT NULL DEFAULT '[]',
  occurred_at TEXT,
  created_at TEXT NOT NULL,
  valid_from TEXT,
  valid_until TEXT,
  status TEXT NOT NULL DEFAULT 'active',
  is_latest INTEGER NOT NULL DEFAULT 1,
  supersedes TEXT,
  superseded_by TEXT,
  confidence REAL NOT NULL DEFAULT 0.7,
  conflicted INTEGER NOT NULL DEFAULT 0,
  receipt TEXT NOT NULL,
  source TEXT NOT NULL DEFAULT 'derived',
  session_id TEXT NOT NULL DEFAULT '',
  layer TEXT NOT NULL DEFAULT 'event'
);

CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
  memory_id UNINDEXED,
  file_name,
  content,
  tags,
  tokenize = 'porter'
);

CREATE TABLE IF NOT EXISTS points (
  id TEXT PRIMARY KEY,
  content TEXT NOT NULL,
  layer TEXT NOT NULL,
  status TEXT NOT NULL,
  is_latest INTEGER NOT NULL DEFAULT 1,
  supersedes TEXT,
  superseded_by TEXT,
  occurred_at TEXT,
  valid_from TEXT,
  valid_until TEXT,
  created_at TEXT NOT NULL,
  file_name TEXT NOT NULL DEFAULT '',
  tags TEXT NOT NULL DEFAULT '[]',
  confidence REAL NOT NULL DEFAULT 0.7,
  conflicted INTEGER NOT NULL DEFAULT 0,
  receipt TEXT NOT NULL,
  edit_refusal TEXT NOT NULL DEFAULT '',
  kind TEXT NOT NULL DEFAULT 'fact',
  identity TEXT NOT NULL DEFAULT '',
  source TEXT NOT NULL DEFAULT 'derived'
);

CREATE TABLE IF NOT EXISTS lines (
  id TEXT PRIMARY KEY,
  kind TEXT NOT NULL,
  source TEXT NOT NULL,
  target TEXT NOT NULL,
  predicate TEXT NOT NULL DEFAULT '',
  label TEXT NOT NULL DEFAULT '',
  confidence REAL NOT NULL DEFAULT 0.7,
  observations INTEGER NOT NULL DEFAULT 1,
  polarity TEXT NOT NULL DEFAULT 'positive',
  provenance TEXT NOT NULL DEFAULT 'mined',
  quote TEXT NOT NULL DEFAULT '',
  valid_from TEXT,
  valid_until TEXT,
  created_at TEXT NOT NULL,
  receipt TEXT NOT NULL DEFAULT '',
  source_kind TEXT NOT NULL DEFAULT '',
  source_id TEXT NOT NULL DEFAULT '',
  source_receipt TEXT NOT NULL DEFAULT '',
  source_entity_kind TEXT NOT NULL DEFAULT '',
  target_entity_kind TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'active'
);

CREATE TABLE IF NOT EXISTS faces (
  id TEXT PRIMARY KEY,
  signature TEXT NOT NULL,
  members TEXT NOT NULL DEFAULT '[]',
  observations INTEGER NOT NULL DEFAULT 1,
  confidence REAL NOT NULL DEFAULT 0.6,
  provenance TEXT NOT NULL DEFAULT 'mined',
  anchors TEXT NOT NULL DEFAULT '[]',
  receipts TEXT NOT NULL DEFAULT '[]',
  member_receipts TEXT NOT NULL DEFAULT '[]',
  source_receipts TEXT NOT NULL DEFAULT '[]',
  status TEXT NOT NULL DEFAULT 'forming',
  level INTEGER NOT NULL DEFAULT 1,
  parent_id TEXT,
  created_at TEXT NOT NULL,
  valid_from TEXT,
  edit_refusal TEXT NOT NULL DEFAULT '',
  domain TEXT NOT NULL DEFAULT '',
  person_schema INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS volumes (
  id TEXT PRIMARY KEY,
  signature TEXT NOT NULL,
  members TEXT NOT NULL DEFAULT '[]',
  observations INTEGER NOT NULL DEFAULT 1,
  confidence REAL NOT NULL DEFAULT 0.6,
  provenance TEXT NOT NULL DEFAULT 'mined',
  anchors TEXT NOT NULL DEFAULT '[]',
  receipts TEXT NOT NULL DEFAULT '[]',
  member_receipts TEXT NOT NULL DEFAULT '[]',
  source_receipts TEXT NOT NULL DEFAULT '[]',
  status TEXT NOT NULL DEFAULT 'forming',
  level INTEGER NOT NULL DEFAULT 2,
  parent_id TEXT,
  created_at TEXT NOT NULL,
  valid_from TEXT,
  edit_refusal TEXT NOT NULL DEFAULT '',
  domain TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS roots (
  id TEXT PRIMARY KEY,
  signature TEXT NOT NULL,
  members TEXT NOT NULL DEFAULT '[]',
  observations INTEGER NOT NULL DEFAULT 1,
  confidence REAL NOT NULL DEFAULT 0.6,
  provenance TEXT NOT NULL DEFAULT 'synth',
  anchors TEXT NOT NULL DEFAULT '[]',
  receipts TEXT NOT NULL DEFAULT '[]',
  member_receipts TEXT NOT NULL DEFAULT '[]',
  source_receipts TEXT NOT NULL DEFAULT '[]',
  status TEXT NOT NULL DEFAULT 'active',
  level INTEGER NOT NULL DEFAULT 3,
  parent_id TEXT,
  created_at TEXT NOT NULL,
  valid_from TEXT,
  valid_until TEXT,
  is_latest INTEGER NOT NULL DEFAULT 1,
  edit_refusal TEXT NOT NULL DEFAULT '',
  input_hash TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS receipts (
  receipt TEXT PRIMARY KEY,
  source_kind TEXT NOT NULL,
  source_id TEXT NOT NULL,
  path TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  payload TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS candidates (
  id TEXT PRIMARY KEY,
  canonical TEXT NOT NULL,
  kind TEXT NOT NULL,
  content TEXT NOT NULL,
  identity TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'pending',
  created_at TEXT NOT NULL,
  promoted_id TEXT
);

CREATE TABLE IF NOT EXISTS candidate_votes (
  candidate_id TEXT NOT NULL,
  session_id TEXT NOT NULL,
  receipt TEXT NOT NULL,
  created_at TEXT NOT NULL,
  PRIMARY KEY (candidate_id, session_id)
);

CREATE TABLE IF NOT EXISTS structure_samples (
  object_id TEXT NOT NULL,
  producer TEXT NOT NULL,
  utc_day TEXT NOT NULL,
  input_hash TEXT NOT NULL,
  created_at TEXT NOT NULL,
  PRIMARY KEY (object_id, producer, utc_day, input_hash)
);

CREATE TABLE IF NOT EXISTS embeddings (
  object_id TEXT PRIMARY KEY,
  kind TEXT NOT NULL,
  vector TEXT NOT NULL,
  model TEXT NOT NULL DEFAULT 'local-hash',
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS owner_aliases (
  alias TEXT PRIMARY KEY,
  status TEXT NOT NULL,
  evidence TEXT NOT NULL DEFAULT '[]',
  created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_captures_time ON captures(occurred_at);
CREATE INDEX IF NOT EXISTS idx_memories_file ON memories(file_name);
CREATE INDEX IF NOT EXISTS idx_points_latest ON points(is_latest, status);
CREATE INDEX IF NOT EXISTS idx_sessions_status ON sessions(status);
"""


def connect(root: Path | None = None, *, create: bool = True) -> sqlite3.Connection:
    db_path = paths.index_db(root)
    if create:
        paths.ensure_root(root or db_path.parent)
    conn = sqlite3.connect(str(db_path), timeout=30.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


def initialize(root: Path | None = None) -> sqlite3.Connection:
    conn = connect(root, create=True)
    conn.executescript(SCHEMA_SQL)
    conn.execute(
        "INSERT OR IGNORE INTO meta(key, value) VALUES ('schema_version', '1')"
    )
    return conn


@contextmanager
def cursor(root: Path | None = None) -> Iterator[sqlite3.Connection]:
    conn = initialize(root)
    try:
        yield conn
    finally:
        conn.close()


def row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {key: row[key] for key in row.keys()}


def rows_to_dicts(rows: list[sqlite3.Row]) -> list[dict[str, Any]]:
    return [{key: row[key] for key in row.keys()} for row in rows]


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def loads(value: str | None, default: Any) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return default


def upsert_fts_capture(conn: sqlite3.Connection, capture_id: str, title: str, text: str, source_app: str) -> None:
    conn.execute("DELETE FROM captures_fts WHERE capture_id = ?", (capture_id,))
    conn.execute(
        "INSERT INTO captures_fts(capture_id, title, text, source_app) VALUES (?, ?, ?, ?)",
        (capture_id, title, text, source_app),
    )


def upsert_fts_memory(conn: sqlite3.Connection, memory_id: str, file_name: str, content: str, tags: str) -> None:
    conn.execute("DELETE FROM memories_fts WHERE memory_id = ?", (memory_id,))
    conn.execute(
        "INSERT INTO memories_fts(memory_id, file_name, content, tags) VALUES (?, ?, ?, ?)",
        (memory_id, file_name, content, tags),
    )


def fts_query(raw: str) -> str:
    tokens = [tok for tok in "".join(ch if ch.isalnum() else " " for ch in raw).split() if tok]
    if not tokens:
        return '""'
    return " OR ".join(f'"{tok}"' for tok in tokens[:12])
