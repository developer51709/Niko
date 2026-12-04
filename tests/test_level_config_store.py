"""Leveling configuration on the document API.

One document per guild. The two list columns are declared JSON columns, so the
cog writes and reads real Python lists and dicts; the card colours are plain text
columns and stay JSON-encoded. A guild with no document reads as the defaults,
which is what a server that has never opened the leveling panel sees.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import aiosqlite

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from cogs.leveling.cog import DEFAULT_GUILD_LEVEL_CONFIG, Leveling  # noqa: E402
from database import SQLitePool  # noqa: E402
from database.documents import MongoDocuments  # noqa: E402
from mongo_fake import Collection  # noqa: E402

SQLITE_SCHEMA = """
CREATE TABLE level_config (
    guild_id          INTEGER PRIMARY KEY,
    xp_enabled        INTEGER DEFAULT 1,
    xp_multiplier     REAL DEFAULT 1,
    xp_cooldown       INTEGER DEFAULT 0,
    level_up_channel  INTEGER,
    level_up_message  TEXT,
    level_roles       TEXT DEFAULT '{}',
    xp_excluded_channels TEXT DEFAULT '[]',
    xp_vc_enabled     INTEGER DEFAULT 0,
    card_accent       TEXT,
    card_bg_top       TEXT,
    card_bg_bottom    TEXT,
    level_up_image    TEXT
)
"""

CONFIG = {
    "xp_enabled": True,
    "xp_multiplier": 2.5,
    "xp_cooldown": 60,
    "level_up_channel": 4242,
    "level_up_message": "Level {level}!",
    "level_up_image": "https://example.test/level.png",
    "level_roles": {"5": 111, "10": 222},
    "xp_excluded_channels": [10, 11],
    "xp_vc_enabled": True,
    "card_accent": [255, 0, 0],
    "card_bg_top": None,
    "card_bg_bottom": None,
}


class FakePool:
    db_type = "mongodb"

    def __init__(self):
        self.collections = {}

    def documents(self, name):
        return MongoDocuments(name, self.collections.setdefault(name, Collection()))


def _cog(pool):
    cog = object.__new__(Leveling)
    cog.bot = SimpleNamespace(cxn=pool)
    return cog


def test_a_saved_config_reads_back_with_its_lists_intact():
    pool = FakePool()
    cog = _cog(pool)

    asyncio.run(cog._save_guild_cfg(7, dict(CONFIG)))
    cfg = asyncio.run(cog._guild_cfg(7))

    assert cfg["xp_enabled"] is True
    assert cfg["xp_multiplier"] == 2.5
    assert cfg["xp_cooldown"] == 60
    assert cfg["level_up_channel"] == 4242
    assert cfg["level_roles"] == {"5": 111, "10": 222}
    assert cfg["xp_excluded_channels"] == [10, 11]
    assert cfg["xp_vc_enabled"] is True
    assert cfg["card_accent"] == [255, 0, 0]
    assert cfg["card_bg_top"] is None
    assert cfg["level_up_image"] == "https://example.test/level.png"

    stored = pool.collections["level_config"].documents[7]
    assert stored["guild_id"] == 7
    assert stored["xp_enabled"] == 1 and stored["xp_vc_enabled"] == 1
    assert stored["level_roles"] == {"5": 111, "10": 222}
    assert json.loads(stored["card_accent"]) == [255, 0, 0]


def test_a_guild_with_no_document_reads_the_defaults():
    pool = FakePool()
    cog = _cog(pool)

    cfg = asyncio.run(cog._guild_cfg(99))

    assert cfg == DEFAULT_GUILD_LEVEL_CONFIG
    assert asyncio.run(cog._has_guild_cfg(99)) is False


def test_saving_twice_keeps_one_document():
    pool = FakePool()
    cog = _cog(pool)

    asyncio.run(cog._save_guild_cfg(7, dict(CONFIG)))
    asyncio.run(cog._save_guild_cfg(7, {**CONFIG, "xp_enabled": False}))
    cfg = asyncio.run(cog._guild_cfg(7))

    assert len(pool.collections["level_config"].documents) == 1
    assert cfg["xp_enabled"] is False
    assert cfg["level_roles"] == {"5": 111, "10": 222}
    assert asyncio.run(cog._has_guild_cfg(7)) is True


def test_a_single_field_update_leaves_the_rest_of_the_config_alone():
    pool = FakePool()
    cog = _cog(pool)
    asyncio.run(cog._save_guild_cfg(7, dict(CONFIG)))

    asyncio.run(
        pool.documents("level_config").update(
            {"guild_id": 7}, {"$set": {"xp_excluded_channels": [9]}}
        )
    )
    cfg = asyncio.run(cog._guild_cfg(7))

    assert cfg["xp_excluded_channels"] == [9]
    assert cfg["level_roles"] == {"5": 111, "10": 222}
    assert cfg["xp_multiplier"] == 2.5


def test_the_sqlite_table_round_trips_the_json_columns():
    async def scenario():
        connection = await aiosqlite.connect(":memory:")
        try:
            pool = SQLitePool(connection)
            await pool.execute(SQLITE_SCHEMA)
            cog = _cog(pool)
            await cog._save_guild_cfg(7, dict(CONFIG))
            cfg = await cog._guild_cfg(7)
            row = await pool.fetchrow(
                "SELECT level_roles, xp_excluded_channels, card_accent, xp_enabled "
                "FROM level_config WHERE guild_id = $1",
                7,
            )
            return cfg, row, await cog._guild_cfg(8)
        finally:
            await connection.close()

    cfg, row, missing = asyncio.run(scenario())

    assert cfg["level_roles"] == {"5": 111, "10": 222}
    assert cfg["xp_excluded_channels"] == [10, 11]
    assert json.loads(row["level_roles"]) == {"5": 111, "10": 222}
    assert json.loads(row["xp_excluded_channels"]) == [10, 11]
    assert row["xp_enabled"] == 1
    assert missing == DEFAULT_GUILD_LEVEL_CONFIG
