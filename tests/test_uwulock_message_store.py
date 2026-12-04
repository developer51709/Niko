"""Attribution for UwU-ified reposts on the document API.

The cog stores which original message a webhook repost replaced, and the
starboard reads it back to credit the real author. One document per repost.
"""

from __future__ import annotations

import asyncio
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import aiosqlite

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from cogs.fun.uwulock import _store_attribution  # noqa: E402
from database import SQLitePool  # noqa: E402
from database.documents import MongoDocuments  # noqa: E402
from mongo_fake import Collection  # noqa: E402

CREATED_AT = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)

SQLITE_SCHEMA = """
CREATE TABLE uwulock_messages (
    message_id           INTEGER PRIMARY KEY,
    guild_id             INTEGER NOT NULL,
    channel_id           INTEGER NOT NULL,
    original_message_id  INTEGER NOT NULL,
    author_id            INTEGER NOT NULL,
    author_name          TEXT NOT NULL,
    author_avatar_url    TEXT,
    original_created_at  REAL NOT NULL
)
"""


class FakePool:
    db_type = "mongodb"

    def __init__(self):
        self.collection = Collection()

    def documents(self, name):
        assert name == "uwulock_messages"
        return MongoDocuments(name, self.collection)


def _message(original_id=300, author_id=400, name="Kit"):
    return SimpleNamespace(
        id=original_id,
        guild=SimpleNamespace(id=10),
        channel=SimpleNamespace(id=20),
        author=SimpleNamespace(
            id=author_id,
            display_name=name,
            display_avatar=SimpleNamespace(url="https://cdn.test/kit.png"),
        ),
        created_at=CREATED_AT,
    )


def test_a_repost_is_stored_under_its_own_message_id():
    pool = FakePool()

    asyncio.run(_store_attribution(pool, 900, _message()))

    stored = pool.collection.documents[900]
    assert stored["message_id"] == 900
    assert stored["guild_id"] == 10
    assert stored["channel_id"] == 20
    assert stored["original_message_id"] == 300
    assert stored["author_id"] == 400
    assert stored["author_name"] == "Kit"
    assert stored["author_avatar_url"] == "https://cdn.test/kit.png"
    assert stored["original_created_at"] == CREATED_AT.timestamp()


def test_the_starboard_sees_the_fields_it_credits():
    pool = FakePool()
    asyncio.run(_store_attribution(pool, 900, _message()))

    attribution = asyncio.run(
        pool.documents("uwulock_messages").read_one({"message_id": 900})
    )
    assert attribution["author_name"] == "Kit"
    assert int(attribution["author_id"]) == 400
    assert int(attribution["original_created_at"]) == int(CREATED_AT.timestamp())
    assert asyncio.run(
        pool.documents("uwulock_messages").read_one({"message_id": 901})
    ) is None


def test_storing_the_same_repost_again_replaces_it():
    pool = FakePool()

    asyncio.run(_store_attribution(pool, 900, _message(original_id=300)))
    asyncio.run(_store_attribution(pool, 900, _message(original_id=301)))

    assert list(pool.collection.documents) == [900]
    assert pool.collection.documents[900]["original_message_id"] == 301


def test_the_attribution_round_trips_on_sqlite():
    async def scenario():
        connection = await aiosqlite.connect(":memory:")
        try:
            pool = SQLitePool(connection)
            await pool.execute(SQLITE_SCHEMA)
            await _store_attribution(pool, 900, _message())
            await _store_attribution(pool, 900, _message(original_id=301))
            return (
                await pool.fetch("SELECT message_id, original_message_id FROM uwulock_messages"),
                await pool.documents("uwulock_messages").read_one({"message_id": 900}),
            )
        finally:
            await connection.close()

    rows, attribution = asyncio.run(scenario())
    assert [dict(row) for row in rows] == [
        {"message_id": 900, "original_message_id": 301}
    ]
    assert attribution["author_name"] == "Kit"
    assert attribution["original_created_at"] == CREATED_AT.timestamp()
