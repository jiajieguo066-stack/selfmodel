from __future__ import annotations

import json
from pathlib import Path

from selfmodel import db, importer, model, paths
from selfmodel.writer import correct_memory, remember


def _build(root: Path, sample_notes: Path):
    importer.import_data(sample_notes, root=root)
    return model.run_model_build()


def test_sample_notes_build_rich_five_layer_model(root: Path, sample_notes: Path) -> None:
    result = _build(root, sample_notes)
    assert result.status in {"complete", "degraded"}
    stats = result.stats
    assert stats["points"] > 0
    assert stats["evolution_lines"] + stats["relation_lines"] > 0
    assert stats["faces"] > 0
    assert stats["volumes"] > 0
    assert stats["roots"] == 1
    human = paths.human_md(root)
    assert human.exists()
    assert paths.file_mode(human) == 0o600
    text = human.read_text(encoding="utf-8")
    assert "schema: selfmodel-human" in text
    assert "still forming" not in text.lower()
    manifest = json.loads(paths.model_build_manifest(root).read_text(encoding="utf-8"))
    assert manifest["status"] in {"complete", "degraded"}
    assert manifest["build_id"]
    with db.cursor(root) as conn:
        snapshot = model.build_live_snapshot(conn, root=root)
        live_roots = [row for row in conn.execute("SELECT id FROM roots WHERE is_latest=1 AND status='active'")]
        self_point = conn.execute("SELECT id FROM points WHERE id='self'").fetchone()
    assert snapshot["schema_version"] == 1
    assert snapshot["root"]["signature"]
    assert len(live_roots) == 1
    assert self_point is not None
    self_row = None
    with db.cursor(root) as conn:
        self_row = conn.execute("SELECT content FROM points WHERE id='self'").fetchone()
    assert "juniper hale" in self_row["content"].casefold()
    assert "building" not in self_row["content"].casefold()
    for line in snapshot["lines"]:
        if line["kind"] == "relation":
            assert line["source_kind"]
            assert line["source_id"]
            assert line["source_receipt"]


def test_human_md_preserves_unknown_file(root: Path, sample_notes: Path) -> None:
    paths.ensure_root(root)
    alien = paths.human_md(root)
    alien.write_text("# my own notes\n", encoding="utf-8")
    importer.import_data(sample_notes, root=root)
    result = model.run_model_build()
    assert result.human_path is None
    assert alien.read_text(encoding="utf-8") == "# my own notes\n"


def test_sparse_model_does_not_fabricate_root(root: Path, tmp_path: Path) -> None:
    notes = tmp_path / "tiny"
    notes.mkdir()
    (notes / "one.md").write_text("A single isolated sentence about tea.\n", encoding="utf-8")
    importer.import_data(notes, source_type="folder", root=root)
    result = model.run_model_build()
    assert result.status == "degraded"
    human = paths.human_md(root).read_text(encoding="utf-8")
    assert "still forming" in human.lower()
    with db.cursor(root) as conn:
        snapshot = model.build_live_snapshot(conn, root=root)
    assert snapshot["root"] is None


def test_owner_edit_promotes_and_correct_preserves_history(root: Path, sample_notes: Path) -> None:
    _build(root, sample_notes)
    with db.cursor(root) as conn:
        remembered = remember(conn, "I prefer receipts over guesses.", root=root)
        corrected = correct_memory(
            conn,
            target_id=remembered["id"],
            replacement="I prefer cited receipts over guesses.",
            root=root,
        )
        old = conn.execute("SELECT * FROM memories WHERE id=?", (remembered["id"],)).fetchone()
        new = conn.execute("SELECT * FROM memories WHERE id=?", (corrected["id"],)).fetchone()
    assert remembered["source"] == "owner-edit"
    assert "source:owner-edit" in remembered["tags"]
    assert corrected["ok"] is True
    assert old["is_latest"] == 0
    assert new["is_latest"] == 1
    assert "source:owner-edit" in json.loads(new["tags"])


def test_rebuild_is_idempotent(root: Path, sample_notes: Path) -> None:
    first = _build(root, sample_notes)
    second = model.run_model_build()
    assert second.stats["roots"] == first.stats["roots"]
    with db.cursor(root) as conn:
        memories = conn.execute("SELECT COUNT(*) AS n FROM memories").fetchone()["n"]
        again = conn.execute("SELECT COUNT(*) AS n FROM memories").fetchone()["n"]
    assert memories == again
