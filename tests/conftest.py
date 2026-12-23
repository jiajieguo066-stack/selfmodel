from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture()
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    data = tmp_path / "selfmodel-root"
    monkeypatch.setenv("SELFMODEL_ROOT", str(data))
    monkeypatch.delenv("SELFMODEL_LOCAL_API_TOKEN", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    return data


@pytest.fixture()
def sample_notes() -> Path:
    return Path(__file__).resolve().parents[1] / "examples" / "sample_notes"
