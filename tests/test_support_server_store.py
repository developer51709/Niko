"""The support-server config and panel registry on the document API.

One config document per support guild holding the role and channel id maps as
JSON text, and one panel document per (guild, panel key). The behaviours pinned
here are the ones `.staff supportsetup`, the invite refresh and the scam-review
channel depend on: a rebuild never drops the saved invite, and reposting a panel
replaces its registry entry instead of adding a second one.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import aiosqlite
import discord

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from config.ids import SUPPORT_GUILD  # noqa: E402
from cogs.automod import mrbeast_scam  # noqa: E402
from cogs.staff import support_server, support_setup  # noqa: E402
from database import SQLitePool  # noqa: E402
from database.documents import MongoDocuments  # noqa: E402
from mongo_fake import Collection  # noqa: E402

SQLITE_SCHEMA = (
    """
    CREATE TABLE support_server_config (
        guild_id INTEGER PRIMARY KEY, role_ids TEXT, channel_ids TEXT,
        invite_url TEXT, updated_at TEXT
    )
    """,
    """
    CREATE TABLE support_server_panels (
        guild_id INTEGER, panel_key TEXT, channel_id INTEGER,
        message_id INTEGER, updated_at TEXT, PRIMARY KEY (guild_id, panel_key)
    )
    """,
)


class FakePool:
    db_type = "mongodb"

    def __init__(self):
        self.collections = {}

    def documents(self, name):
        return MongoDocuments(name, self.collections.setdefault(name, Collection()))

    def stored(self, name):
        return list(self.collections.get(name, Collection()).documents.values())


def _bot(pool):
    return SimpleNamespace(cxn=pool)


def test_an_unconfigured_support_server_reads_as_empty():
    pool = FakePool()

    assert asyncio.run(support_server.get_support_ids(_bot(pool))) == {
        "roles": {}, "channels": {},
    }
    assert asyncio.run(support_server.get_support_invite(_bot(pool))) is None


def test_persisting_ids_keeps_the_saved_invite_and_updates_the_maps():
    pool = FakePool()
    bot = _bot(pool)
    guild = SimpleNamespace(id=SUPPORT_GUILD)

    asyncio.run(support_server.persist_support_ids(bot, guild, {"staff": 12}, {"welcome": 21}))
    asyncio.run(
        pool.documents("support_server_config").update(
            {"guild_id": SUPPORT_GUILD},
            {"$set": {"invite_url": "https://discord.gg/saved"}},
        )
    )
    asyncio.run(support_server.persist_support_ids(bot, guild, {"staff": 13}, {"welcome": 22}))

    [document] = pool.stored("support_server_config")
    assert document["guild_id"] == SUPPORT_GUILD
    assert json.loads(document["role_ids"]) == {"staff": 13}
    assert json.loads(document["channel_ids"]) == {"welcome": 22}
    assert document["invite_url"] == "https://discord.gg/saved"
    assert "updated_at" in document
    ids = asyncio.run(support_server.get_support_ids(bot))
    assert ids == {"roles": {"staff": 13}, "channels": {"welcome": 22}}


def test_config_writes_are_refused_for_another_guild():
    pool = FakePool()
    guild = SimpleNamespace(id=1234)

    try:
        asyncio.run(
            support_server.persist_support_ids(_bot(pool), guild, {"staff": 1}, {"welcome": 2})
        )
    except ValueError:
        pass
    else:  # pragma: no cover - the guard has to fire
        raise AssertionError("expected the guard to refuse another guild")
    assert pool.stored("support_server_config") == []


def test_the_scam_review_channel_joins_the_existing_channel_map():
    pool = FakePool()
    bot = _bot(pool)
    asyncio.run(
        support_server.persist_support_ids(
            bot, SimpleNamespace(id=SUPPORT_GUILD), {"staff": 12}, {"welcome": 21}
        )
    )
    asyncio.run(
        pool.documents("support_server_config").update(
            {"guild_id": SUPPORT_GUILD}, {"$set": {"invite_url": "https://discord.gg/saved"}}
        )
    )

    original = mrbeast_scam.SCAM_REVIEW_CHANNEL
    try:
        asyncio.run(mrbeast_scam.set_review_channel(bot, 41))
    finally:
        mrbeast_scam.SCAM_REVIEW_CHANNEL = original

    [document] = pool.stored("support_server_config")
    assert json.loads(document["channel_ids"]) == {"welcome": 21, "scam_review": 41}
    assert json.loads(document["role_ids"]) == {"staff": 12}
    assert document["invite_url"] == "https://discord.gg/saved"


def test_posting_a_panel_twice_keeps_one_registry_entry():
    pool = FakePool()

    asyncio.run(support_setup._save_support_panel_record(pool, SUPPORT_GUILD, "welcome", 31, 51))
    asyncio.run(support_setup._save_support_panel_record(pool, SUPPORT_GUILD, "welcome", 32, 52))
    asyncio.run(support_setup._save_support_panel_record(pool, 99, "welcome", 33, 53))

    entries = {
        (document["guild_id"], document["panel_key"]): document
        for document in pool.stored("support_server_panels")
    }
    assert set(entries) == {(SUPPORT_GUILD, "welcome"), (99, "welcome")}
    assert (entries[(SUPPORT_GUILD, "welcome")]["channel_id"],
            entries[(SUPPORT_GUILD, "welcome")]["message_id"]) == (32, 52)
    assert (entries[(99, "welcome")]["channel_id"],
            entries[(99, "welcome")]["message_id"]) == (33, 53)


def test_a_panel_is_addressed_by_its_composite_key():
    pool = FakePool()
    store = pool.documents("support_server_panels")
    asyncio.run(store.write({
        "guild_id": SUPPORT_GUILD, "panel_key": "welcome",
        "channel_id": 31, "message_id": 51, "updated_at": "2026-01-01 00:00:00",
    }))
    asyncio.run(store.write({
        "guild_id": 99, "panel_key": "welcome",
        "channel_id": 32, "message_id": 52, "updated_at": "2026-01-01 00:00:00",
    }))

    found = asyncio.run(store.read_one({"guild_id": SUPPORT_GUILD, "panel_key": "welcome"}))
    assert found["message_id"] == 51
    assert asyncio.run(
        store.delete({"guild_id": SUPPORT_GUILD, "panel_key": "welcome"})
    ) == 1
    assert asyncio.run(store.read_one({"guild_id": SUPPORT_GUILD, "panel_key": "welcome"})) is None
    assert asyncio.run(
        store.read_one({"guild_id": 99, "panel_key": "welcome"})
    )["message_id"] == 52


def test_a_saved_invite_is_read_back():
    pool = FakePool()
    channel = SimpleNamespace(
        id=31, create_invite=mock.AsyncMock(return_value=SimpleNamespace(url="https://discord.gg/x"))
    )
    guild = SimpleNamespace(id=SUPPORT_GUILD, get_channel=lambda _: channel)
    bot = _bot(pool)

    url = asyncio.run(
        support_server.create_support_invite(bot, guild, {"welcome": 31, "general": 32})
    )

    assert url == "https://discord.gg/x"
    assert asyncio.run(support_server.get_support_invite(bot)) == url


def test_the_sqlite_tables_serve_the_same_writes():
    async def scenario():
        connection = await aiosqlite.connect(":memory:")
        try:
            pool = SQLitePool(connection)
            for statement in SQLITE_SCHEMA:
                await pool.execute(statement)
            bot = _bot(pool)
            guild = SimpleNamespace(id=SUPPORT_GUILD)
            await support_server.persist_support_ids(bot, guild, {"staff": 12}, {"welcome": 21})
            await support_server.persist_support_ids(bot, guild, {"staff": 13}, {"welcome": 22})
            await support_setup._save_support_panel_record(pool, SUPPORT_GUILD, "welcome", 31, 51)
            await support_setup._save_support_panel_record(pool, SUPPORT_GUILD, "welcome", 32, 52)
            config = await pool.fetchrow(
                "SELECT role_ids, channel_ids FROM support_server_config WHERE guild_id = $1",
                SUPPORT_GUILD,
            )
            panel = await pool.fetchrow(
                "SELECT channel_id, message_id FROM support_server_panels "
                "WHERE guild_id = $1 AND panel_key = $2",
                SUPPORT_GUILD, "welcome",
            )
            return config, panel
        finally:
            await connection.close()

    config, panel = asyncio.run(scenario())
    assert json.loads(config["role_ids"]) == {"staff": 13}
    assert json.loads(config["channel_ids"]) == {"welcome": 22}
    assert (panel["channel_id"], panel["message_id"]) == (32, 52)
