"""flock helpers for daemon, model-build, and shared runtime access."""

from __future__ import annotations

import fcntl
import os
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO

from . import paths


class LockBusy(RuntimeError):
    """Raised when an exclusive lock cannot be acquired in time."""


def open_lock_file(path: Path) -> BinaryIO:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    os.chmod(path, 0o600)
    return os.fdopen(fd, "a+b")


@contextmanager
def exclusive_lock(
    path: Path,
    *,
    wait_seconds: float = 30.0,
    blocking: bool = True,
) -> Iterator[BinaryIO]:
    handle = open_lock_file(path)
    deadline = time.monotonic() + max(wait_seconds, 0.0)
    flags = fcntl.LOCK_EX
    if not blocking or wait_seconds <= 0:
        flags |= fcntl.LOCK_NB
    try:
        while True:
            try:
                fcntl.flock(handle.fileno(), flags)
                break
            except BlockingIOError as exc:
                if not blocking or time.monotonic() >= deadline:
                    raise LockBusy(f"lock busy: {path}") from exc
                time.sleep(0.05)
                flags = fcntl.LOCK_EX | fcntl.LOCK_NB
        yield handle
    finally:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()


def lock_held(path: Path) -> bool:
    if not path.exists():
        return False
    handle = open_lock_file(path)
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return True
    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    handle.close()
    return False


@contextmanager
def daemon_lock(root: Path | None = None, *, wait_seconds: float = 0.0) -> Iterator[BinaryIO]:
    with exclusive_lock(paths.daemon_lock(root), wait_seconds=wait_seconds, blocking=wait_seconds > 0) as handle:
        yield handle


@contextmanager
def model_build_lock(
    root: Path | None = None,
    *,
    wait_seconds: float = 30.0,
    no_wait: bool = False,
) -> Iterator[BinaryIO]:
    with exclusive_lock(
        paths.model_build_lock(root),
        wait_seconds=0.0 if no_wait else wait_seconds,
        blocking=not no_wait,
    ) as handle:
        yield handle
