"""Loopback auth, bearer tokens, and short-lived viewer capabilities."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from typing import Any
from urllib.parse import urlparse

from fastapi import HTTPException, Request

from .envfile import TOKEN_KEY, ensure_local_token

LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
CAPABILITY_TTL_SECONDS = 60
SESSION_TTL_SECONDS = 8 * 3600

_capabilities: dict[str, float] = {}
_sessions: dict[str, float] = {}


def local_token() -> str:
    return ensure_local_token()


def host_allowed(host_header: str | None) -> bool:
    if not host_header:
        return False
    host = host_header.split("%", 1)[0].split(":", 1)[0].strip().lower()
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    return host in LOOPBACK_HOSTS


def origin_allowed(origin: str | None) -> bool:
    if not origin:
        return True
    parsed = urlparse(origin)
    return parsed.hostname in LOOPBACK_HOSTS


def extract_bearer(request: Request) -> str:
    header = request.headers.get("authorization") or ""
    if header.lower().startswith("bearer "):
        return header.split(" ", 1)[1].strip()
    return ""


def issue_capability() -> str:
    token = secrets.token_urlsafe(24)
    _capabilities[token] = time.time() + CAPABILITY_TTL_SECONDS
    return token


def consume_capability(token: str) -> str | None:
    expires = _capabilities.pop(token, None)
    if expires is None or expires < time.time():
        return None
    session = secrets.token_urlsafe(24)
    _sessions[session] = time.time() + SESSION_TTL_SECONDS
    return session


def session_valid(token: str | None) -> bool:
    if not token:
        return False
    expires = _sessions.get(token)
    if not expires:
        return False
    if expires < time.time():
        _sessions.pop(token, None)
        return False
    return True


def tokens_match(provided: str, expected: str) -> bool:
    if not provided or not expected:
        return False
    return hmac.compare_digest(provided, expected)


def require_loopback(request: Request) -> None:
    if not host_allowed(request.headers.get("host")):
        raise HTTPException(status_code=403, detail="loopback Host required")
    if not origin_allowed(request.headers.get("origin")):
        raise HTTPException(status_code=403, detail="loopback Origin required")


def require_auth(request: Request, *, allow_session: bool = True) -> None:
    require_loopback(request)
    expected = local_token()
    bearer = extract_bearer(request)
    if tokens_match(bearer, expected):
        return
    if allow_session:
        cookie = request.cookies.get("selfmodel_viewer")
        if session_valid(cookie):
            return
        query_cap = request.query_params.get("cap")
        if query_cap:
            # Query capabilities are exchanged by the dedicated route, not reused here.
            pass
    raise HTTPException(status_code=401, detail="bearer token required")


def fingerprint(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()[:12]
