from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from typer.testing import CliRunner

from selfmodel.cli import app

runner = CliRunner()


def test_cli_import_build_status_export(root: Path, sample_notes: Path) -> None:
    imported = runner.invoke(app, ["import-data", str(sample_notes)])
    assert imported.exit_code == 0, imported.output
    built = runner.invoke(app, ["model", "build"])
    assert built.exit_code == 0, built.output
    status = runner.invoke(app, ["model", "status"])
    assert status.exit_code == 0, status.output
    assert "points=" in status.output
    exported = runner.invoke(app, ["model", "export", "--out", str(root / "out.json")])
    assert exported.exit_code == 0, exported.output
    payload = json.loads((root / "out.json").read_text(encoding="utf-8"))
    assert payload["schema_version"] == 1
    human = root / "HUMAN.md"
    assert human.exists()


def test_llm_status_defaults_to_heuristic(root: Path) -> None:
    result = runner.invoke(app, ["llm", "status"])
    assert result.exit_code == 0, result.output
    assert "heuristic" in result.output


def test_install_mcp_json(root: Path, tmp_path: Path, monkeypatch) -> None:
    target = tmp_path / "selfmodel-mcp.json"
    result = runner.invoke(app, ["install", "mcp-json", "--filename", str(target)])
    assert result.exit_code == 0, result.output
    payload = json.loads(target.read_text(encoding="utf-8"))
    assert payload["mcpServers"]["selfmodel"]["args"] == ["mcp"]
