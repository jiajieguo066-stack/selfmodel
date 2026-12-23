from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from selfmodel.envfile import ensure_local_token
from selfmodel.http_app import create_app
from selfmodel import importer, model


def _client(root: Path) -> tuple[TestClient, str]:
    token = ensure_local_token(root)
    return TestClient(create_app(), base_url="http://127.0.0.1"), token


def test_health_is_public_and_other_routes_need_auth(root: Path) -> None:
    client, token = _client(root)
    health = client.get("/health")
    assert health.status_code == 200
    assert health.json()["ok"] is True
    denied = client.get("/status")
    assert denied.status_code == 401
    ok = client.get("/status", headers={"Authorization": f"Bearer {token}"})
    assert ok.status_code == 200


def test_ingest_graph_human_and_viewer(root: Path, sample_notes: Path) -> None:
    client, token = _client(root)
    headers = {"Authorization": f"Bearer {token}"}
    ingest = client.post(
        "/ingest",
        headers=headers,
        json={
            "device": "laptop",
            "source_app": "Notes",
            "event_kind": "observation",
            "title": "Live note",
            "text": "I prefer loopback ingest.",
            "occurred_at": "2026-12-01T12:00:00+00:00",
            "sensitivity": "private",
            "metadata": {},
        },
    )
    assert ingest.status_code == 200
    importer.import_data(sample_notes, root=root)
    model.run_model_build()
    graph = client.get("/model/graph", headers=headers)
    assert graph.status_code == 200
    body = graph.json()["model"]
    assert body["schema_version"] == 1
    assert body["points"]
    evidence = client.get("/model/evidence", headers=headers, params={"ref": body["points"][0]["id"]})
    assert evidence.status_code == 200
    assert "sources" in evidence.json()
    human = client.get("/model/human", headers=headers)
    assert human.status_code == 200
    assert "HUMAN.md" in human.json()["markdown"]
    viewer = client.get("/model", headers=headers)
    assert viewer.status_code == 200
    assert b"SelfModel" in viewer.content
    css = client.get("/model/assets/style.css", headers=headers)
    js = client.get("/model/assets/app.js", headers=headers)
    assert css.status_code == 200
    assert js.status_code == 200


def test_browser_capability_does_not_put_bearer_in_model_url(root: Path) -> None:
    client, token = _client(root)
    boot = client.post("/auth/browser-bootstrap", headers={"Authorization": f"Bearer {token}"})
    assert boot.status_code == 200
    url = boot.json()["url"]
    assert "Bearer" not in url
    assert token not in url
    cap = url.split("cap=", 1)[1]
    session = client.get(f"/model/session?cap={cap}", follow_redirects=False)
    assert session.status_code == 303
    reused = client.get(f"/model/session?cap={cap}", follow_redirects=False)
    assert reused.status_code == 401
    viewer = client.get("/model")
    assert viewer.status_code == 200


def test_mcp_http_requires_bearer(root: Path, sample_notes: Path) -> None:
    client, token = _client(root)
    importer.import_data(sample_notes, root=root)
    model.run_model_build()
    denied = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert denied.status_code == 401
    listed = client.post(
        "/mcp",
        headers={"Authorization": f"Bearer {token}"},
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
    )
    assert listed.status_code == 200
    names = {tool["name"] for tool in listed.json()["result"]["tools"]}
    assert "get_model_snapshot" in names


def test_rejects_non_loopback_host(root: Path) -> None:
    client, _token = _client(root)
    response = client.get("/health", headers={"Host": "example.com"})
    assert response.status_code == 403
