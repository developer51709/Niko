"""The abuse strike store on the document API.

One document per struck member, keyed by ``user_id``. The strike count is what
drives the escalation (an hour, then a day, then permanent), so these tests pin
both the stored document and the escalation the manager reports.
"""

from __future__ import annotations

import sqlite3
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import database  # noqa: E402
from config.ids import OWNER_IDS  # noqa: E402
from database import _convert_query, _make_row, _serialize_args  # noqa: E402
from utils.moderation.manager import BlacklistManager  # noqa: E402

OWNER = next(iter(OWNER_IDS))
MEMBER = 424242424242424242

SCHEMA = (
    "CREATE TABLE IF NOT EXISTS blacklist_users (id INTEGER PRIMARY KEY, reason TEXT, "
    "timestamp REAL, added_by INTEGER, expires_at REAL, status TEXT, appeal_id TEXT, "
    "appealable INTEGER NOT NULL DEFAULT 1)",
    "CREATE TABLE IF NOT EXISTS blacklist_guilds (id INTEGER PRIMARY KEY, reason TEXT, "
    "timestamp REAL, added_by INTEGER, status TEXT, appeal_id TEXT)",
    "CREATE TABLE IF NOT EXISTS abuse_strikes (user_id INTEGER PRIMARY KEY, "
    "strikes INTEGER NOT NULL DEFAULT 0, updated_at REAL NOT NULL)",
)


class FakePool:
    """The bot's async pool over a real SQLite database.

    The document API therefore generates its own SQL against the same table the
    bot used to write by hand, which is the round trip these tests check.
    """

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

    def strike_row(self, user_id):
        cursor = self.db.execute(
            "SELECT user_id, strikes, updated_at FROM abuse_strikes WHERE user_id = ?",
            (int(user_id),),
        )
        row = cursor.fetchone()
        return dict(zip(("user_id", "strikes", "updated_at"), row)) if row else None


class AbuseStrikeStoreTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._previous_pool = database._shared_pool
        self._previous_manager = BlacklistManager._instance
        BlacklistManager._instance = None
        self.addCleanup(self._restore)

    def _restore(self):
        database._shared_pool = self._previous_pool
        BlacklistManager._instance = self._previous_manager

    def _install(self):
        pool = FakePool()
        database._shared_pool = pool
        BlacklistManager._instance = None
        return pool

    async def test_a_strike_escalates_and_never_passes_three(self):
        pool = self._install()
        manager = BlacklistManager()

        first = await manager.register_abuse_strike(MEMBER, reason="spamming")
        self.assertEqual(first["strikes"], 1)
        self.assertFalse(first["permanent"])
        self.assertAlmostEqual(first["expires_at"], time.time() + 60 * 60, delta=5)

        second = await manager.register_abuse_strike(MEMBER, reason="spamming")
        self.assertEqual(second["strikes"], 2)
        self.assertFalse(second["permanent"])
        self.assertAlmostEqual(second["expires_at"], time.time() + 24 * 60 * 60, delta=5)

        third = await manager.register_abuse_strike(MEMBER, reason="spamming")
        self.assertEqual(third["strikes"], 3)
        self.assertTrue(third["permanent"])
        self.assertIsNone(third["expires_at"])

        fourth = await manager.register_abuse_strike(MEMBER, reason="spamming")
        self.assertEqual(fourth["strikes"], 3, "a fourth strike must stay capped")
        self.assertTrue(fourth["permanent"])

        stored = pool.strike_row(MEMBER)
        self.assertEqual(stored["strikes"], 3)
        self.assertIsInstance(stored["updated_at"], float)

    async def test_the_owner_clear_removes_only_their_strikes(self):
        pool = self._install()
        pool.db.execute("INSERT INTO abuse_strikes VALUES (?, ?, ?)", (int(OWNER), 3, 1.0))
        pool.db.execute("INSERT INTO abuse_strikes VALUES (?, ?, ?)", (int(MEMBER), 2, 1.0))
        pool.db.commit()

        await BlacklistManager().load()

        self.assertIsNone(pool.strike_row(OWNER))
        self.assertEqual(pool.strike_row(MEMBER)["strikes"], 2)

    async def test_strikes_are_scoped_to_the_struck_member(self):
        pool = self._install()
        manager = BlacklistManager()

        await manager.register_abuse_strike(MEMBER, reason="spamming")
        await manager.register_abuse_strike(MEMBER + 1, reason="spamming")

        self.assertEqual(pool.strike_row(MEMBER)["strikes"], 1)
        self.assertEqual(pool.strike_row(MEMBER + 1)["strikes"], 1)


if __name__ == "__main__":
    unittest.main()
