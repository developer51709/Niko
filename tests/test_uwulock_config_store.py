"""The UwU-lock config store on the document API.

A rule is one member in one channel of one guild, so every lookup must carry all
three ids; the legacy table had that composite key, and the in-memory map the
cog builds is shaped guild -> channel -> member. A stale webhook URL is replaced
only for the channel that saw it.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import aiosqlite

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from cogs.fun.uwulock import UwULock, _replace_stale_webhook  # noqa: E402
from database import SQLitePool  # noqa: E402
from database.documents import MongoDocuments  # noqa: E402
from mongo_fake import Collection  # noqa: E402

SQLITE_SCHEMA = """
CREATE TABLE uwulock_config (
    guild_id    INTEGER NOT NULL,
    channel_id  INTEGER NOT NULL,
    user_id     INTEGER NOT NULL,
    webhook_url TEXT NOT NULL,
    PRIMARY KEY (guild_id, channel_id, user_id)
)
"""


class FakePool:
    db_type = "mongodb"

    def __init__(self):
        self.collections = {}

    def documents(self, name):
        return MongoDocuments(name, self.collections.setdefault(name, Collection()))


def _store(pool):
    return pool.documents("uwulock_config")


def _rule(guild_id=1, channel_id=2, user_id=3, webhook="https://discord.com/api/webhooks/a"):
    return {
        "guild_id": guild_id,
        "channel_id": channel_id,
        "user_id": user_id,
        "webhook_url": webhook,
    }


def _load(pool):
    cog = UwULock(SimpleNamespace(cxn=pool))
    asyncio.run(cog.cog_load())
    return cog.data


def test_cog_load_builds_the_guild_channel_member_map():
    pool = FakePool()
    for rule in (
        _rule(1, 2, 3),
        _rule(1, 2, 4),
        _rule(1, 9, 3),
        _rule(5, 2, 3),
    ):
        asyncio.run(_store(pool).write(rule))

    data = _load(pool)

    assert set(data) == {1, 5}
    assert set(data[1]) == {2, 9}
    assert set(data[1][2]) == {3, 4}
    assert data[1][2][3]["webhook"] == "https://discord.com/api/webhooks/a"


def test_a_rule_is_addressed_by_the_full_triple():
    pool = FakePool()
    store = _store(pool)
    asyncio.run(store.write(_rule(1, 2, 3)))
    asyncio.run(store.write(_rule(1, 2, 4)))

    stored = asyncio.run(store.read_one({"guild_id": 1, "channel_id": 2, "user_id": 3}))
    assert stored["webhook_url"].endswith("/a")

    # Someone in the same channel is a different rule.
    assert asyncio.run(
        store.read_one({"guild_id": 1, "channel_id": 2, "user_id": 4})
    ) is not None

    asyncio.run(store.delete({"guild_id": 1, "channel_id": 2, "user_id": 3}))

    assert asyncio.run(
        store.read_one({"guild_id": 1, "channel_id": 2, "user_id": 3})
    ) is None
    assert asyncio.run(
        store.read_one({"guild_id": 1, "channel_id": 2, "user_id": 4})
    ) is not None
    assert len(asyncio.run(store.read())) == 1


def test_a_stale_webhook_is_replaced_only_for_its_channel():
    pool = FakePool()
    store = _store(pool)
    stale = "https://discord.com/api/webhooks/stale"
    fresh = "https://discord.com/api/webhooks/fresh"
    asyncio.run(store.write(_rule(1, 2, 3, stale)))
    asyncio.run(store.write(_rule(1, 2, 4, stale)))
    asyncio.run(store.write(_rule(1, 5, 3, stale)))
    asyncio.run(store.write(_rule(2, 2, 3, "https://discord.com/api/webhooks/other")))

    asyncio.run(_replace_stale_webhook(pool, 1, 2, stale, fresh))

    channel = asyncio.run(store.read({"guild_id": 1, "channel_id": 2}))
    assert {row["webhook_url"] for row in channel} == {fresh}
    assert asyncio.run(
        store.read_one({"guild_id": 1, "channel_id": 5, "user_id": 3})
    )["webhook_url"] == stale
    assert asyncio.run(
        store.read_one({"guild_id": 2, "channel_id": 2, "user_id": 3})
    )["webhook_url"].endswith("/other")


def test_the_sqlite_table_round_trips():
    async def scenario():
        connection = await aiosqlite.connect(":memory:")
        try:
            pool = SQLitePool(connection)
            await pool.execute(SQLITE_SCHEMA)
            store = _store(pool)
            await store.write(_rule(1, 2, 3))
            await store.write(_rule(1, 2, 4, "https://discord.com/api/webhooks/b"))
            loaded = await store.read({"guild_id": 1})
            removed = await store.delete({"guild_id": 1, "channel_id": 2, "user_id": 3})
            remaining = await store.read()
            return loaded, removed, remaining
        finally:
            await connection.close()

    loaded, removed, remaining = asyncio.run(scenario())

    assert {row["user_id"] for row in loaded} == {3, 4}
    assert removed == 1
    assert [row["user_id"] for row in remaining] == [4]
    assert remaining[0]["guild_id"] == 1
