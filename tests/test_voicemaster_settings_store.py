"""VoiceMaster settings on the document API.

One document per guild holding the hub channel, its category and the defaults
a new temporary channel is created from. Re-running setup repoints the hub and
keeps whatever defaults the admins chose.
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

from cogs.staff.support_setup import _save_voice_master_settings  # noqa: E402
from cogs.voicemaster.cog import VoiceMaster  # noqa: E402
from database import SQLitePool  # noqa: E402
from database.documents import MongoDocuments  # noqa: E402
from mongo_fake import Collection  # noqa: E402

SQLITE_SCHEMA = """
CREATE TABLE voicemaster_settings (
    guild_id           INTEGER PRIMARY KEY,
    join_channel_id    INTEGER,
    category_id        INTEGER,
    default_name       TEXT,
    default_limit      INTEGER,
    default_bitrate    INTEGER,
    default_region     TEXT
)
"""


class FakePool:
    db_type = "mongodb"

    def __init__(self):
        self.collection = Collection()

    def documents(self, name):
        assert name == "voicemaster_settings"
        return MongoDocuments(name, self.collection)


def _cog(pool) -> VoiceMaster:
    cog = VoiceMaster.__new__(VoiceMaster)
    cog.bot = SimpleNamespace(cxn=pool)
    cog._settings_cache = {}
    return cog


def _guild(guild_id=55):
    return SimpleNamespace(id=guild_id)


def test_a_new_setup_stores_the_hub_and_the_defaults():
    pool = FakePool()
    cog = _cog(pool)

    asyncio.run(
        cog.configure_setup(_guild(), SimpleNamespace(id=302), SimpleNamespace(id=301))
    )

    document = pool.collection.documents[55]
    assert document["guild_id"] == 55
    assert document["join_channel_id"] == 302
    assert document["category_id"] == 301
    assert document["default_name"] == "{user}'s Channel"
    assert document["default_limit"] == 0
    assert document["default_bitrate"] == 64000


def test_re_running_setup_repoints_the_hub_and_keeps_chosen_defaults():
    pool = FakePool()
    cog = _cog(pool)

    asyncio.run(
        cog.configure_setup(_guild(), SimpleNamespace(id=302), SimpleNamespace(id=301))
    )
    asyncio.run(
        pool.documents("voicemaster_settings").update(
            {"guild_id": 55}, {"$set": {"default_name": "Room of {user}", "default_limit": 5}}
        )
    )
    asyncio.run(
        cog.configure_setup(_guild(), SimpleNamespace(id=402), SimpleNamespace(id=401))
    )

    document = pool.collection.documents[55]
    assert (document["join_channel_id"], document["category_id"]) == (402, 401)
    assert document["default_name"] == "Room of {user}"
    assert document["default_limit"] == 5


def test_the_settings_read_returns_the_stored_document():
    pool = FakePool()
    cog = _cog(pool)

    asyncio.run(
        cog.configure_setup(_guild(), SimpleNamespace(id=302), SimpleNamespace(id=301))
    )

    settings = asyncio.run(cog.get_guild_settings(55))
    assert settings["join_channel_id"] == 302
    assert asyncio.run(cog.get_guild_settings(56)) is None


def test_the_support_setup_upsert_keeps_the_chat_defaults():
    pool = FakePool()

    asyncio.run(_save_voice_master_settings(pool, 55, 302, 301))
    asyncio.run(
        pool.documents("voicemaster_settings").update(
            {"guild_id": 55}, {"$set": {"default_bitrate": 96000}}
        )
    )
    asyncio.run(_save_voice_master_settings(pool, 55, 402, 401))

    document = pool.collection.documents[55]
    assert (document["join_channel_id"], document["category_id"]) == (402, 401)
    assert document["default_bitrate"] == 96000
    assert len(pool.collection.documents) == 1


def test_the_settings_round_trip_on_sqlite():
    async def scenario():
        connection = await aiosqlite.connect(":memory:")
        try:
            pool = SQLitePool(connection)
            await pool.execute(SQLITE_SCHEMA)
            cog = _cog(pool)
            await cog.configure_setup(_guild(), SimpleNamespace(id=302), SimpleNamespace(id=301))
            await pool.documents("voicemaster_settings").update(
                {"guild_id": 55}, {"$set": {"default_name": "Room of {user}"}}
            )
            await cog.configure_setup(_guild(), SimpleNamespace(id=402), SimpleNamespace(id=401))
            row = await pool.fetchrow(
                "SELECT join_channel_id, category_id, default_name FROM voicemaster_settings "
                "WHERE guild_id = $1",
                55,
            )
            return row, await cog.get_guild_settings(55)
        finally:
            await connection.close()

    row, settings = asyncio.run(scenario())
    assert dict(row) == {
        "join_channel_id": 402,
        "category_id": 401,
        "default_name": "Room of {user}",
    }
    assert settings["default_name"] == "Room of {user}"
