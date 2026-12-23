"""Loopback REST API, MCP HTTP transport, and /model viewer."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

from . import __version__, capture, db, evidence, mcp_server, mcp_tools, model, paths
from .auth import (
    consume_capability,
    issue_capability,
    local_token,
    require_auth,
    require_loopback,
)
from .config import load
from .runtime import read_runtime_state
from .writer import correct_memory, remember

VIEWER_DIR = Path(__file__).resolve().parent / "viewer"


class IngestBody(BaseModel):
    device: str = "local"
    source_app: str = "unknown"
    event_kind: str = "observation"
    title: str = ""
    text: str = ""
    occurred_at: str | None = None
    sensitivity: str = "normal"
    metadata: dict[str, Any] = Field(default_factory=dict)


class RememberBody(BaseModel):
    content: str
    tags: list[str] = Field(default_factory=list)
    file_name: str = "user-profile.md"


class CorrectBody(BaseModel):
    correction: str = ""
    target_id: str | None = None
    replacement: str | None = None
    revoke: bool = False


def create_app() -> FastAPI:
    app = FastAPI(title="SelfModel", version=__version__, docs_url=None, redoc_url=None)

    @app.middleware("http")
    async def loopback_guard(request: Request, call_next):
        try:
            require_loopback(request)
        except HTTPException as exc:
            return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
        return await call_next(request)

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {"ok": True, "status": "ok", "service": "selfmodel", "version": __version__}

    @app.get("/status")
    def status(request: Request) -> dict[str, Any]:
        require_auth(request)
        cfg = load()
        with db.cursor(cfg.root) as conn:
            model_info = model.model_status(conn, cfg.root)
            captures = conn.execute("SELECT COUNT(*) AS n FROM captures").fetchone()["n"]
            memories = conn.execute("SELECT COUNT(*) AS n FROM memories").fetchone()["n"]
        return {
            "ok": True,
            "runtime": read_runtime_state(cfg.root),
            "model": model_info,
            "captures": captures,
            "memories": memories,
            "llm": {
                "configured": cfg.llm_configured(),
                "provider": cfg.llm.provider or None,
                "model": cfg.llm.model or None,
            },
        }

    @app.post("/ingest")
    def ingest(body: IngestBody, request: Request) -> dict[str, Any]:
        require_auth(request, allow_session=False)
        try:
            stored = capture.ingest_observation(body.model_dump())
        except capture.IngestError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "capture": stored}

    @app.post("/auth/browser-bootstrap")
    def browser_bootstrap(request: Request) -> dict[str, Any]:
        require_auth(request, allow_session=False)
        cap = issue_capability()
        cfg = load()
        url = f"http://{cfg.runtime.host}:{cfg.runtime.port}/model/session?cap={cap}"
        return {"ok": True, "url": url, "expires_in": 60}

    @app.get("/model/session")
    def model_session(cap: str, request: Request):
        require_loopback(request)
        session = consume_capability(cap)
        if not session:
            raise HTTPException(status_code=401, detail="capability expired or already used")
        response = RedirectResponse(url="/model", status_code=303)
        response.set_cookie(
            "selfmodel_viewer",
            session,
            httponly=True,
            samesite="strict",
            max_age=8 * 3600,
            path="/",
        )
        return response

    @app.get("/model")
    def model_viewer(request: Request):
        require_auth(request)
        index = VIEWER_DIR / "index.html"
        return FileResponse(index, media_type="text/html")

    @app.get("/model/assets/{name}")
    def model_assets(name: str, request: Request):
        require_auth(request)
        path = (VIEWER_DIR / name).resolve()
        if VIEWER_DIR not in path.parents and path != VIEWER_DIR:
            raise HTTPException(status_code=404, detail="not found")
        if not path.exists():
            raise HTTPException(status_code=404, detail="not found")
        media = "text/css" if path.suffix == ".css" else "application/javascript"
        return FileResponse(path, media_type=media)

    @app.get("/model/graph")
    def model_graph(request: Request, as_of: str | None = None) -> dict[str, Any]:
        require_auth(request)
        cfg = load()
        with db.cursor(cfg.root) as conn:
            snapshot = model.build_live_snapshot(conn, redact=False, root=cfg.root)
        if as_of:
            snapshot = _slice_as_of(snapshot, as_of)
        return {"ok": True, "model": snapshot}

    @app.get("/model/evidence")
    def model_evidence(request: Request, ref: str, as_of: str | None = None) -> dict[str, Any]:
        require_auth(request)
        with db.cursor() as conn:
            return evidence.resolve_evidence(conn, ref, as_of=as_of)

    @app.get("/model/human")
    def model_human(request: Request) -> dict[str, Any]:
        require_auth(request)
        path = paths.human_md()
        text = path.read_text(encoding="utf-8") if path.exists() else ""
        return {"ok": True, "path": str(path), "markdown": text, "managed": model.is_managed_human(path) if path.exists() else False}

    @app.get("/model/search")
    def model_search(request: Request, q: str) -> dict[str, Any]:
        require_auth(request)
        payload = mcp_tools.search(q, include_chains=False)
        return {"ok": True, **__import__("json").loads(payload)}

    @app.post("/model/remember")
    def model_remember(body: RememberBody, request: Request) -> dict[str, Any]:
        require_auth(request)
        with db.cursor() as conn:
            record = remember(conn, body.content, tags=body.tags, file_name=body.file_name)
        return {"ok": True, "memory": record}

    @app.post("/model/correct")
    def model_correct(body: CorrectBody, request: Request) -> dict[str, Any]:
        require_auth(request)
        with db.cursor() as conn:
            result = correct_memory(
                conn,
                target_id=body.target_id,
                replacement=body.replacement,
                revoke=body.revoke,
                correction=body.correction,
            )
        return result

    @app.post("/mcp")
    async def mcp_http(request: Request):
        require_auth(request, allow_session=False)
        payload = await request.json()
        if isinstance(payload, list):
            responses = [mcp_server.handle_rpc(item) for item in payload]
            return JSONResponse([item for item in responses if item is not None])
        response = mcp_server.handle_rpc(payload)
        if response is None:
            return JSONResponse({"ok": True})
        return JSONResponse(response)

    return app


def _slice_as_of(snapshot: dict[str, Any], as_of: str) -> dict[str, Any]:
    sliced = dict(snapshot)
    points = []
    for point in snapshot.get("points") or []:
        start = point.get("valid_from") or point.get("occurred_at") or point.get("created_at") or ""
        end = point.get("valid_until")
        if start and start > as_of:
            continue
        if end and end <= as_of:
            continue
        points.append(point)
    sliced["points"] = points
    return sliced


app = create_app()
