"""The one-off sticky.json and birthdays.json imports write documents.

Both are import-once jobs that rename the file when they finish, and both must
leave data the bot has stored since untouched.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from database.documents import MongoDocuments  # noqa: E402
from events.startup.database import (  # noqa: E402
    _migrate_birthday_data,
    _migrate_sticky_data,
)
from mongo_fake import Collection  # noqa: E402


class FakeCxn:
    def __init__(self):
        self.collections = {}

    def documents(self, name):
        return MongoDocuments(name, self.collections.setdefault(name, Collection()))


def _write(tmp_path, name, payload):
    (tmp_path / "data").mkdir(exist_ok=True)
    (tmp_path / "data" / name).write_text(json.dumps(payload), encoding="utf-8")


def test_sticky_json_becomes_documents(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _write(
        tmp_path,
        "sticky.json",
        {"11": {"22": {"content": "hi", "color": 5, "message_id": None, "created_by": 9}}},
    )
    cxn = FakeCxn()

    asyncio.run(_migrate_sticky_data(SimpleNamespace(cxn=cxn)))

    stored = cxn.collections["sticky_messages"].documents[22]
    assert stored["guild_id"] == 11
    assert stored["content"] == "hi"
    assert stored["color"] == 5
    assert stored["created_by"] == 9
    assert not (tmp_path / "data" / "sticky.json").exists()
    assert (tmp_path / "data" / "sticky.json.migrated").exists()


def test_sticky_json_keeps_a_channel_the_bot_already_stores(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _write(tmp_path, "sticky.json", {"11": {"22": {"content": "old"}}})
    cxn = FakeCxn()
    documents = cxn.documents("sticky_messages")
    asyncio.run(documents.write({"channel_id": 22, "guild_id": 11, "content": "new"}))

    asyncio.run(_migrate_sticky_data(SimpleNamespace(cxn=cxn)))

    assert documents._collection.documents[22]["content"] == "new"


def test_birthdays_json_becomes_documents(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _write(
        tmp_path,
        "birthdays.json",
        {
            "users": {"7": "03-14"},
            "guilds": {"11": {"channel_id": 111, "role_id": 222}},
            "last_run": "2026-12-01",
        },
    )
    cxn = FakeCxn()

    asyncio.run(_migrate_birthday_data(SimpleNamespace(cxn=cxn)))

    assert cxn.collections["birthday_users"].documents[7]["birth_date"] == "03-14"
    assert cxn.collections["birthday_guilds"].documents[11] == {
        "_id": 11,
        "guild_id": 11,
        "channel_id": 111,
        "role_id": 222,
    }
    assert cxn.collections["birthday_state"].documents["last_run"]["value"] == "2026-12-01"
    assert not (tmp_path / "data" / "birthdays.json").exists()
