"""Optional OpenAI-compatible and Anthropic clients with heuristic fallback."""

from __future__ import annotations

import json
from typing import Any

import httpx

from . import envfile
from .config import Config, default_key_env


class LLMError(RuntimeError):
    """Provider call failed."""


def status(config: Config) -> dict[str, Any]:
    key_name = config.llm.api_key_env or default_key_env(config.llm.protocol or "openai")
    present = bool(envfile.get_secret(key_name, config.root))
    return {
        "configured": config.llm_configured(),
        "provider": config.llm.provider or None,
        "protocol": config.llm.protocol or None,
        "model": config.llm.model or None,
        "base_url": config.llm.base_url or None,
        "api_key_env": key_name,
        "credential_present": present,
        "mode": "llm" if config.llm_configured() else "heuristic",
    }


def complete(config: Config, system: str, user: str, *, timeout: float = 30.0) -> str:
    if not config.llm_configured():
        raise LLMError("no LLM provider configured")
    protocol = config.llm.protocol
    key_name = config.llm.api_key_env or default_key_env(protocol)
    api_key = envfile.get_secret(key_name, config.root)
    if protocol == "anthropic":
        return _anthropic(config, api_key, system, user, timeout)
    return _openai(config, api_key, system, user, timeout)


def _openai(config: Config, api_key: str, system: str, user: str, timeout: float) -> str:
    base = (config.llm.base_url or "https://api.openai.com/v1").rstrip("/")
    url = f"{base}/chat/completions"
    payload = {
        "model": config.llm.model,
        "temperature": 0,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
    }
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    try:
        response = httpx.post(url, headers=headers, json=payload, timeout=timeout)
        response.raise_for_status()
        data = response.json()
        return str(data["choices"][0]["message"]["content"])
    except Exception as exc:  # noqa: BLE001
        raise LLMError(str(exc)) from exc


def _anthropic(config: Config, api_key: str, system: str, user: str, timeout: float) -> str:
    base = (config.llm.base_url or "https://api.anthropic.com").rstrip("/")
    url = f"{base}/v1/messages"
    payload = {
        "model": config.llm.model,
        "max_tokens": 1200,
        "temperature": 0,
        "system": system,
        "messages": [{"role": "user", "content": user}],
    }
    headers = {
        "x-api-key": api_key,
        "anthropic-version": "2023-06-01",
        "Content-Type": "application/json",
    }
    try:
        response = httpx.post(url, headers=headers, json=payload, timeout=timeout)
        response.raise_for_status()
        data = response.json()
        parts = data.get("content") or []
        texts = [part.get("text", "") for part in parts if isinstance(part, dict)]
        return "\n".join(texts).strip()
    except Exception as exc:  # noqa: BLE001
        raise LLMError(str(exc)) from exc


def complete_json(config: Config, system: str, user: str) -> dict[str, Any] | None:
    try:
        text = complete(config, system, user)
    except LLMError:
        return None
    text = text.strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.startswith("json"):
            text = text[4:]
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start < 0 or end < 0:
            return None
        try:
            data = json.loads(text[start : end + 1])
        except json.JSONDecodeError:
            return None
    return data if isinstance(data, dict) else None
