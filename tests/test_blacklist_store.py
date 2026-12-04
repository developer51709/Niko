"""The user blacklist store on the document API.

One document per blacklisted member, keyed by ``id``. The manager keeps its
in-memory cache, so these tests pin both the documents it writes and the cache
it answers hot-path checks from.
"""

from __future__ import annotations

import asyncio
import sys
import time
import unittest
from pathlib import Path

import aiosqlite

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

import database  # noqa: E402
from config.ids import OWNER_IDS  # noqa: E402
from database import SQLitePool  # noqa: E402
from database.documents import MongoDocuments  # noqa: E402
from mongo_fake import Collection  # noqa: E402
from utils.moderation.manager import BlacklistManager  # noqa: E402

OWNER = next(iter(OWNER_IDS))
OTHER = 424242424242424242

SQLITE_SCHEMA = (
    """
    CREATE TABLE blacklist_users (
        id         INTEGER PRIMARY KEY,
        reason     TEXT,
        timestamp  REAL,
        added_by   INTEGER,
        expires_at REAL,
        status     TEXT,
        appeal_id  TEXT,
        appealable INTEGER NOT NULL DEFAULT 1
    )
    """,
    """
    CREATE TABLE blacklist_guilds (
        id         INTEGER PRIMARY KEY,
        reason     TEXT,
        timestamp  REAL,
        added_by   INTEGER,
        status     TEXT,
        appeal_id  TEXT
    )
    """,
    """
    CREATE TABLE abuse_strikes (
        user_id    INTEGER PRIMARY KEY,
        strikes    INTEGER NOT NULL DEFAULT 0,
        updated_at REAL    NOT NULL
    )
    """,
)


def _document(user_id, *, status="active", expires_at=None, **extra):
    return {
        "id": int(user_id),
        "reason": "spam",
        "timestamp": 1.0,
        "added_by": None,
        "expires_at": expires_at,
        "status": status,
        "appeal_id": None,
        "appealable": 1,
        **extra,
    }


class FakePool:
    """The blacklist document store over an in-memory Mongo fake."""

    db_type = "mongodb"

    def __init__(self):
        self.users = Collection()
        self.statements = []

    def documents(self, name):
        assert name == "blacklist_users", name
        return MongoDocuments(name, self.users)

    async def execute(self, sql, *args):
        self.statements.append((" ".join(sql.split()), args))

    async def fetch(self, sql, *args):
        self.statements.append((" ".join(sql.split()), args))
        return []  # No guild rows: this store test only covers users.

    async def fetchrow(self, sql, *args):
        return None


class _ManagerCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._previous_pool = database._shared_pool
        self._previous_manager = BlacklistManager._instance
        BlacklistManager._instance = None
        self.addCleanup(self._restore)

    def _restore(self):
        database._shared_pool = self._previous_pool
        BlacklistManager._instance = self._previous_manager

    def _install(self, pool):
        database._shared_pool = pool
        BlacklistManager._instance = None
        return pool


class MongoShapeTests(_ManagerCase):
    async def test_load_reads_active_and_legacy_rows(self):
        pool = self._install(FakePool())
        pool.users.documents[1] = _document(1)
        pool.users.documents[2] = _document(2)
        pool.users.documents[2].pop("status")  # Legacy row written before the column.
        pool.users.documents[3] = _document(3, status="appealed")

        manager = BlacklistManager()
        await manager.load()

        self.assertEqual(sorted(entry["id"] for entry in manager.get_user_entries()), [1, 2])

    async def test_expired_rows_are_removed_on_load(self):
        pool = self._install(FakePool())
        pool.users.documents[1] = _document(1, expires_at=time.time() - 60)
        pool.users.documents[2] = _document(2, expires_at=time.time() + 600)
        pool.users.documents[3] = _document(3, expires_at=None)

        manager = BlacklistManager()
        await manager.load()

        self.assertEqual(sorted(pool.users.documents), [2, 3])
        self.assertEqual(sorted(entry["id"] for entry in manager.get_user_entries()), [2, 3])

    async def test_add_upserts_and_resets_the_appeal_state(self):
        pool = self._install(FakePool())
        pool.users.documents[5] = _document(
            5, status="appealed", appeal_id="appeal-1"
        )
        manager = BlacklistManager()

        added = await manager.add_user(
            5, reason="ban evasion", added_by=9, expires_at=None, appealable=False
        )

        self.assertTrue(added)
        self.assertEqual(list(pool.users.documents), [5])
        document = pool.users.documents[5]
        self.assertEqual(document["reason"], "ban evasion")
        self.assertEqual(document["added_by"], 9)
        self.assertEqual(document["status"], "active")
        self.assertIsNone(document["appeal_id"])
        self.assertEqual(document["appealable"], 0)
        entry = manager.get_user_entry(5)
        self.assertIsNotNone(entry)
        self.assertFalse(entry["appealable"])

    async def test_an_expired_entry_is_replaced_by_adding_it_again(self):
        pool = self._install(FakePool())
        pool.users.documents[5] = _document(5, expires_at=time.time() - 60)
        manager = BlacklistManager()

        self.assertTrue(await manager.add_user(5, reason="again"))

        self.assertEqual(list(pool.users.documents), [5])
        self.assertIsNone(pool.users.documents[5]["expires_at"])
        self.assertIsNotNone(manager.get_user_entry(5))

    async def test_a_reason_edit_and_a_removal_go_through_the_store(self):
        pool = self._install(FakePool())
        manager = BlacklistManager()
        await manager.add_user(5, reason="spam")

        self.assertTrue(await manager.update_user_reason(5, "ban evasion"))
        self.assertEqual(pool.users.documents[5]["reason"], "ban evasion")
        self.assertEqual(manager.get_user_entry(5)["reason"], "ban evasion")

        self.assertTrue(await manager.remove_user(5))
        self.assertEqual(list(pool.users.documents), [])
        self.assertIsNone(manager.get_user_entry(5))

    async def test_the_owner_is_refused_and_never_written(self):
        pool = self._install(FakePool())
        manager = BlacklistManager()

        self.assertFalse(await manager.add_user(OWNER, reason="test", added_by=OWNER))

        self.assertEqual(list(pool.users.documents), [])
        self.assertIsNone(manager.get_user_entry(OWNER))
        self.assertFalse(manager.is_user_blacklisted(OWNER))


class SQLiteTests(_ManagerCase):
    async def _pool(self):
        connection = await aiosqlite.connect(":memory:")
        self.addAsyncCleanup(connection.close)
        pool = SQLitePool(connection)
        for statement in SQLITE_SCHEMA:
            await pool.execute(statement)
        return self._install(pool), pool

    async def test_legacy_and_expired_rows_round_trip_on_sqlite(self):
        _, pool = await self._pool()
        await pool.execute(
            "INSERT INTO blacklist_users (id, reason, timestamp, status, expires_at) "
            "VALUES ($1, $2, $3, NULL, NULL)",
            1, "legacy", 1.0,
        )
        await pool.execute(
            "INSERT INTO blacklist_users (id, reason, timestamp, status, expires_at) "
            "VALUES ($1, $2, $3, 'active', $4)",
            2, "old", 1.0, time.time() - 60,
        )
        await pool.execute(
            "INSERT INTO blacklist_users (id, reason, timestamp, status, expires_at) "
            "VALUES ($1, $2, $3, 'active', NULL)",
            3, "kept", 1.0,
        )

        manager = BlacklistManager()
        await manager.load()

        rows = await pool.fetch("SELECT id FROM blacklist_users ORDER BY id")
        self.assertEqual([row["id"] for row in rows], [1, 3])
        self.assertEqual(sorted(entry["id"] for entry in manager.get_user_entries()), [1, 3])

    async def test_add_edit_and_remove_round_trip_on_sqlite(self):
        _, pool = await self._pool()
        manager = BlacklistManager()

        self.assertTrue(await manager.add_user(5, reason="spam", added_by=9, appealable=False))
        self.assertTrue(await manager.update_user_reason(5, "ban evasion"))
        row = await pool.fetchrow(
            "SELECT reason, added_by, status, appeal_id, appealable FROM blacklist_users "
            "WHERE id = $1",
            5,
        )
        self.assertEqual(row["reason"], "ban evasion")
        self.assertEqual(row["added_by"], 9)
        self.assertEqual(row["status"], "active")
        self.assertIsNone(row["appeal_id"])
        self.assertEqual(row["appealable"], 0)

        self.assertTrue(await manager.remove_user(5))
        self.assertIsNone(await pool.fetchrow("SELECT id FROM blacklist_users WHERE id = $1", 5))
