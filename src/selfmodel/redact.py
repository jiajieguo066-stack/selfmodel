"""Deterministic secret, PII, and path scrubber."""

from __future__ import annotations

import re
from typing import Any

PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("api_key", re.compile(r"\b(?:sk|pk|rk)-[A-Za-z0-9_\-]{16,}")),
    ("api_key", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}")),
    ("api_key", re.compile(r"\bAKIA[0-9A-Z]{12,}")),
    ("api_key", re.compile(r"\bAIza[0-9A-Za-z_\-]{30,}")),
    ("api_key", re.compile(r"\bxox[baprs]-[0-9A-Za-z\-]{10,}")),
    ("token", re.compile(r"(?i)\b(?:bearer|authorization)\s*[:=]?\s+[A-Za-z0-9._\-]{16,}")),
    ("token", re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}")),
    ("password", re.compile(r"(?i)\b(?:password|passwd|pwd|secret|token|api[_\-]?key)\b\s*[:=]\s*\S+")),
    ("email", re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")),
    ("phone", re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")),
    ("phone", re.compile(r"(?<!\d)\+\d[\d\s\-]{9,18}\d(?!\d)")),
    ("card_or_id", re.compile(r"(?<!\d)(?:\d[ \-]?){13,19}(?!\d)")),
    ("home_path", re.compile(r"/(?:Users|home)/[^/\s]+(?:/[^\s]*)?")),
    ("abs_path", re.compile(r"(?<![\w:])/(?:agent|tmp|var|opt|usr|etc|private)(?:/[^\s\"']+)+")),
    (
        "high_entropy",
        re.compile(r"\b(?=[A-Za-z0-9+/]*[A-Za-z])(?=[A-Za-z0-9+/]*\d)[A-Za-z0-9+/]{40,}={0,2}"),
    ),
]
MASK = "[REDACTED]"
IDENTIFIER_KEYS = {
    "id",
    "receipt",
    "build_id",
    "config_hash",
    "source_id",
    "source_receipt",
    "supersedes",
    "superseded_by",
    "parent_id",
    "file_name",
    "schema_version",
    "projection_schema_version",
}


def redact_text(text: str) -> tuple[str, dict[str, int]]:
    counts: dict[str, int] = {}
    redacted = text
    for category, pattern in PATTERNS:
        matches = pattern.findall(redacted)
        if matches:
            counts[category] = counts.get(category, 0) + len(matches)
            redacted = pattern.sub(MASK, redacted)
    return redacted, counts


def redact_value(value: Any, counts: dict[str, int] | None = None, key: str | None = None) -> Any:
    tally = counts if counts is not None else {}
    if isinstance(value, str):
        if key in IDENTIFIER_KEYS or (key or "").endswith("_hash") or (key or "").endswith("_id"):
            return value
        redacted, hits = redact_text(value)
        for hit_key, amount in hits.items():
            tally[hit_key] = tally.get(hit_key, 0) + amount
        return redacted
    if isinstance(value, list):
        return [redact_value(item, tally, key=key) for item in value]
    if isinstance(value, dict):
        return {child_key: redact_value(item, tally, key=child_key) for child_key, item in value.items()}
    return value
