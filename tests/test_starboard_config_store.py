"""The starboard settings store on the document API.

One settings document per guild, with the ignored-channel list in its JSON
column: both backends hand it back as a list, and settings the SQL path wrote
with that list as text still load.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import aiosqlite

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from cogs.social.starboard import (  # noqa: E402
    DEFAULT_EMOJI,
    DEFAULT_THRESHOLD,
    Starboard,
)
from database import SQLitePool  # noqa: E402
from database.documents import MongoDocuments  # noqa: E402
from mongo_fake import Collection  # noqa: E402

GUILD = 5
IGNORED = 111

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
)
"""


class FakePool:
    db_type = "mongodb"

    def __init__(self, configs=None, posts=None):
        self.configs = Collection(configs)
        self.posts = Collection(posts)

    def documents(self, name):
        if name == "starboard_config":
            return MongoDocuments(name, self.configs)
        assert name == "starboard_messages"
        return MongoDocuments(name, self.posts)


def _cog(pool):
    cog = Starboard.__new__(Starboard)
    cog.bot = SimpleNamespace(cxn=pool)
    cog.data = {"guilds": {}, "starred": {}}
    return cog


def test_a_config_is_one_document_per_guild():
    pool = FakePool()
    cog = _cog(pool)
    config = cog._g(GUILD)
    config.update(channel_id=55, threshold=5, ignored_channels=[IGNORED])

    asyncio.run(cog._save_config(GUILD))

    stored = pool.configs.documents[GUILD]
    assert stored["guild_id"] == GUILD
    assert stored["channel_id"] == 55
    assert stored["threshold"] == 5
    assert stored["emoji"] == DEFAULT_EMOJI
    assert stored["ignored_channels"] == [IGNORED]


def test_disabling_keeps_the_other_settings():
    pool = FakePool()
    cog = _cog(pool)
    config = cog._g(GUILD)
    config.update(channel_id=55, threshold=5, ignored_channels=[IGNORED])
    asyncio.run(cog._save_config(GUILD))

    config["channel_id"] = None
    asyncio.run(cog._save_config(GUILD))

    assert list(pool.configs.documents) == [GUILD]
    stored = pool.configs.documents[GUILD]
    assert stored["channel_id"] is None
    assert stored["threshold"] == 5
    assert stored["ignored_channels"] == [IGNORED]


def test_the_cache_loads_native_and_legacy_text_ignored_lists():
    pool = FakePool({
        5: {
            "_id": 5, "guild_id": 5, "channel_id": 55, "threshold": 4,
            "emoji": "🌟", "ignored_channels": [IGNORED],
        },
        6: {
            "_id": 6, "guild_id": 6, "channel_id": 66, "threshold": None,
            "emoji": None, "ignored_channels": json.dumps([222]),
        },
    })
    cog = _cog(pool)

    asyncio.run(cog.cog_load())

    assert cog.data["guilds"]["5"]["ignored_channels"] == [IGNORED]
    assert cog.data["guilds"]["5"]["emoji"] == "🌟"
    assert cog.data["guilds"]["6"]["ignored_channels"] == [222]
    # A row without a threshold or emoji still loads with the defaults.
    assert cog.data["guilds"]["6"]["threshold"] == DEFAULT_THRESHOLD
    assert cog.data["guilds"]["6"]["emoji"] == DEFAULT_EMOJI


def test_the_config_round_trips_on_sqlite():
    async def scenario():
        connection = await aiosqlite.connect(":memory:")
        try:
            pool = SQLitePool(connection)
            await connection.executescript(SQLITE_SCHEMA)
            await connection.commit()

            cog = _cog(pool)
            config = cog._g(GUILD)
            config.update(channel_id=55, threshold=5, ignored_channels=[IGNORED])
            await cog._save_config(GUILD)

            reloaded = _cog(pool)
            await reloaded.cog_load()
            raw = await pool.fetchrow(
                "SELECT ignored_channels FROM starboard_config WHERE guild_id = $1",
                GUILD,
            )
            return reloaded.data["guilds"][str(GUILD)], raw["ignored_channels"]
        finally:
            await connection.close()

    loaded, raw = asyncio.run(scenario())
    assert loaded["channel_id"] == 55
    assert loaded["threshold"] == 5
    assert loaded["ignored_channels"] == [IGNORED]
    # The table keeps its TEXT column, as the SQL path left it.
    assert json.loads(raw) == [IGNORED]
