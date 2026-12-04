"""The booster settings store on the document API.

One settings document per guild. The two switches were stored as SQLite integers
by the old writer, so loading coerces them to booleans either way.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import aiosqlite

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from cogs.system.boosters import (  # noqa: E402
    DEFAULT_BOOST_MESSAGE,
    DEFAULT_UNBOOST_MESSAGE,
    get_booster_config,
    save_booster_config,
)
from database import SQLitePool  # noqa: E402
from database.documents import MongoDocuments  # noqa: E402
from mongo_fake import Collection  # noqa: E402

GUILD = 12
CHANNEL = 34

SQLITE_SCHEMA = """
CREATE TABLE booster_config (
    guild_id INTEGER PRIMARY KEY,
    notifications_enabled INTEGER NOT NULL DEFAULT 0,
    roles_enabled INTEGER NOT NULL DEFAULT 0,
    channel_id INTEGER,
    boost_message TEXT NOT NULL,
    unboost_message TEXT NOT NULL
)
"""


class FakePool:
    db_type = "mongodb"

    def __init__(self, documents=None):
        self.collection = Collection(documents)

    def documents(self, name):
        assert name == "booster_config"
        return MongoDocuments(name, self.collection)


def _config(**overrides):
    config = {
        "notifications_enabled": True,
        "roles_enabled": False,
        "channel_id": CHANNEL,
        "boost_message": "Thanks {user}!",
        "unboost_message": "Bye {user}!",
    }
    config.update(overrides)
    return config


def test_a_missing_config_reads_as_the_defaults():
    config = asyncio.run(get_booster_config(FakePool(), GUILD))

    assert config == {
        "notifications_enabled": False,
        "roles_enabled": False,
        "channel_id": None,
        "boost_message": DEFAULT_BOOST_MESSAGE,
        "unboost_message": DEFAULT_UNBOOST_MESSAGE,
    }


def test_a_saved_config_is_one_document_per_guild():
    pool = FakePool()

    asyncio.run(save_booster_config(pool, GUILD, _config()))

    stored = pool.collection.documents[GUILD]
    assert stored["guild_id"] == GUILD
    assert stored["notifications_enabled"] is True
    assert stored["roles_enabled"] is False
    assert stored["channel_id"] == CHANNEL
    assert stored["boost_message"] == "Thanks {user}!"
    assert asyncio.run(get_booster_config(pool, GUILD)) == _config()


def test_a_second_save_replaces_the_document_in_place():
    pool = FakePool()

    asyncio.run(save_booster_config(pool, GUILD, _config()))
    asyncio.run(save_booster_config(
        pool, GUILD, _config(notifications_enabled=False, channel_id=None)
    ))

    assert list(pool.collection.documents) == [GUILD]
    stored = pool.collection.documents[GUILD]
    assert stored["notifications_enabled"] is False
    assert stored["channel_id"] is None


def test_integer_switches_from_the_sql_path_still_read_as_booleans():
    """Production documents hold these switches as 0 and 1."""
    pool = FakePool({
        GUILD: {
            "_id": GUILD,
            "guild_id": GUILD,
            "notifications_enabled": 0,
            "roles_enabled": 1,
            "channel_id": None,
            "boost_message": None,
            "unboost_message": "Gone {user}",
        }
    })

    config = asyncio.run(get_booster_config(pool, GUILD))

    assert config["notifications_enabled"] is False
    assert config["roles_enabled"] is True
    # A blank template falls back to the default wording.
    assert config["boost_message"] == DEFAULT_BOOST_MESSAGE
    assert config["unboost_message"] == "Gone {user}"


def test_the_config_round_trips_on_sqlite():
    async def scenario():
        connection = await aiosqlite.connect(":memory:")
        try:
            pool = SQLitePool(connection)
            await pool.execute(SQLITE_SCHEMA)
            await save_booster_config(pool, GUILD, _config())
            loaded = await get_booster_config(pool, GUILD)
            raw = await pool.fetchrow(
                "SELECT notifications_enabled, roles_enabled FROM booster_config "
                "WHERE guild_id = $1",
                GUILD,
            )
            return loaded, raw
        finally:
            await connection.close()

    loaded, raw = asyncio.run(scenario())
    assert loaded == _config()
    # The table keeps its INTEGER switches, as the SQL path left them.
    assert raw["notifications_enabled"] == 1
    assert raw["roles_enabled"] == 0
