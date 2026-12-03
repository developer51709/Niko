"""Visit records: the JSONL file behind the honeypot's timeline."""

import json
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from webapp import app, auth, request_records  # noqa: E402
from webapp import config as webapp_config, security  # noqa: E402
from webapp.routes import honeypot_routes  # noqa: E402


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(webapp_config, "DATA_DIR", str(tmp_path))
    monkeypatch.delenv("MONGODB_URL", raising=False)
    security.reset()
    yield tmp_path
    security.reset()


def _entry(ip, path, status=200):
    return {
        "at": time.time(),
        "ip": ip,
        "method": "GET",
        "path": path,
        "query": "",
        "host": "nikobot.cc",
        "status": status,
        "type": "text/html",
        "user_agent": "pytest/1.0",
        "referer": "",
        "duration_ms": 3,
        "headers": {"accept": "text/html"},
    }


def _settings(**overrides):
    body = {
        "enabled": False,
        "threshold": 20,
        "window_seconds": 300,
        "cooldown_seconds": 86400,
        "records_enabled": True,
    }
    body.update(overrides)
    return body


def test_records_are_appended_and_read_back_newest_first(store):
    for path in ("/", "/commands", "/status"):
        assert request_records.append(_entry("198.51.100.7", path))

    result = request_records.for_ip("198.51.100.7")
    assert result["total"] == 3
    assert [row["path"] for row in result["records"]] == ["/status", "/commands", "/"]
    assert result["records"][0]["status"] == 200

    limited = request_records.for_ip("198.51.100.7", limit=1)
    assert limited["total"] == 3
    assert len(limited["records"]) == 1
    assert limited["truncated"] is True

    # The file is plain JSON lines, one request per line.
    lines = (store / request_records.FILENAME).read_text(encoding="utf-8").splitlines()
    assert len(lines) == 3
    assert json.loads(lines[0])["path"] == "/"


def test_the_hook_records_a_visit_and_respects_the_toggle(store):
    client = app.test_client()
    security.update_settings(_settings(records_enabled=True))

    assert client.get("/health").status_code == 200
    result = request_records.for_ip("127.0.0.1")
    assert result["total"] == 1
    assert result["records"][0]["path"] == "/health"
    assert result["records"][0]["status"] == 200
    assert result["records"][0]["type"] == "application/json"

    security.update_settings(_settings(records_enabled=False))
    assert request_records.enabled() is False
    assert client.get("/health").status_code == 200
    assert request_records.for_ip("127.0.0.1")["total"] == 1
    assert request_records.stats()["enabled"] is False


def test_asset_requests_are_not_visits(store):
    client = app.test_client()
    security.update_settings(_settings(records_enabled=True))

    client.get("/assets/index-abc123.js")
    client.get("/icons/icon-192.png")
    client.get("/auth/status")
    client.get("/health")

    paths = [row["path"] for row in request_records.for_ip("127.0.0.1")["records"]]
    assert paths == ["/health"]
    assert request_records.should_record("/assets/app.css") is False
    assert request_records.should_record("/commands") is True


def test_credentials_are_not_written_to_the_file():
    headers = request_records.redact_headers([
        ("Cookie", "session=secret"),
        ("Authorization", "Bearer secret"),
        ("X-CSRF-Token", "secret"),
        ("User-Agent", "pytest/1.0"),
        ("Accept", "text/html"),
    ])
    assert "cookie" not in headers
    assert "authorization" not in headers
    assert "x-csrf-token" not in headers
    assert headers["user-agent"] == "pytest/1.0"
    assert headers["accept"] == "text/html"

    query = request_records.redact_query("code=oauth-code&page=2&token=abc")
    assert "oauth-code" not in query
    assert "abc" not in query
    assert "page=2" in query
    assert query.count("redacted") == 2


def test_deleting_one_address_keeps_every_other_record(store):
    for path in ("/", "/commands"):
        request_records.append(_entry("198.51.100.7", path))
    request_records.append(_entry("203.0.113.9", "/status"))

    assert request_records.delete_for("198.51.100.7") == 2
    assert request_records.for_ip("198.51.100.7")["total"] == 0
    assert request_records.for_ip("203.0.113.9")["total"] == 1

    # A second delete has nothing left to remove, and a missing file is fine.
    assert request_records.delete_for("198.51.100.7") == 0
    assert request_records.delete_for("203.0.113.9") == 1
    assert request_records.delete_for("203.0.113.9") == 0


def test_the_file_stops_growing_at_its_limit(store, monkeypatch):
    monkeypatch.setattr(request_records, "MAX_BYTES", 400)
    written = 0
    while request_records.append(_entry("198.51.100.7", "/")):
        written += 1
        if written > 100:
            break
    assert 0 < written < 100
    assert request_records.stats()["bytes"] <= 400

    # Deleting the file is the way back: the next record starts a fresh one.
    request_records.delete_for("198.51.100.7")
    assert request_records.append(_entry("198.51.100.7", "/")) is True


def test_owner_api_returns_records_and_deletes_them(store, monkeypatch):
    client = app.test_client()
    with client.session_transaction() as session:
        session["user"] = {"id": "900"}
        session["access_token"] = "test-token"
        session["token_exp"] = time.time() + 3600
        session["csrf_token"] = "test-csrf"
    monkeypatch.setattr(honeypot_routes, "_current_staff_role", lambda: "owner")
    monkeypatch.setattr(auth, "_current_user_blacklist_entry", lambda: None)

    security.record_hit(ip="8.8.4.4", path="/.env", host="nikobot.cc")
    request_records.append(_entry("8.8.4.4", "/.env", status=404))
    request_records.append(_entry("8.8.4.4", "/", status=200))

    listed = client.get("/api/owner/honeypot/records?ip=8.8.4.4")
    assert listed.status_code == 200
    payload = listed.get_json()
    assert payload["ip"] == "8.8.4.4"
    assert payload["total"] == 2
    assert payload["records"][0]["path"] == "/"

    invalid = client.get("/api/owner/honeypot/records?ip=not-an-ip")
    assert invalid.status_code == 400

    removed = client.post(
        "/api/owner/honeypot/records/delete",
        headers={"X-CSRF-Token": "test-csrf"},
        json={"ip": "8.8.4.4"},
    )
    assert removed.status_code == 200
    assert removed.get_json()["deleted"] == 2
    # The hit card is gone as well, and the page snapshot says so.
    assert [row["ip"] for row in removed.get_json()["hits"]] == []
    assert request_records.for_ip("8.8.4.4")["total"] == 0
    assert client.get("/api/owner/honeypot/records?ip=8.8.4.4").get_json()["total"] == 0
