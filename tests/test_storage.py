from __future__ import annotations

import sqlite3
from pathlib import Path

from selfmodel import db, paths
from selfmodel.locks import LockBusy, exclusive_lock, lock_held


def test_root_layout_and_wal(root: Path) -> None:
    paths.ensure_root(root)
    with db.cursor(root) as conn:
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        assert str(mode).lower() == "wal"
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "captures" in tables
        assert "points" in tables
        fts = conn.execute("SELECT name FROM sqlite_master WHERE name='memories_fts'").fetchone()
        assert fts is not None
    assert (root / "capture-buffer").is_dir()
    assert (root / "memory").is_dir()
    assert (root / "exports").is_dir()
    assert oct(root.stat().st_mode & 0o777) == "0o700"


def test_private_write_mode(root: Path) -> None:
    target = root / "secret.txt"
    paths.ensure_root(root)
    paths.write_private_text(target, "hello")
    assert paths.file_mode(target) == 0o600


def test_flock_exclusive(root: Path) -> None:
    paths.ensure_root(root)
    lock_path = paths.model_build_lock(root)
    with exclusive_lock(lock_path, wait_seconds=0, blocking=False):
        assert lock_held(lock_path) is True
        try:
            with exclusive_lock(lock_path, wait_seconds=0, blocking=False):
                raise AssertionError("second lock should fail")
        except LockBusy:
            pass
    assert lock_held(lock_path) is False


def test_sqlite_fts5_available() -> None:
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE VIRTUAL TABLE t USING fts5(x)")
    conn.execute("INSERT INTO t(x) VALUES ('evidence linked memory')")
    row = conn.execute("SELECT x FROM t WHERE t MATCH 'memory'").fetchone()
    assert row[0] == "evidence linked memory"
    conn.close()
