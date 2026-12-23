"""Daemon lifecycle and runtime-state receipts."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx

from . import paths
from .config import load
from .locks import lock_held
from .timeutil import isoformat, utcnow


def write_runtime_state(root: Path, payload: dict[str, Any]) -> None:
    paths.write_private_text(paths.runtime_state(root), json.dumps(payload, indent=2) + "\n")


def read_runtime_state(root: Path | None = None) -> dict[str, Any]:
    path = paths.runtime_state(root)
    if not path.exists():
        return {"status": "stopped"}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {"status": "unknown"}


def daemon_running(root: Path | None = None) -> bool:
    return lock_held(paths.daemon_lock(root))


def start_daemon(*, foreground: bool = False) -> dict[str, Any]:
    cfg = load()
    if daemon_running(cfg.root) and not foreground:
        return {"ok": True, "already_running": True, "url": _base_url(cfg)}
    if foreground:
        return _serve_forever(cfg)
    log_path = cfg.root / "daemon.log"
    handle = open(log_path, "ab")
    proc = subprocess.Popen(
        [sys.executable, "-m", "selfmodel.runtime", "--serve"],
        stdout=handle,
        stderr=handle,
        start_new_session=True,
        env=os.environ.copy(),
    )
    deadline = time.time() + 10
    while time.time() < deadline:
        try:
            response = httpx.get(_base_url(cfg) + "/health", timeout=0.4)
            if response.status_code == 200:
                return {"ok": True, "pid": proc.pid, "url": _base_url(cfg)}
        except Exception:
            time.sleep(0.1)
    return {"ok": False, "pid": proc.pid, "error": "daemon did not become healthy"}


def stop_daemon() -> dict[str, Any]:
    cfg = load()
    state = read_runtime_state(cfg.root)
    pid = state.get("pid")
    if not pid:
        return {"ok": True, "stopped": False, "reason": "not running"}
    try:
        os.kill(int(pid), signal.SIGTERM)
    except OSError as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": True, "stopped": True, "pid": pid}


def _base_url(cfg) -> str:
    return f"http://{cfg.runtime.host}:{cfg.runtime.port}"


def _serve_forever(cfg) -> dict[str, Any]:
    import uvicorn

    from .http_app import create_app
    from .locks import exclusive_lock

    with exclusive_lock(paths.daemon_lock(cfg.root), wait_seconds=0, blocking=False):
        write_runtime_state(
            cfg.root,
            {
                "status": "running",
                "pid": os.getpid(),
                "generation": isoformat(utcnow()),
                "host": cfg.runtime.host,
                "port": cfg.runtime.port,
                "started_at": isoformat(utcnow()),
            },
        )
        uvicorn.run(
            create_app(),
            host=cfg.runtime.host,
            port=cfg.runtime.port,
            log_level="warning",
        )
    write_runtime_state(cfg.root, {"status": "stopped", "stopped_at": isoformat(utcnow())})
    return {"ok": True}


def main() -> None:
    if "--serve" in sys.argv:
        cfg = load()
        _serve_forever(cfg)


if __name__ == "__main__":
    main()
