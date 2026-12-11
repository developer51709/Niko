"""The removed beta pull, and the supervisor-only restart that replaced it.

The owner's update page pulled files from a beta instance. That instance is
gone, so its routes are gone with it: only ``/api/updates/restart`` is left, and
only the supervisor may call it after ``niko update`` pulls the checkout.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from webapp.server import app as flask_app  # noqa: E402


def test_the_beta_pull_routes_are_gone():
    client = flask_app.test_client()

    assert client.get("/api/updates/manifest.json").status_code == 404
    assert (
        client.get("/api/updates/file", query_string={"path": "src/bot.py"}).status_code
        == 404
    )
    # A POST to a path only a catch-all GET route covers is 405, not 404; both
    # mean no route of that name exists any more.
    assert client.post("/api/updates/force", json={}).status_code in (404, 405)
    assert client.post("/api/updates/push", json={}).status_code in (404, 405)
    assert client.get("/api/owner/updates").status_code in (401, 403, 404)


def test_the_restart_route_needs_the_supervisor_token(monkeypatch):
    monkeypatch.setenv("NIKO_INTERNAL_TOKEN", "internal-secret")
    monkeypatch.delenv("NIKO_WEB_ROLE", raising=False)
    client = flask_app.test_client()

    assert client.post("/api/updates/restart", json={"delay": 0}).status_code == 404
    assert (
        client.post(
            "/api/updates/restart",
            json={"delay": 0},
            headers={"X-Supervisor-Token": "wrong"},
        ).status_code
        == 404
    )


def test_the_restart_route_is_hidden_in_the_dashboard_child(monkeypatch):
    monkeypatch.setenv("NIKO_INTERNAL_TOKEN", "internal-secret")
    monkeypatch.setenv("NIKO_WEB_ROLE", "1")
    client = flask_app.test_client()

    response = client.post(
        "/api/updates/restart",
        json={"delay": 0},
        headers={"X-Supervisor-Token": "internal-secret"},
    )

    assert response.status_code == 404


def test_the_restart_route_refuses_when_the_bot_is_not_ready(monkeypatch):
    monkeypatch.setenv("NIKO_INTERNAL_TOKEN", "internal-secret")
    monkeypatch.delenv("NIKO_WEB_ROLE", raising=False)
    client = flask_app.test_client()

    response = client.post(
        "/api/updates/restart",
        json={"delay": 0},
        headers={"X-Supervisor-Token": "internal-secret"},
    )

    assert response.status_code == 503
    assert "not ready" in response.get_json()["error"]
