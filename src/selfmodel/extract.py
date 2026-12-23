"""Deterministic heuristic extraction, with optional LLM enrichment."""

from __future__ import annotations

import re
from collections import Counter
from typing import Any

from .config import Config
from .llm import complete_json

WIKILINK_RE = re.compile(r"\[\[([^\]|#]+)(?:[|#][^\]]*)?\]\]")
TAG_RE = re.compile(r"(?:^|[\s(])#([A-Za-z][\w/-]{0,40})")
OWNER_RE = re.compile(
    r"\b(?:I am|I'm|My name is|my name is)\s+([A-Z][a-z]+(?:\s+[A-Z][a-z]+){0,3})"
)
FIRST_PERSON_RE = re.compile(r"\b(I|I'm|I've|I'd|my|me|mine)\b", re.IGNORECASE)
PROPER_RE = re.compile(r"\b([A-Z][a-z]+(?:\s+[A-Z][a-z]+){0,3})\b")
RELATION_PATTERNS = [
    (re.compile(r"\b(?:I|we)\s+work(?:s|ed)?\s+with\s+([A-Z][\w .'-]{1,40})", re.I), "works_with"),
    (re.compile(r"\b(?:I|we)\s+use(?:s|d)?\s+([A-Z][\w .'+#-]{1,40})", re.I), "uses"),
    (re.compile(r"\b(?:building|shipping|writing)\s+([A-Z][\w .'-]{1,40})", re.I), "works_on"),
    (re.compile(r"\bprefer(?:s|red)?\s+(.{3,60})", re.I), "prefers"),
]
STOP_PROPER = {
    "The",
    "This",
    "That",
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday",
    "January",
    "February",
    "March",
    "April",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
    "Notes",
    "Project",
    "Today",
}

DOMAIN_HINTS = {
    "work": {"project", "runtime", "code", "mcp", "cli", "build", "review", "ship"},
    "craft": {"write", "writing", "essay", "draft", "morning", "journal"},
    "health": {"run", "sleep", "walk", "health", "stretch", "rest"},
    "home": {"garden", "cook", "kitchen", "home", "plants"},
    "learning": {"read", "paper", "study", "learn", "course", "notes"},
    "collab": {"maya", "alex", "team", "meeting", "pair"},
}


def normalize_identity(value: str) -> str:
    return " ".join(value.replace("_", " ").split()).strip()


def extract_from_text(title: str, text: str, metadata: dict[str, Any] | None = None) -> dict[str, Any]:
    metadata = metadata or {}
    blob = f"{title}\n{text}"
    tags = [str(tag) for tag in metadata.get("tags") or TAG_RE.findall(blob)]
    links = [normalize_identity(item) for item in (metadata.get("wikilinks") or WIKILINK_RE.findall(blob))]
    entities: list[dict[str, str]] = []
    seen: set[str] = set()

    def add_entity(name: str, kind: str) -> None:
        ident = normalize_identity(name)
        key = ident.casefold()
        if not ident or key in seen or ident in STOP_PROPER:
            return
        seen.add(key)
        entities.append({"name": ident, "kind": kind})

    for link in links:
        add_entity(link, "topic")
    for match in PROPER_RE.findall(blob):
        kind = "person" if " " in match or match in {"Maya", "Alex", "Jordan"} else "topic"
        add_entity(match, kind)
    owner_aliases = [normalize_identity(item) for item in OWNER_RE.findall(blob)]
    relations = []
    for pattern, predicate in RELATION_PATTERNS:
        for match in pattern.findall(blob):
            target = normalize_identity(match.split(".")[0])
            if target:
                relations.append({"source": "self", "predicate": predicate, "target": target, "quote": match})
                add_entity(target, "person" if predicate == "works_with" else "topic")
    for link in links:
        relations.append({"source": "self", "predicate": "engaged_with", "target": link, "quote": link})
    facts = []
    for raw_line in blob.splitlines():
        line = raw_line.strip(" -*\t")
        if len(line) < 24:
            continue
        if FIRST_PERSON_RE.search(line) or line.lower().startswith(("prefer", "always", "never", "tend")):
            facts.append(line[:400])
    if not facts and text.strip():
        facts.append((title + ": " + text.strip().splitlines()[0])[:400])
    domain = infer_domain(title, text, tags)
    return {
        "tags": tags,
        "entities": entities,
        "relations": relations,
        "facts": facts[:12],
        "owner_aliases": owner_aliases,
        "domain": domain,
        "first_person": bool(FIRST_PERSON_RE.search(blob)),
    }


def infer_domain(title: str, text: str, tags: list[str]) -> str:
    blob = f"{title} {' '.join(tags)} {text}".casefold()
    scores = Counter()
    for domain, hints in DOMAIN_HINTS.items():
        for hint in hints:
            if hint in blob:
                scores[domain] += 1
    for tag in tags:
        folded = tag.casefold()
        if folded in DOMAIN_HINTS:
            scores[folded] += 2
        if folded in {"work", "project"}:
            scores["work"] += 2
        if folded in {"journal", "writing"}:
            scores["craft"] += 2
    if not scores:
        return "general"
    return scores.most_common(1)[0][0]


def maybe_llm_enrich(config: Config, title: str, text: str, base: dict[str, Any]) -> dict[str, Any]:
    if not config.llm_configured():
        return base
    payload = complete_json(
        config,
        "Extract personal-model facts as JSON with keys facts, entities, relations, domain. "
        "facts is a list of short first-person or owner-scoped statements. "
        "entities is a list of {name, kind}. relations is a list of {source, predicate, target}.",
        f"Title: {title}\n\n{text[:6000]}",
    )
    if not payload:
        return base
    merged = dict(base)
    if isinstance(payload.get("facts"), list):
        extra = [str(item).strip() for item in payload["facts"] if str(item).strip()]
        merged["facts"] = list(dict.fromkeys([*base.get("facts", []), *extra]))[:16]
    if isinstance(payload.get("entities"), list):
        entities = list(base.get("entities") or [])
        seen = {item["name"].casefold() for item in entities}
        for item in payload["entities"]:
            if not isinstance(item, dict):
                continue
            name = normalize_identity(str(item.get("name") or ""))
            if name and name.casefold() not in seen:
                entities.append({"name": name, "kind": str(item.get("kind") or "topic")})
                seen.add(name.casefold())
        merged["entities"] = entities
    if payload.get("domain"):
        merged["domain"] = str(payload["domain"])
    return merged
