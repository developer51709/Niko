"""Error reports on the document API, over Mongo-shaped and SQLite storage.

The store owns three things the support tooling relies on: a report saved once is
readable by its code, review actions append to its timeline without duplicating
entries, and only explicitly published reports reach the public status page.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import aiosqlite
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from database import SQLitePool  # noqa: E402
from database.documents import MongoDocuments  # noqa: E402
from mongo_fake import Collection  # noqa: E402
from utils import error_reports  # noqa: E402

SQLITE_SCHEMA = """
CREATE TABLE error_reports (
    code TEXT PRIMARY KEY,
    report TEXT NOT NULL,
    created_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'new',
    status_by TEXT,
    status_by_name TEXT,
    status_at TEXT,
    public_notice INTEGER NOT NULL DEFAULT 0,
    severity TEXT NOT NULL DEFAULT 'minor',
    incident_events TEXT,
    maintenance_kind TEXT,
    maintenance_key TEXT
)
"""

LEGACY_BODY = (
    "Occurred (UTC):\n\n2026-01-01T00:00:00+00:00\n"
    "Exception\n\nType: ValueError\nMessage: boom"
)


class FakePool:
    db_type = "mongodb"

    def __init__(self):
        self.collections = {}

    def documents(self, name):
        return MongoDocuments(name, self.collections.setdefault(name, Collection()))


def _store(monkeypatch):
    pool = FakePool()
    database = error_reports.ErrorReportDatabase()
    monkeypatch.setattr(database, "pool", pool)
    monkeypatch.setattr(error_reports, "_REPORT_CACHE", {})
    return database, pool


def _save(database, source="api", summary=None):
    report = error_reports.build_error_report(
        ValueError("boom"), source=source, summary=summary
    )
    return asyncio.run(database.save(report, error_reports._utcnow()))


def test_a_saved_report_is_readable_by_its_code(monkeypatch):
    database, pool = _store(monkeypatch)

    code, payload = _save(database)
    stored = asyncio.run(database.get(code))

    assert len(code) == 6 and code.isalnum() and code.upper() == code
    assert stored["code"] == code
    assert stored["summary"] == "ValueError: boom"
    assert stored["source"] == "api"
    assert stored["exception"]["message"] == "boom"
    document = pool.collections["error_reports"].documents[code]
    assert document["code"] == code
    assert json.loads(document["report"])["code"] == code
    assert asyncio.run(database.get("ZZZZZZ")) is None


def test_the_index_is_newest_first_and_includes_pending_cache_entries(monkeypatch):
    database, _pool = _store(monkeypatch)
    older, _ = _save(database, summary="older")
    newer, _ = _save(database, summary="newer")

    listed = asyncio.run(database.list_reports(limit=10))

    assert [item["code"] for item in listed] == [newer, older]
    assert listed[0]["status"] == error_reports.DEFAULT_REPORT_STATUS
    assert listed[0]["severity"] == error_reports.DEFAULT_REPORT_SEVERITY
    assert listed[0]["incident_events"][0]["type"] == "created"


def test_review_actions_appear_on_the_timeline_once(monkeypatch):
    database, _pool = _store(monkeypatch)
    code, _ = _save(database)

    first = asyncio.run(database.set_status(code, "under_review", 7, "Ada"))
    again = asyncio.run(database.set_status(code, "under_review", 7, "Ada"))
    item = asyncio.run(database.get_item(code))

    assert first["status"] == "under_review"
    assert (again["status_by"], again["status_by_name"]) == ("7", "Ada")
    kinds = [event["type"] for event in item["incident_events"]]
    assert kinds == ["created", "status"]
    assert item["incident_events"][-1]["from"] == error_reports.DEFAULT_REPORT_STATUS
    with pytest.raises(ValueError):
        asyncio.run(database.set_status(code, "nonsense"))


def test_only_published_reports_reach_the_public_status_page(monkeypatch):
    database, _pool = _store(monkeypatch)
    published, _ = _save(database, summary="published")
    _hidden, _ = _save(database, summary="hidden")

    item = asyncio.run(
        database.set_public_incident(published, True, "major", 7, "Ada")
    )
    incidents = asyncio.run(error_reports.list_public_incidents(limit=10))

    assert item["public_notice"] is True
    assert item["severity"] == "major"
    assert [incident["code"] for incident in incidents] == [published]
    assert incidents[0]["severity"] == "major"

    # Unpublishing keeps the report but drops it from the public list.
    asyncio.run(database.set_public_incident(published, False, "major", 7, "Ada"))
    assert asyncio.run(error_reports.list_public_incidents(limit=10)) == []
    assert asyncio.run(database.get_item(published))["public_notice"] is False


def test_a_severity_change_does_not_touch_the_published_flag(monkeypatch):
    database, _pool = _store(monkeypatch)
    code, _ = _save(database)
    asyncio.run(database.set_public_incident(code, True, "minor", 7, "Ada"))

    changed = asyncio.run(database.set_public_incident(code, True, "critical", 7, "Ada"))

    assert changed["public_notice"] is True
    assert changed["severity"] == "critical"
    kinds = [event["type"] for event in changed["incident_events"]]
    assert kinds == ["created", "public_notice", "severity"]


def test_maintenance_links_can_be_set_and_cleared(monkeypatch):
    database, _pool = _store(monkeypatch)
    code, _ = _save(database)

    linked = asyncio.run(
        database.set_report_maintenance(code, True, "api", "/api/health", 7, "Ada")
    )
    cleared = asyncio.run(
        database.set_report_maintenance(code, False, None, None, 7, "Ada")
    )

    assert (linked["maintenance_kind"], linked["maintenance_key"]) == ("api", "/api/health")
    assert cleared["maintenance_kind"] is None and cleared["maintenance_key"] is None
    kinds = [event["type"] for event in cleared["incident_events"]]
    assert kinds == ["created", "maintenance", "maintenance"]


def test_deleting_a_report_removes_it_and_its_cache_entry(monkeypatch):
    database, _pool = _store(monkeypatch)
    code, _ = _save(database)

    assert asyncio.run(database.delete(code)) is True
    assert asyncio.run(database.delete(code)) is False
    assert asyncio.run(database.get_item(code)) is None


def test_a_plain_text_row_is_rewritten_as_a_json_report(monkeypatch):
    database, pool = _store(monkeypatch)
    collection = pool.collections["error_reports"] = Collection()
    asyncio.run(collection.insert_one({
        "_id": "ABC123",
        "code": "ABC123",
        "report": LEGACY_BODY,
        "created_at": "2026-01-01T00:00:00+00:00",
    }))

    asyncio.run(database._migrate_legacy_rows())

    stored = asyncio.run(database.get("ABC123"))
    assert stored["exception"]["name"] == "ValueError"
    document = collection.documents["ABC123"]
    assert json.loads(document["report"])["code"] == "ABC123"


def test_the_sqlite_table_serves_the_same_operations():
    async def scenario():
        connection = await aiosqlite.connect(":memory:")
        try:
            pool = SQLitePool(connection)
            await pool.execute(SQLITE_SCHEMA)
            database = error_reports.ErrorReportDatabase()
            database.pool = pool
            code, _ = await database.save(
                error_reports.build_error_report(ValueError("boom"), source="api"),
                error_reports._utcnow(),
            )
            await database.set_public_incident(code, True, "major", 7, "Ada")
            item = await database.get_item(code)
            listed = await database.list_reports(limit=10)
            deleted = await database.delete(code)
            row = await pool.fetchrow(
                "SELECT public_notice, severity FROM error_reports WHERE code = $1", code
            )
            return item, listed, deleted, row
        finally:
            database.pool = None
            await connection.close()

    item, listed, deleted, row = asyncio.run(scenario())
    assert item["public_notice"] is True and item["severity"] == "major"
    assert [entry["code"] for entry in listed] == [item["code"]]
    assert deleted is True
    assert row is None
