"""Roleplay action/block state on the document API.

Both stores are per-message state rather than guild config: a card's "do it
back" button resolves the action by ``message_id``, and a block is addressed by
the exact ``(blocker, blocked)`` pair.  The behaviours pinned here are the ones
the buttons depend on — an action is claimable exactly once, and a block only
applies to that direction of the pair.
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

from cogs.fun import roleplay  # noqa: E402
from database import SQLitePool  # noqa: E402
from database.documents import MongoDocuments  # noqa: E402
from mongo_fake import Collection  # noqa: E402

SQLITE_SCHEMA = (
    """
    CREATE TABLE roleplay_actions (
        message_id INTEGER PRIMARY KEY,
        guild_id   INTEGER,
        channel_id INTEGER NOT NULL,
        action     TEXT    NOT NULL,
        actor_id   INTEGER NOT NULL,
        target_id  INTEGER NOT NULL,
        gif        TEXT    NOT NULL,
        title      TEXT    NOT NULL,
        desc       TEXT    NOT NULL,
        footer     TEXT,
        used       INTEGER NOT NULL DEFAULT 0
    )
    """,
    """
    CREATE TABLE roleplay_blocks (
        blocker_id  INTEGER NOT NULL,
        blocked_id  INTEGER NOT NULL,
        created_at  TEXT NOT NULL DEFAULT (datetime('now')),
        PRIMARY KEY (blocker_id, blocked_id)
    )
    """,
)

FIELDS = {
    "message_id": 7001,
    "guild_id": 55,
    "channel_id": 66,
    "action": "hug",
    "actor_id": 111,
    "target_id": 222,
    "gif": "https://example/gif",
    "title": "Hugs",
    "desc": "hugs tightly",
    "footer": None,
}


class FakePool:
    db_type = "mongodb"

    def __init__(self):
        self.collections = {}

    def documents(self, name):
        return MongoDocuments(name, self.collections.setdefault(name, Collection()))


def _cog(pool):
    cog = object.__new__(roleplay.RolePlayCog)
    cog.bot = SimpleNamespace(cxn=pool)
    return cog


def _store(pool, **overrides):
    values = {**FIELDS, **overrides}
    return asyncio.run(_cog(pool)._store_action(**values))


def test_an_action_round_trips_by_message_id():
    pool = FakePool()
    _store(pool)

    row = asyncio.run(
        pool.documents("roleplay_actions").read_one({"message_id": 7001})
    )

    assert row["message_id"] == 7001
    assert row["guild_id"] == 55
    assert row["channel_id"] == 66
    assert row["action"] == "hug"
    assert row["actor_id"] == 111
    assert row["target_id"] == 222
    assert row["gif"] == "https://example/gif"
    assert row["title"] == "Hugs"
    assert row["desc"] == "hugs tightly"
    assert row["footer"] is None
    # The table default, written explicitly so MongoDB rows carry it too.
    assert row["used"] == 0


def test_an_action_can_only_be_claimed_once():
    pool = FakePool()
    _store(pool)
    cog = _cog(pool)

    first = asyncio.run(cog._claim_action(7001))
    second = asyncio.run(cog._claim_action(7001))
    row = asyncio.run(
        pool.documents("roleplay_actions").read_one({"message_id": 7001})
    )

    assert (first, second) == (True, False)
    assert row["used"] == 1
    # Claiming an unknown message never reports ownership.
    assert asyncio.run(cog._claim_action(9999)) is False


def test_a_block_applies_only_to_its_own_pair():
    pool = FakePool()
    cog = _cog(pool)

    assert asyncio.run(cog._is_blocked(111, 222)) is False
    assert asyncio.run(cog._add_block(111, 222)) is True

    assert asyncio.run(cog._is_blocked(111, 222)) is True
    # The reverse direction is a different block, not an implied one.
    assert asyncio.run(cog._is_blocked(222, 111)) is False
    # A different member on the same blocker is unaffected.
    assert asyncio.run(cog._is_blocked(111, 333)) is False

    # Re-adding keeps one row and its original timestamp.
    store = pool.documents("roleplay_blocks")
    stored = asyncio.run(store.read_one({"blocker_id": 111, "blocked_id": 222}))
    assert asyncio.run(cog._add_block(111, 222)) is True
    assert asyncio.run(store.count()) == 1
    again = asyncio.run(store.read_one({"blocker_id": 111, "blocked_id": 222}))
    assert again["created_at"] == stored["created_at"]

    assert asyncio.run(cog._remove_block(111, 222)) is True
    assert asyncio.run(cog._is_blocked(111, 222)) is False
    assert pool.collections["roleplay_blocks"].documents == {}


def test_a_missing_database_keeps_the_log_and_continue_behaviour():
    cog = object.__new__(roleplay.RolePlayCog)
    cog.bot = SimpleNamespace(cxn=None)

    asyncio.run(cog._store_action(**FIELDS))
    assert asyncio.run(cog._is_blocked(111, 222)) is False
    assert asyncio.run(cog._add_block(111, 222)) is False
    assert asyncio.run(cog._remove_block(111, 222)) is False
    # Nothing to claim, so the click still owns the action.
    assert asyncio.run(cog._claim_action(7001)) is True


def test_the_sqlite_tables_serve_the_same_operations():
    async def scenario():
        connection = await aiosqlite.connect(":memory:")
        try:
            pool = SQLitePool(connection)
            for statement in SQLITE_SCHEMA:
                await pool.execute(statement)
            cog = _cog(pool)
            await cog._store_action(**FIELDS)
            first = await cog._claim_action(7001)
            second = await cog._claim_action(7001)
            await cog._add_block(111, 222)
            action = await pool.fetchrow(
                "SELECT action, used, guild_id FROM roleplay_actions "
                "WHERE message_id = $1",
                7001,
            )
            block = await pool.fetchrow(
                "SELECT blocker_id, blocked_id, created_at FROM roleplay_blocks"
            )
            blocked = await cog._is_blocked(111, 222)
            await cog._remove_block(111, 222)
            remaining = await pool.fetchval("SELECT COUNT(*) FROM roleplay_blocks")
            return first, second, action, block, blocked, remaining
        finally:
            await connection.close()

    first, second, action, block, blocked, remaining = asyncio.run(scenario())
    assert (first, second) == (True, False)
    assert action["action"] == "hug"
    assert action["used"] == 1
    assert action["guild_id"] == 55
    assert block["created_at"]
    assert blocked is True
    assert remaining == 0
