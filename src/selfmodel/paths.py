"""Filesystem layout for the owner-local SelfModel data root."""

from __future__ import annotations

import os
import stat
from pathlib import Path

DEFAULT_ROOT_NAME = ".selfmodel"
ROOT_ENV = "SELFMODEL_ROOT"


def data_root() -> Path:
    override = os.environ.get(ROOT_ENV, "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return (Path.home() / DEFAULT_ROOT_NAME).resolve()


def ensure_root(root: Path | None = None) -> Path:
    target = root or data_root()
    target.mkdir(parents=True, exist_ok=True)
    os.chmod(target, 0o700)
    for name in ("capture-buffer", "memory", "exports"):
        child = target / name
        child.mkdir(parents=True, exist_ok=True)
        os.chmod(child, 0o700)
    return target


def capture_buffer_dir(root: Path | None = None) -> Path:
    return (root or data_root()) / "capture-buffer"


def memory_dir(root: Path | None = None) -> Path:
    return (root or data_root()) / "memory"


def exports_dir(root: Path | None = None) -> Path:
    return (root or data_root()) / "exports"


def index_db(root: Path | None = None) -> Path:
    return (root or data_root()) / "index.db"


def model_build_manifest(root: Path | None = None) -> Path:
    return (root or data_root()) / "model-build.json"


def human_md(root: Path | None = None) -> Path:
    return (root or data_root()) / "HUMAN.md"


def runtime_state(root: Path | None = None) -> Path:
    return (root or data_root()) / ".runtime-state.json"


def daemon_lock(root: Path | None = None) -> Path:
    return (root or data_root()) / ".daemon.lock"


def model_build_lock(root: Path | None = None) -> Path:
    return (root or data_root()) / "model-build.lock"


def config_file(root: Path | None = None) -> Path:
    return (root or data_root()) / "config.toml"


def env_file(root: Path | None = None) -> Path:
    return (root or data_root()) / "env"


def write_private_bytes(path: Path, payload: bytes, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    try:
        os.write(fd, payload)
        os.fsync(fd)
    finally:
        os.close(fd)
    os.chmod(tmp, mode)
    os.replace(tmp, path)
    os.chmod(path, mode)


def write_private_text(path: Path, text: str, mode: int = 0o600) -> None:
    write_private_bytes(path, text.encode("utf-8"), mode=mode)


def file_mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)
