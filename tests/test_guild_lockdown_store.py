"""The lockdown record store on the document API.

One document per (guild_id, feature), holding what the feature looked like
before the guild blacklist switched it off. These tests pin the composite key,
the saved-state text and the per-feature clearing that the restore step replays.
"""

from __future__ import annotations

import json
import sqlite3
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from database import _convert_query, _make_row, _serialize_args  # noqa: E402
from utils import guild_lockdown  # noqa: E402

GUILD = 4242
OTHER_GUILD = 4343

SCHEMA = (
    "CREATE TABLE IF NOT EXISTS guild_feature_locks ("
    "guild_id INTEGER NOT NULL, feature TEXT NOT NULL, previous_state TEXT, "
    "note TEXT, locked_at TEXT, PRIMARY KEY (guild_id, feature))",
)


class FakePool:
    """The bot's async pool over a real SQLite database."""

    db_type = "sqlite"

    def __init__(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        for statement in SCHEMA:
            self.db.execute(statement)
        self.db.commit()

    async def execute(self, query, *args):
        self.db.execute(_convert_query(query), _serialize_args(list(args)))
        self.db.commit()

    async def fetch(self, query, *args):
        cursor = self.db.execute(_convert_query(query), _serialize_args(list(args)))
        return [_make_row(cursor, row) for row in cursor.fetchall()]

    async def fetchrow(self, query, *args):
        cursor = self.db.execute(_convert_query(query), _serialize_args(list(args)))
        return _make_row(cursor, cursor.fetchone())

    async def fetchval(self, query, *args):
        cursor = self.db.execute(_convert_query(query), _serialize_args(list(args)))
        row = cursor.fetchone()
        return None if row is None else row[0]

    def documents(self, name):
        from database.documents import SQLiteDocuments

        return SQLiteDocuments(self, name)

    def count(self, guild_id):
        cursor = self.db.execute(
            "SELECT COUNT(*) FROM guild_feature_locks WHERE guild_id = ?", (int(guild_id),)
        )
        return int(cursor.fetchone()[0])

    def column(self, guild_id, feature, column):
        cursor = self.db.execute(
            f"SELECT {column} FROM guild_feature_locks "
            "WHERE guild_id = ? AND feature = ?",
            (int(guild_id), feature),
        )
        row = cursor.fetchone()
        return None if row is None else row[0]


class GuildFeatureLockStoreTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_lock_round_trips_with_its_saved_state(self):
        pool = FakePool()

        await guild_lockdown.record_lock(
            pool,
            GUILD,
            "polls",
            previous_state={"enabled": True, "channel_id": 900},
            note="guild blacklist",
        )
        locks = await guild_lockdown.read_locks(pool, GUILD)

        self.assertEqual(len(locks), 1)
        self.assertEqual(locks[0]["feature"], "polls")
        self.assertEqual(locks[0]["previous_state"], {"enabled": True, "channel_id": 900})
        self.assertEqual(locks[0]["note"], "guild blacklist")
        self.assertIsInstance(locks[0]["locked_at"], str)
        self.assertEqual(locks[0]["locked_at"], pool.column(GUILD, "polls", "locked_at"))
        # The column keeps the JSON text the old INSERT wrote.
        self.assertEqual(
            json.loads(pool.column(GUILD, "polls", "previous_state")),
            {"enabled": True, "channel_id": 900},
        )

    async def test_relocking_a_feature_replaces_its_record(self):
        pool = FakePool()

        await guild_lockdown.record_lock(pool, GUILD, "polls", previous_state={"enabled": True})
        await guild_lockdown.record_lock(pool, GUILD, "polls", previous_state={"enabled": False})

        locks = await guild_lockdown.read_locks(pool, GUILD)
        self.assertEqual(pool.count(GUILD), 1)
        self.assertEqual(locks[0]["previous_state"], {"enabled": False})

    async def test_clearing_one_feature_leaves_the_guilds_other_locks(self):
        pool = FakePool()

        await guild_lockdown.record_lock(pool, GUILD, "polls", previous_state={"enabled": True})
        await guild_lockdown.record_lock(pool, GUILD, "starboard", previous_state={"channel_id": 1})
        await guild_lockdown.record_lock(pool, OTHER_GUILD, "polls", previous_state={"enabled": True})

        await guild_lockdown.clear_lock(pool, GUILD, "polls")

        remaining = {lock["feature"] for lock in await guild_lockdown.read_locks(pool, GUILD)}
        self.assertEqual(remaining, {"starboard"})
        self.assertEqual(pool.count(GUILD), 1)
        self.assertEqual(pool.count(OTHER_GUILD), 1)

    async def test_a_guild_without_locks_reads_as_empty(self):
        self.assertEqual(await guild_lockdown.read_locks(FakePool(), GUILD), [])


if __name__ == "__main__":
    unittest.main()
