from __future__ import annotations

from pathlib import Path

from selfmodel import capture, db, importer, session, timeline
from selfmodel.pipeline import form_pending_state


def test_import_obsidian_vault_is_idempotent(root: Path, sample_notes: Path) -> None:
    first = importer.import_data(sample_notes, root=root)
    assert first.imported >= 10
    assert first.skipped >= 1
    assert first.source_type == "obsidian"
    second = importer.import_data(sample_notes, root=root)
    assert second.imported == 0
    assert second.unchanged == first.imported
    with db.cursor(root) as conn:
        captures = conn.execute("SELECT COUNT(*) AS n FROM captures").fetchone()["n"]
        blocks = conn.execute("SELECT COUNT(*) AS n FROM timeline_blocks").fetchone()["n"]
        sessions = conn.execute("SELECT COUNT(*) AS n FROM sessions").fetchone()["n"]
    assert captures == first.imported
    assert blocks >= 1
    assert sessions >= 2
    assert list((root / "capture-buffer").glob("*.json"))


def test_plain_folder_and_notion_parse(tmp_path: Path, root: Path) -> None:
    folder = tmp_path / "notes"
    folder.mkdir()
    (folder / "plain.md").write_text("# Hello\n\nI prefer local files.\n", encoding="utf-8")
    notion = tmp_path / "notion"
    notion.mkdir()
    (notion / "Plan aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa.md").write_text(
        "---\ntitle: Plan\ndate: 2026-11-01\n---\n\nI use Notion exports.\n",
        encoding="utf-8",
    )
    folder_result = importer.import_data(folder, source_type="folder", root=root)
    notion_result = importer.import_data(notion, source_type="notion", root=root)
    assert folder_result.imported == 1
    assert notion_result.imported == 1
    parsed = importer.parse_document(notion / "Plan aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa.md", "notion")
    assert parsed["title"] == "Plan"


def test_ingest_and_timeline_preserve_authored_text(root: Path) -> None:
    stored = capture.ingest_observation(
        {
            "device": "laptop",
            "source_app": "Notes",
            "event_kind": "edit",
            "title": "Draft",
            "text": 'user drafted "milk, eggs, flour"',
            "occurred_at": "2026-11-03T10:15:22+00:00",
            "sensitivity": "private",
            "metadata": {"window": "Draft"},
        },
        root=root,
    )
    assert stored["id"]
    form_pending_state(root)
    with db.cursor(root) as conn:
        blocks = timeline.list_blocks(conn, limit=10)
        sessions = session.list_sessions(conn)
    assert blocks
    joined = " ".join(entry for block in blocks for entry in block["entries"])
    assert "milk, eggs, flour" in joined
    assert sessions


def test_import_refuses_data_root(root: Path) -> None:
    importer.import_data  # keep import live
    root.mkdir(parents=True, exist_ok=True)
    try:
        importer.import_data(root, root=root)
        raise AssertionError("should refuse")
    except ValueError as exc:
        assert "data root" in str(exc)
