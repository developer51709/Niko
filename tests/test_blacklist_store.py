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
from types import SimpleNamespace
from unittest import mock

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
from webapp import app  # noqa: E402
from webapp.routes import appeal_routes  # noqa: E402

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
        self.guilds = Collection()
        self.statements = []

    def documents(self, name):
        if name == "blacklist_guilds":
            return MongoDocuments(name, self.guilds)
        assert name == "blacklist_users", name
        return MongoDocuments(name, self.users)

    async def execute(self, sql, *args):
        self.statements.append((" ".join(sql.split()), args))

    async def fetch(self, sql, *args):
        self.statements.append((" ".join(sql.split()), args))
        return []  # Guild rows are read through the document store.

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


class GuildMongoTests(_ManagerCase):
    async def test_a_guild_is_added_edited_loaded_and_removed(self):
        pool = self._install(FakePool())
        manager = BlacklistManager()
        await manager.load()

        self.assertTrue(
            await manager.add_guild(777, reason="abuse", added_by=42, lockdown=False)
        )
        document = pool.guilds.documents[777]
        self.assertEqual(document["id"], 777)
        self.assertEqual(document["reason"], "abuse")
        self.assertEqual(document["added_by"], 42)
        self.assertEqual(document["status"], "active")
        self.assertIsNone(document["appeal_id"])

        # The cache is rebuilt from the stored document on the next load.
        manager.blacklist["guilds"] = []
        manager._loaded = False
        await manager.load()
        self.assertEqual(manager.get_guild_entry(777)["reason"], "abuse")

        self.assertTrue(await manager.update_guild_reason(777, "updated"))
        self.assertEqual(pool.guilds.documents[777]["reason"], "updated")
        self.assertEqual(manager.get_guild_entry(777)["reason"], "updated")

        self.assertTrue(await manager.remove_guild(777, restore=False))
        self.assertNotIn(777, pool.guilds.documents)
        self.assertIsNone(manager.get_guild_entry(777))

    async def test_only_active_guilds_load_and_a_legacy_row_counts_as_active(self):
        pool = self._install(FakePool())
        pool.guilds.documents[9] = {
            "_id": 9, "id": 9, "reason": "legacy", "timestamp": 1.0, "added_by": None,
        }
        pool.guilds.documents[10] = {
            "_id": 10, "id": 10, "reason": "appealed", "timestamp": 1.0,
            "added_by": None, "status": "appealed", "appeal_id": "appeal-1",
        }
        manager = BlacklistManager()

        await manager.load()

        self.assertEqual([entry["id"] for entry in manager.get_guild_entries()], [9])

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

    async def test_guild_add_and_remove_round_trip_on_sqlite(self):
        _, pool = await self._pool()
        manager = BlacklistManager()
        await manager.load()

        self.assertTrue(
            await manager.add_guild(777, reason="abuse", added_by=42, lockdown=False)
        )
        row = await pool.fetchrow(
            "SELECT reason, added_by, status, appeal_id FROM blacklist_guilds WHERE id = $1",
            777,
        )
        self.assertEqual(row["reason"], "abuse")
        self.assertEqual(row["added_by"], 42)
        self.assertEqual(row["status"], "active")
        self.assertIsNone(row["appeal_id"])

        self.assertTrue(await manager.update_guild_reason(777, "updated"))
        self.assertTrue(await manager.remove_guild(777, restore=False))
        self.assertIsNone(
            await pool.fetchrow("SELECT id FROM blacklist_guilds WHERE id = $1", 777)
        )


APPEAL_SCHEMA = (
    """
    CREATE TABLE blacklist_appeals (
        appeal_id            TEXT PRIMARY KEY,
        user_id              INTEGER NOT NULL,
        guild_id             INTEGER,
        username             TEXT,
        appeal_text          TEXT NOT NULL,
        blacklist_reason     TEXT,
        blacklist_timestamp  REAL,
        blacklist_added_by   INTEGER,
        blacklist_expires_at REAL,
        status               TEXT NOT NULL DEFAULT 'pending',
        created_at           REAL NOT NULL,
        reviewed_by          INTEGER,
        reviewed_at          REAL,
        staff_note           TEXT
    )
    """,
)


class AppealRouteTests(unittest.TestCase):
    """One appeal per blacklist, through the public and staff routes."""

    ENTRY = {
        "id": 42,
        "reason": "spam",
        "timestamp": 1.0,
        "added_by": None,
        "expires_at": None,
        "appealable": True,
        "status": "active",
    }

    def setUp(self):
        self.app = app
        self.loop = asyncio.new_event_loop()
        self.addCleanup(self.loop.close)
        self.connection = self.loop.run_until_complete(aiosqlite.connect(":memory:"))
        self.addCleanup(lambda: self.loop.run_until_complete(self.connection.close()))
        self.pool = SQLitePool(self.connection)
        for statement in SQLITE_SCHEMA + APPEAL_SCHEMA:
            self.loop.run_until_complete(self.pool.execute(statement))
        self.loop.run_until_complete(self.pool.execute(
            "INSERT INTO blacklist_users (id, reason, timestamp, status) "
            "VALUES ($1, $2, $3, 'active')",
            42, "spam", 1.0,
        ))
        self._previous_pool = database._shared_pool
        self._previous_manager = BlacklistManager._instance
        database._shared_pool = self.pool
        BlacklistManager._instance = None
        self.addCleanup(self._restore)

    def _restore(self):
        database._shared_pool = self._previous_pool
        BlacklistManager._instance = self._previous_manager

    def _client(self, user_id="42"):
        client = self.app.test_client()
        with client.session_transaction() as flask_session:
            flask_session["user"] = {"id": str(user_id), "username": "Tester"}
            flask_session["access_token"] = "token"
            flask_session["token_exp"] = time.time() + 3600
            flask_session["csrf_token"] = "csrf"
        return client

    def _patches(self):
        return (
            mock.patch.object(appeal_routes, "_discord_bot", SimpleNamespace(cxn=self.pool)),
            mock.patch.object(
                appeal_routes, "run_on_bot_loop",
                side_effect=self.loop.run_until_complete,
            ),
            mock.patch.object(
                appeal_routes, "_current_user_blacklist_entry",
                return_value=dict(self.ENTRY),
            ),
            mock.patch.object(appeal_routes, "_current_staff_role", return_value="owner"),
        )

    def _submit(self, client):
        return client.post(
            "/api/appeals/blacklist",
            json={"appeal": "I have changed"},
            headers={"X-CSRF-Token": "csrf"},
        )

    def test_a_member_can_submit_one_appeal_and_a_second_is_blocked(self):
        client = self._client()
        with self._patches()[0], self._patches()[1], self._patches()[2]:
            first = self._submit(client)
            second = self._submit(client)

        self.assertEqual(first.status_code, 201)
        appeal_id = first.get_json()["appeal_id"]
        self.assertEqual(second.status_code, 409)
        row = self.loop.run_until_complete(
            self.pool.fetchrow(
                "SELECT user_id, status, appeal_text, blacklist_reason FROM blacklist_appeals "
                "WHERE appeal_id = $1",
                appeal_id,
            )
        )
        self.assertEqual(row["user_id"], 42)
        self.assertEqual(row["status"], "pending")
        self.assertEqual(row["appeal_text"], "I have changed")
        self.assertEqual(row["blacklist_reason"], "spam")

    def test_an_approval_marks_the_blacklist_appealed_and_the_appeal_approved(self):
        member = self._client()
        staff = self._client("99")
        with self._patches()[0], self._patches()[1], self._patches()[2], self._patches()[3]:
            appeal_id = self._submit(member).get_json()["appeal_id"]
            response = staff.post(
                f"/api/staff/blacklist-appeals/{appeal_id}/review",
                json={"status": "approved", "note": "welcome back"},
                headers={"X-CSRF-Token": "csrf"},
            )

        self.assertEqual(response.status_code, 200)
        appeal = self.loop.run_until_complete(
            self.pool.fetchrow(
                "SELECT status, reviewed_by, staff_note FROM blacklist_appeals "
                "WHERE appeal_id = $1",
                appeal_id,
            )
        )
        self.assertEqual(appeal["status"], "approved")
        self.assertEqual(appeal["reviewed_by"], 99)
        self.assertEqual(appeal["staff_note"], "welcome back")

    def test_a_second_review_of_the_same_appeal_is_refused(self):
        member = self._client()
        staff = self._client("99")
        with self._patches()[0], self._patches()[1], self._patches()[2], self._patches()[3]:
            appeal_id = self._submit(member).get_json()["appeal_id"]
            payload = {"status": "denied", "note": ""}
            headers = {"X-CSRF-Token": "csrf"}
            first = staff.post(
                f"/api/staff/blacklist-appeals/{appeal_id}/review", json=payload, headers=headers
            )
            second = staff.post(
                f"/api/staff/blacklist-appeals/{appeal_id}/review", json=payload, headers=headers
            )

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 409)
