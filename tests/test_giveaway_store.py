"""Giveaways, participants and giveaway bans on the document API.

A giveaway is one document keyed by its message id, an entry is one document
keyed by (message id, member), and a ban is one document keyed by (server,
member). The behaviours pinned here are the ones the commands rely on: a member
can hold a single entry, the requirements text is stored verbatim, the same
member can be banned in one server and still enter another, and a ban only
clears entries from giveaways that are still running.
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

from cogs.giveaway.cog import Giveaway, _is_active  # noqa: E402
from database import SQLitePool  # noqa: E402
from database.documents import MongoDocuments  # noqa: E402
from mongo_fake import Collection  # noqa: E402

GUILD = 111
OTHER_GUILD = 222
MEMBER = 901
REQUIREMENTS = '{"account_age_days": 7, "role_ids": []}'

SQLITE_SCHEMA = (
    """
    CREATE TABLE giveaways (
        message_id    INTEGER PRIMARY KEY,
        channel_id    INTEGER,
        guild_id      INTEGER,
        prize         TEXT,
        winners_count INTEGER,
        end_time      TEXT,
        ended         BOOLEAN DEFAULT 0,
        host_id       INTEGER,
        requirements  TEXT,
        locked        INTEGER DEFAULT 0
    )
    """,
    """
    CREATE TABLE participants (
        message_id INTEGER,
        user_id    INTEGER,
        PRIMARY KEY (message_id, user_id)
    )
    """,
    """
    CREATE TABLE giveaway_bans (
        guild_id   INTEGER,
        user_id    INTEGER,
        banned_by  INTEGER,
        created_at TEXT,
        PRIMARY KEY (guild_id, user_id)
    )
    """,
)


class FakePool:
    db_type = "mongodb"

    def __init__(self):
        self.collections = {}

    def documents(self, name):
        return MongoDocuments(name, self.collections.setdefault(name, Collection()))


def _run(coroutine):
    return asyncio.run(coroutine)


def _giveaway(pool, message_id, guild_id=GUILD, ended=False, end_time="2999-01-01T00:00:00+00:00"):
    return pool.documents("giveaways").write({
        "message_id": message_id,
        "channel_id": 500,
        "guild_id": guild_id,
        "prize": "Nitro",
        "winners_count": 1,
        "end_time": end_time,
        "ended": ended,
        "host_id": 900,
        "requirements": REQUIREMENTS,
    })


def test_an_entry_is_stored_once_under_its_composite_key():
    pool = FakePool()
    store = pool.documents("participants")

    _run(store.write({"message_id": 7, "user_id": MEMBER}))
    _run(store.write({"message_id": 7, "user_id": MEMBER}))

    documents = _run(store.read())
    assert len(documents) == 1
    assert documents[0]["_id"] == f"7_{MEMBER}"
    assert _run(store.read_one({"message_id": 7, "user_id": MEMBER})) is not None
    assert [row["user_id"] for row in _run(store.read({"message_id": 7}))] == [MEMBER]


def test_a_giveaway_round_trips_and_its_requirements_are_verbatim():
    pool = FakePool()
    store = pool.documents("giveaways")

    _run(_giveaway(pool, 555))
    document = _run(store.read_one({"message_id": 555}))

    assert document["_id"] == 555
    assert document["prize"] == "Nitro"
    # Stored as the same JSON text the SQL path wrote, parsed back on read.
    assert pool.collections["giveaways"].documents[555]["requirements"] == REQUIREMENTS
    assert document["requirements"] == {"account_age_days": 7, "role_ids": []}
    assert _is_active(document)

    _run(store.update({"message_id": 555}, {"$set": {"ended": 1}}))
    assert _is_active(_run(store.read_one({"message_id": 555}))) is False


def test_a_ban_is_scoped_to_one_server():
    pool = FakePool()
    bans = pool.documents("giveaway_bans")
    _run(bans.write({
        "guild_id": GUILD, "user_id": MEMBER, "banned_by": 900,
        "created_at": "2026-01-01T00:00:00+00:00",
    }))

    assert _run(bans.read_one({"guild_id": GUILD, "user_id": MEMBER})) is not None
    assert _run(bans.read_one({"guild_id": OTHER_GUILD, "user_id": MEMBER})) is None
    assert _run(bans.read({"guild_id": GUILD}))[0]["_id"] == f"{GUILD}_{MEMBER}"

    _run(bans.delete({"guild_id": GUILD, "user_id": MEMBER}))
    assert _run(bans.read({"guild_id": GUILD})) == []


def test_a_ban_clears_entries_only_in_running_giveaways():
    pool = FakePool()
    cog = Giveaway.__new__(Giveaway)
    cog.bot = SimpleNamespace(cxn=pool)

    _run(_giveaway(pool, 1))
    _run(_giveaway(pool, 2, ended=True))
    _run(_giveaway(pool, 3, guild_id=OTHER_GUILD))
    entries = pool.documents("participants")
    for message_id in (1, 2, 3):
        _run(entries.write({"message_id": message_id, "user_id": MEMBER}))

    cleared = _run(cog._clear_entries(GUILD, MEMBER))

    assert cleared == 1
    assert _run(entries.read({"message_id": 1})) == []
    assert _run(entries.read({"message_id": 2})) != []
    assert _run(entries.read({"message_id": 3})) != []


def test_the_sqlite_tables_serve_the_same_operations():
    async def scenario():
        connection = await aiosqlite.connect(":memory:")
        try:
            pool = SQLitePool(connection)
            for statement in SQLITE_SCHEMA:
                await pool.execute(statement)
            await _giveaway(pool, 555)
            entries = pool.documents("participants")
            await entries.write({"message_id": 555, "user_id": MEMBER})
            await entries.write({"message_id": 555, "user_id": MEMBER})
            bans = pool.documents("giveaway_bans")
            await bans.write({
                "guild_id": GUILD, "user_id": MEMBER, "banned_by": 900,
                "created_at": "2026-01-01T00:00:00+00:00",
            })
            giveaway = await pool.fetchrow(
                "SELECT prize, requirements, ended, locked FROM giveaways WHERE message_id = $1",
                555,
            )
            rows = await pool.fetch(
                "SELECT message_id, user_id FROM participants WHERE message_id = $1", 555
            )
            banned = await pool.fetch(
                "SELECT guild_id, user_id FROM giveaway_bans WHERE guild_id = $1", GUILD
            )
            return giveaway, rows, banned, await entries.read({"message_id": 555})
        finally:
            await connection.close()

    giveaway, rows, banned, documents = _run(scenario())
    assert giveaway["prize"] == "Nitro"
    assert giveaway["requirements"] == REQUIREMENTS
    assert giveaway["ended"] == 0
    assert giveaway["locked"] == 0
    assert len(rows) == 1
    assert (banned[0]["guild_id"], banned[0]["user_id"]) == (GUILD, MEMBER)
    assert len(documents) == 1
