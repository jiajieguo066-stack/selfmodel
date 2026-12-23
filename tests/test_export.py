from __future__ import annotations

import json
from pathlib import Path

from selfmodel import db, importer, model, paths
from selfmodel.redact import redact_text
from selfmodel.writer import remember


def test_redactor_masks_secrets_and_paths() -> None:
    text = "token sk-abcdefghijklmnopqrstuvwxyz1234 mail me at owner@example.com path /home/juniper/notes"
    redacted, counts = redact_text(text)
    assert "sk-abcdefghijklmnopqrstuvwxyz1234" not in redacted
    assert "owner@example.com" not in redacted
    assert "/home/juniper" not in redacted
    assert counts


def test_export_is_redacted_atomic_and_private(root: Path, sample_notes: Path) -> None:
    importer.import_data(sample_notes, root=root)
    model.run_model_build()
    with db.cursor(root) as conn:
        remember(conn, "Contact owner@example.com or open /home/juniper/private", root=root)
        out = root / "exports" / "snap.json"
        path = model.export_snapshot(conn, out_path=out, raw=False, root=root)
        raw_path = model.export_snapshot(conn, out_path=root / "exports" / "raw.json", raw=True, root=root)
    assert paths.file_mode(path) == 0o600
    payload = json.loads(path.read_text(encoding="utf-8"))
    blob = json.dumps(payload)
    assert "owner@example.com" not in blob
    assert "/home/juniper" not in blob
    raw = json.loads(raw_path.read_text(encoding="utf-8"))
    assert raw["schema_version"] == 1
    assert payload["build"]["build_id"]
    assert payload["build"]["build_id"] != "[REDACTED]"
    assert payload["stats"]["redactions"]
