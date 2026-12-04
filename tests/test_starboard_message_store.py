"""The starboard post store on the document API.

One document per (guild, message) pair, keyed on both ids: saving a post for the
same message replaces its document, and removing one leaves the guild's other
posts alone.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import aiosqlite

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from cogs.social.starboard import Starboard  # noqa: E402
from database import SQLitePool  # noqa: E402
from database.documents import MongoDocuments  # noqa: E402
from mongo_fake import Collection  # noqa: E402

GUILD = 5
MESSAGE = 600
OTHER_MESSAGE = 601

SQLITE_SCHEMA = """
CREATE TABLE starboard_config (
    guild_id         INTEGER PRIMARY KEY,
    channel_id       INTEGER,
    threshold        INTEGER NOT NULL DEFAULT 3,
    emoji            TEXT NOT NULL DEFAULT '⭐',
    ignored_channels TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE starboard_messages (
    guild_id             INTEGER NOT NULL,
    message_id           INTEGER NOT NULL,
    starboard_message_id INTEGER NOT NULL,
    PRIMARY KEY (guild_id, message_id)
);
"""


class FakePool:
    db_type = "mongodb"

    def __init__(self, documents=None, configs=None):
        self.collection = Collection(documents)
        self.configs = Collection(configs)

    def documents(self, name):
        if name == "starboard_messages":
            return MongoDocuments(name, self.collection)
        assert name == "starboard_config"
        return MongoDocuments(name, self.configs)


def _cog(pool):
    cog = Starboard.__new__(Starboard)
    cog.bot = SimpleNamespace(cxn=pool)
    cog.data = {"guilds": {}, "starred": {}}
    return cog


def _seed(guild_id, message_id, starboard_message_id):
    return {
        "_id": f"{guild_id}_{message_id}",
        "guild_id": guild_id,
        "message_id": message_id,
        "starboard_message_id": starboard_message_id,
    }


def test_a_post_is_one_document_keyed_on_both_ids():
    pool = FakePool()

    asyncio.run(_cog(pool)._save_starred(GUILD, MESSAGE, 900))

    stored = pool.collection.documents[f"{GUILD}_{MESSAGE}"]
    assert stored["guild_id"] == GUILD
    assert stored["message_id"] == MESSAGE
    assert stored["starboard_message_id"] == 900


def test_saving_the_same_message_again_replaces_its_document():
    pool = FakePool()
    cog = _cog(pool)

    asyncio.run(cog._save_starred(GUILD, MESSAGE, 900))
    asyncio.run(cog._save_starred(GUILD, MESSAGE, 901))

    assert list(pool.collection.documents) == [f"{GUILD}_{MESSAGE}"]
    assert pool.collection.documents[f"{GUILD}_{MESSAGE}"]["starboard_message_id"] == 901


def test_removing_a_post_leaves_the_guilds_other_posts_alone():
    pool = FakePool()
    cog = _cog(pool)
    asyncio.run(cog._save_starred(GUILD, MESSAGE, 900))
    asyncio.run(cog._save_starred(GUILD, OTHER_MESSAGE, 901))

    asyncio.run(cog._delete_starred(GUILD, MESSAGE))

    assert list(pool.collection.documents) == [f"{GUILD}_{OTHER_MESSAGE}"]


def test_the_cache_loads_the_stored_posts():
    pool = FakePool({
        f"{GUILD}_{MESSAGE}": _seed(GUILD, MESSAGE, 900),
        "7_8": _seed(7, 8, 42),
    })
    cog = _cog(pool)

    asyncio.run(cog.cog_load())

    assert cog.data["starred"][str(GUILD)][str(MESSAGE)] == 900
    assert cog.data["starred"]["7"]["8"] == 42


def test_the_posts_round_trip_on_sqlite():
    async def scenario():
        connection = await aiosqlite.connect(":memory:")
        try:
            pool = SQLitePool(connection)
            await connection.executescript(SQLITE_SCHEMA)
            await connection.commit()

            writer = _cog(pool)
            await writer._save_starred(GUILD, MESSAGE, 900)
            await writer._save_starred(GUILD, OTHER_MESSAGE, 901)

            loaded = _cog(pool)
            await loaded.cog_load()
            before = dict(loaded.data["starred"][str(GUILD)])

            await writer._delete_starred(GUILD, MESSAGE)
            reloaded = _cog(pool)
            await reloaded.cog_load()
            return before, reloaded.data["starred"].get(str(GUILD), {})
        finally:
            await connection.close()

    before, after = asyncio.run(scenario())
    assert before == {str(MESSAGE): 900, str(OTHER_MESSAGE): 901}
    assert after == {str(OTHER_MESSAGE): 901}
