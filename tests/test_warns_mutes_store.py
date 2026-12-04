"""Warns and mutes on the document API.

A case id is chosen by the bot, not the database, so it survives the move to
documents on both backends. These tests pin the behaviour staff see: cases are
listed in id order for one guild and member, clearing removes exactly one
member's cases, and one mute exists per member whose id is kept across re-mutes.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import aiosqlite

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from cogs.moderation import utils as mod_utils  # noqa: E402
from database import SQLitePool  # noqa: E402
from database.documents import MongoDocuments  # noqa: E402
from mongo_fake import Collection  # noqa: E402

SQLITE_SCHEMA = (
    """
    CREATE TABLE warns (
        id            INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id      INTEGER NOT NULL,
        user_id       INTEGER NOT NULL,
        moderator_id  INTEGER NOT NULL,
        reason        TEXT NOT NULL DEFAULT '',
        created_at    TEXT NOT NULL DEFAULT (datetime('now')),
        source_bot_id INTEGER
    )
    """,
    """
    CREATE TABLE mutes (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id   INTEGER NOT NULL,
        user_id    INTEGER NOT NULL,
        reason     TEXT,
        until      TEXT,
        created_at TEXT NOT NULL DEFAULT (datetime('now'))
    )
    """,
)


class FakeMongoPool:
    db_type = "mongodb"

    def __init__(self):
        self.collections = {}

    def documents(self, name):
        return MongoDocuments(name, self.collections.setdefault(name, Collection()))

    def collection(self, name):
        return self.collections.setdefault(name, Collection())


def _utils(pool):
    utils = object.__new__(mod_utils.ModerationUtils)
    mod_utils._pool = lambda: pool
    mod_utils._publish_warn_event = lambda *args, **kwargs: None
    return utils


def test_a_warn_is_stored_with_the_id_it_was_given():
    pool = FakeMongoPool()
    utils = _utils(pool)

    record = asyncio.run(utils.add_warn(10, 20, 30, "spam", source_bot_id=777))
    stored = asyncio.run(pool.documents("warns").read_one({"id": record["id"]}))

    assert stored["guild_id"] == 10 and stored["user_id"] == 20
    assert stored["moderator_id"] == 30
    assert stored["reason"] == "spam"
    assert stored["source_bot_id"] == 777
    assert isinstance(stored["created_at"], str) and stored["created_at"]
    assert asyncio.run(pool.documents("warns").count()) == 1


def test_the_list_is_id_ordered_and_scoped_to_one_guild_and_member():
    pool = FakeMongoPool()
    utils = _utils(pool)
    asyncio.run(pool.documents("warns").write({
        "id": 9, "guild_id": 10, "user_id": 20, "moderator_id": 1,
        "reason": "later", "created_at": "2026-01-02",
    }))
    asyncio.run(pool.documents("warns").write({
        "id": 3, "guild_id": 10, "user_id": 20, "moderator_id": 1,
        "reason": "earlier", "created_at": "2026-01-01",
    }))
    asyncio.run(pool.documents("warns").write({
        "id": 4, "guild_id": 10, "user_id": 21, "moderator_id": 1,
        "reason": "other member", "created_at": "2026-01-01",
    }))
    asyncio.run(pool.documents("warns").write({
        "id": 5, "guild_id": 11, "user_id": 20, "moderator_id": 1,
        "reason": "other guild", "created_at": "2026-01-01",
    }))

    rows, total = asyncio.run(utils.list_warnings(10, user_id=20))
    paged, _ = asyncio.run(utils.list_warnings(10, user_id=20, offset=1, limit=1))

    assert total == 2
    assert [row["id"] for row in rows] == [3, 9]
    assert [row["id"] for row in paged] == [9]
    got = asyncio.run(utils.get_warnings(10, 20))
    assert [item["id"] for item in got] == [3, 9]
    assert got[0]["mod"] == 1 and got[0]["reason"] == "earlier"


def test_clearing_removes_only_that_members_cases():
    pool = FakeMongoPool()
    utils = _utils(pool)
    for warn_id, user_id in ((1, 20), (2, 20), (3, 21)):
        asyncio.run(pool.documents("warns").write({
            "id": warn_id, "guild_id": 10, "user_id": user_id, "moderator_id": 1,
            "reason": "r", "created_at": "2026-01-01",
        }))

    removed = asyncio.run(utils.clear_warnings(10, 20))
    remaining = asyncio.run(pool.documents("warns").read())

    assert removed == 2
    assert [row["id"] for row in remaining] == [3]


def test_a_mute_keeps_its_id_across_a_remute():
    pool = FakeMongoPool()
    utils = _utils(pool)

    asyncio.run(utils._record_mute(10, 20, "2026-01-02T00:00:00+00:00", "spam"))
    first = asyncio.run(utils.get_mute_record(10, 20))
    asyncio.run(utils._record_mute(10, 20, "2026-01-03T00:00:00+00:00", "again"))
    second = asyncio.run(utils.get_mute_record(10, 20))

    assert first["id"] == second["id"]
    assert second["until"] == "2026-01-03T00:00:00+00:00"
    assert second["reason"] == "again"
    assert asyncio.run(pool.documents("mutes").count()) == 1
    assert second["_id"] == second["id"]

    asyncio.run(utils._delete_mute_record(10, 20))
    assert asyncio.run(utils.get_mute_record(10, 20)) is None


def test_the_sqlite_tables_serve_the_same_operations():
    async def scenario():
        connection = await aiosqlite.connect(":memory:")
        try:
            pool = SQLitePool(connection)
            for statement in SQLITE_SCHEMA:
                await pool.execute(statement)
            utils = _utils(pool)
            warn = await utils.add_warn(10, 20, 30, "spam")
            listed, total = await utils.list_warnings(10, user_id=20)
            await utils._record_mute(10, 20, "2026-01-02T00:00:00+00:00", "spam")
            mute = await utils.get_mute_record(10, 20)
            await utils._record_mute(10, 20, None, "lifted later")
            remuted = await utils.get_mute_record(10, 20)
            cleared = await utils.clear_warnings(10, 20)
            await utils._delete_mute_record(10, 20)
            return warn, listed, total, mute, remuted, cleared, await utils.get_mute_record(10, 20)
        finally:
            mod_utils._pool = None
            await connection.close()

    warn, listed, total, mute, remuted, cleared, gone = asyncio.run(scenario())

    assert listed[0]["id"] == warn["id"]
    assert total == 1
    assert mute["id"] == remuted["id"]
    assert remuted["until"] is None
    assert cleared == 1
    assert gone is None
