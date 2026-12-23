"""Owner-only env file for local API tokens and LLM credentials."""

from __future__ import annotations

import os
import secrets
from pathlib import Path

from . import paths

TOKEN_KEY = "SELFMODEL_LOCAL_API_TOKEN"


def parse_env(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def load_env(root: Path | None = None) -> dict[str, str]:
    path = paths.env_file(root)
    if not path.exists():
        return {}
    return parse_env(path.read_text(encoding="utf-8"))


def write_env(values: dict[str, str], root: Path | None = None) -> Path:
    path = paths.env_file(root)
    lines = [f"{key}={values[key]}" for key in sorted(values)]
    paths.write_private_text(path, "\n".join(lines) + ("\n" if lines else ""), mode=0o600)
    return path


def ensure_local_token(root: Path | None = None) -> str:
    existing = os.environ.get(TOKEN_KEY, "").strip()
    values = load_env(root)
    token = existing or values.get(TOKEN_KEY, "").strip()
    if not token:
        token = secrets.token_urlsafe(32)
        values[TOKEN_KEY] = token
        write_env(values, root)
    elif TOKEN_KEY not in values:
        values[TOKEN_KEY] = token
        write_env(values, root)
    os.environ.setdefault(TOKEN_KEY, token)
    return token


def get_secret(name: str, root: Path | None = None) -> str:
    env_value = os.environ.get(name, "").strip()
    if env_value:
        return env_value
    return load_env(root).get(name, "").strip()


def set_secret(name: str, value: str, root: Path | None = None) -> None:
    values = load_env(root)
    values[name] = value
    write_env(values, root)
    os.environ[name] = value
