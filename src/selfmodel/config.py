"""Runtime configuration loaded from config.toml plus the owner env file."""

from __future__ import annotations

import hashlib
import json
import tomllib
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from . import envfile, paths

DEFAULT_CONFIG = """# SelfModel owner-local configuration
[runtime]
host = "127.0.0.1"
port = 8742

[timeline]
window_minutes = 1

[session]
gap_minutes = 5
soft_cut_minutes = 3
max_session_hours = 2

[llm]
provider = ""
protocol = ""
model = ""
base_url = ""
api_key_env = ""

[mcp]
host = "127.0.0.1"
port = 8742
"""


@dataclass
class RuntimeConfig:
    host: str = "127.0.0.1"
    port: int = 8742


@dataclass
class TimelineConfig:
    window_minutes: int = 1


@dataclass
class SessionConfig:
    gap_minutes: int = 5
    soft_cut_minutes: int = 3
    max_session_hours: int = 2


@dataclass
class LLMConfig:
    provider: str = ""
    protocol: str = ""
    model: str = ""
    base_url: str = ""
    api_key_env: str = ""


@dataclass
class MCPConfig:
    host: str = "127.0.0.1"
    port: int = 8742


@dataclass
class Config:
    runtime: RuntimeConfig = field(default_factory=RuntimeConfig)
    timeline: TimelineConfig = field(default_factory=TimelineConfig)
    session: SessionConfig = field(default_factory=SessionConfig)
    llm: LLMConfig = field(default_factory=LLMConfig)
    mcp: MCPConfig = field(default_factory=MCPConfig)
    root: Path = field(default_factory=paths.data_root)

    def llm_configured(self) -> bool:
        if not (self.llm.provider and self.llm.protocol and self.llm.model):
            return False
        key_name = self.llm.api_key_env or default_key_env(self.llm.protocol)
        return bool(envfile.get_secret(key_name, self.root))

    def config_hash(self) -> str:
        payload = {
            "runtime": asdict(self.runtime),
            "timeline": asdict(self.timeline),
            "session": asdict(self.session),
            "llm": {
                "provider": self.llm.provider,
                "protocol": self.llm.protocol,
                "model": self.llm.model,
                "base_url": self.llm.base_url,
                "api_key_env": self.llm.api_key_env,
            },
            "mcp": asdict(self.mcp),
        }
        blob = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(blob).hexdigest()


def default_key_env(protocol: str) -> str:
    if protocol == "anthropic":
        return "ANTHROPIC_API_KEY"
    return "OPENAI_API_KEY"


def ensure_config(root: Path | None = None) -> Path:
    target_root = paths.ensure_root(root)
    path = paths.config_file(target_root)
    if not path.exists():
        paths.write_private_text(path, DEFAULT_CONFIG, mode=0o600)
    envfile.ensure_local_token(target_root)
    return path


def _section(data: dict[str, Any], name: str) -> dict[str, Any]:
    value = data.get(name) or {}
    return value if isinstance(value, dict) else {}


def load(root: Path | None = None) -> Config:
    target_root = paths.ensure_root(root)
    ensure_config(target_root)
    raw = tomllib.loads(paths.config_file(target_root).read_text(encoding="utf-8"))
    runtime = _section(raw, "runtime")
    timeline = _section(raw, "timeline")
    session = _section(raw, "session")
    llm = _section(raw, "llm")
    mcp = _section(raw, "mcp")
    return Config(
        runtime=RuntimeConfig(
            host=str(runtime.get("host") or "127.0.0.1"),
            port=int(runtime.get("port") or 8742),
        ),
        timeline=TimelineConfig(window_minutes=max(1, int(timeline.get("window_minutes") or 1))),
        session=SessionConfig(
            gap_minutes=max(1, int(session.get("gap_minutes") or 5)),
            soft_cut_minutes=max(1, int(session.get("soft_cut_minutes") or 3)),
            max_session_hours=max(1, int(session.get("max_session_hours") or 2)),
        ),
        llm=LLMConfig(
            provider=str(llm.get("provider") or ""),
            protocol=str(llm.get("protocol") or ""),
            model=str(llm.get("model") or ""),
            base_url=str(llm.get("base_url") or ""),
            api_key_env=str(llm.get("api_key_env") or ""),
        ),
        mcp=MCPConfig(
            host=str(mcp.get("host") or "127.0.0.1"),
            port=int(mcp.get("port") or 8742),
        ),
        root=target_root,
    )


def save_llm(config: Config) -> None:
    text = paths.config_file(config.root).read_text(encoding="utf-8")
    # Rewrite only the [llm] table while preserving the rest of the file.
    lines = text.splitlines()
    out: list[str] = []
    in_llm = False
    replaced = False
    llm_block = [
        "[llm]",
        f'provider = "{config.llm.provider}"',
        f'protocol = "{config.llm.protocol}"',
        f'model = "{config.llm.model}"',
        f'base_url = "{config.llm.base_url}"',
        f'api_key_env = "{config.llm.api_key_env}"',
    ]
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            if in_llm:
                in_llm = False
            if stripped == "[llm]":
                if not replaced:
                    out.extend(llm_block)
                    replaced = True
                in_llm = True
                continue
        if in_llm:
            continue
        out.append(line)
    if not replaced:
        if out and out[-1] != "":
            out.append("")
        out.extend(llm_block)
    paths.write_private_text(paths.config_file(config.root), "\n".join(out) + "\n", mode=0o600)
