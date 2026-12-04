"""Niko's global profile row on the document API.

One application-wide document with id 1: the customization tab can update just
the avatar or just the banner, and the untouched field stays as it was.
"""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from database.documents import MongoDocuments  # noqa: E402
from mongo_fake import Collection  # noqa: E402
from webapp import app  # noqa: E402
from webapp.routes import team_routes  # noqa: E402


class FakePool:
    db_type = "mongodb"

    def __init__(self):
        self.collections = {}

    def documents(self, name):
        assert name == "global_profile"
        return MongoDocuments(name, self.collections.setdefault(name, Collection()))


class FakeBot:
    user = None

    def __init__(self, pool):
        self.cxn = pool


def _client():
    client = app.test_client()
    with client.session_transaction() as flask_session:
        flask_session["user"] = {"id": "99"}
        flask_session["csrf_token"] = "test-token"
        flask_session["access_token"] = "test-access"
        flask_session["token_exp"] = time.time() + 3600
    return client


def _post(monkeypatch, payload, *, role="graphic_designer", pool=None):
    pool = pool or FakePool()
    monkeypatch.setattr(team_routes, "_discord_bot", FakeBot(pool))
    monkeypatch.setattr(team_routes, "_current_staff_role", lambda: role)
    monkeypatch.setattr(team_routes, "run_on_bot_loop", asyncio.run)
    response = _client().post(
        "/api/staff/global-profile",
        json=payload,
        headers={"X-CSRF-Token": "test-token"},
    )
    return response, pool


def _stored(pool):
    return pool.collections["global_profile"].documents[1]


def _nothing_written(pool):
    return not pool.collections.get("global_profile", Collection()).documents


def test_an_avatar_is_saved_with_the_editor_and_a_timestamp(monkeypatch):
    response, pool = _post(monkeypatch, {"avatar_url": "https://cdn.test/a.png"})

    assert response.status_code == 200
    document = _stored(pool)
    assert document["avatar_url"] == "https://cdn.test/a.png"
    assert document["banner_url"] is None
    assert document["updated_by"] == 99
    assert isinstance(document["updated_at"], float)


def test_saving_one_image_keeps_the_other(monkeypatch):
    _, pool = _post(monkeypatch, {"avatar_url": "https://cdn.test/a.png"})
    response, _ = _post(monkeypatch, {"banner_url": "https://cdn.test/b.png"}, pool=pool)

    assert response.status_code == 200
    document = _stored(pool)
    assert document["avatar_url"] == "https://cdn.test/a.png"
    assert document["banner_url"] == "https://cdn.test/b.png"


def test_an_empty_request_is_rejected(monkeypatch):
    response, pool = _post(monkeypatch, {})

    assert response.status_code == 400
    assert _nothing_written(pool)


def test_a_role_below_graphic_designer_cannot_change_it(monkeypatch):
    response, pool = _post(monkeypatch, {"avatar_url": "https://cdn.test/a.png"}, role="member")

    assert response.status_code == 403
    assert _nothing_written(pool)


def test_without_a_bot_database_the_save_is_refused(monkeypatch):
    monkeypatch.setattr(team_routes, "_discord_bot", None)
    monkeypatch.setattr(team_routes, "_current_staff_role", lambda: "graphic_designer")
    response = _client().post(
        "/api/staff/global-profile",
        json={"avatar_url": "https://cdn.test/a.png"},
        headers={"X-CSRF-Token": "test-token"},
    )

    assert response.status_code == 503
