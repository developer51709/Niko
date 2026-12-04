"""The onboarding config store on the document API.

One document per guild, keyed on ``guild_id``, with the config fields inside the
``data`` JSON column — the shape SQLite's single ``data`` column needs, and now
the shape both backends store. Flat documents written by the old Mongo path
(which is what production holds) and text blobs written by the old SQL path
must keep loading.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import aiosqlite
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import database  # noqa: E402
from database import SQLitePool  # noqa: E402
from database.documents import MongoDocuments  # noqa: E402
from mongo_fake import Collection  # noqa: E402
from utils.onboarding import config as onboarding  # noqa: E402
from utils.onboarding.config import OnboardingConfig  # noqa: E402

GUILD = 42

SQLITE_SCHEMA = "CREATE TABLE onboarding (guild_id INTEGER PRIMARY KEY, data TEXT)"


class FakePool:
    db_type = "mongodb"

    def __init__(self, documents=None):
        self.collection = Collection(documents)

    def documents(self, name):
        assert name == "onboarding"
        return MongoDocuments(name, self.collection)


def _use(monkeypatch, pool):
    monkeypatch.setattr(database, "_shared_pool", pool, raising=False)
    return pool


def test_a_saved_config_is_one_document_with_a_nested_payload(monkeypatch):
    pool = _use(monkeypatch, FakePool())

    asyncio.run(onboarding.save_config(GUILD, OnboardingConfig(
        welcome_channel=7, welcome_title="Welcome", autorole_ids=[5, 6],
    )))

    stored = pool.collection.documents[str(GUILD)]
    assert stored["guild_id"] == GUILD
    assert stored["data"]["welcome_channel"] == 7
    assert stored["data"]["welcome_title"] == "Welcome"
    assert stored["data"]["autorole_ids"] == [5, 6]
    loaded = asyncio.run(onboarding.load_config(GUILD))
    assert loaded.welcome_title == "Welcome"
    assert loaded.autorole_ids == [5, 6]


def test_a_flat_document_from_the_old_writer_still_loads(monkeypatch):
    """Production documents hold the fields at the top level, not in ``data``."""
    _use(
        monkeypatch,
        FakePool({
            str(GUILD): {
                "_id": str(GUILD),
                "guild_id": GUILD,
                "welcome_title": "Hello",
                "autorole_ids": [9],
                "captcha_mode": "web",
            }
        }),
    )

    loaded = asyncio.run(onboarding.load_config(GUILD))

    assert loaded.welcome_title == "Hello"
    assert loaded.autorole_ids == [9]
    assert loaded.captcha_mode == "web"


def test_a_text_payload_from_the_old_sql_path_still_loads(monkeypatch):
    _use(
        monkeypatch,
        FakePool({
            str(GUILD): {
                "_id": str(GUILD),
                "guild_id": GUILD,
                "data": json.dumps({"welcome_title": "Blob", "autorole_ids": [3]}),
            }
        }),
    )

    loaded = asyncio.run(onboarding.load_config(GUILD))

    assert loaded.welcome_title == "Blob"
    assert loaded.autorole_ids == [3]


def test_a_save_replaces_a_flat_document_in_place(monkeypatch):
    pool = _use(
        monkeypatch,
        FakePool({
            str(GUILD): {
                "_id": str(GUILD),
                "guild_id": GUILD,
                "welcome_title": "Old",
                "autorole_ids": [],
            }
        }),
    )

    asyncio.run(onboarding.save_config(GUILD, OnboardingConfig(welcome_title="New")))

    assert list(pool.collection.documents) == [str(GUILD)]
    stored = pool.collection.documents[str(GUILD)]
    assert stored["data"]["welcome_title"] == "New"
    # The flat field is gone: the document has one shape again.
    assert "welcome_title" not in stored


def test_every_guild_loads_from_both_shapes(monkeypatch):
    _use(
        monkeypatch,
        FakePool({
            "1": {"_id": "1", "guild_id": 1, "data": {"welcome_title": "nested"}},
            "2": {"_id": "2", "guild_id": 2, "welcome_title": "flat"},
            "3": {"_id": "3", "welcome_title": "only the key"},
        }),
    )

    loaded = dict(asyncio.run(onboarding.load_all_configs()))

    assert loaded[1].welcome_title == "nested"
    assert loaded[2].welcome_title == "flat"
    assert loaded[3].welcome_title == "only the key"


def test_without_a_pool_the_config_is_default(monkeypatch):
    monkeypatch.setattr(database, "_shared_pool", None, raising=False)

    assert asyncio.run(onboarding.load_config(GUILD)).welcome_color == 0x5865F2
    assert asyncio.run(onboarding.load_all_configs()) == []


def test_the_same_config_round_trips_on_sqlite(monkeypatch):
    async def scenario():
        connection = await aiosqlite.connect(":memory:")
        try:
            pool = SQLitePool(connection)
            await pool.execute(SQLITE_SCHEMA)
            _use(monkeypatch, pool)

            await onboarding.save_config(GUILD, OnboardingConfig(
                welcome_channel=7, welcome_title="Welcome", autorole_ids=[5],
            ))
            loaded = await onboarding.load_config(GUILD)
            raw = await pool.fetchrow(
                "SELECT data FROM onboarding WHERE guild_id = $1", GUILD
            )
            return loaded, raw["data"]
        finally:
            await connection.close()

    loaded, raw = asyncio.run(scenario())
    assert loaded.welcome_title == "Welcome"
    assert loaded.autorole_ids == [5]
    # The table keeps its single TEXT column, as the SQL path left it.
    assert json.loads(raw)["welcome_title"] == "Welcome"
