"""The Last.fm account links on the document API.

One document per member holding the handle they linked, the first link time,
when it was last seen, and — only for a link made through Last.fm's web auth —
the session key that proves ownership. Relinking must never lose that proof by
accident, and typing a different handle is the one case that clears it.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import aiosqlite

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from cogs.lastfm import _store  # noqa: E402
from database import SQLitePool  # noqa: E402
from database.documents import MongoDocuments  # noqa: E402
from mongo_fake import Collection  # noqa: E402

SQLITE_SCHEMA = """
CREATE TABLE lastfm_users (
    user_id     INTEGER PRIMARY KEY,
    username    TEXT NOT NULL,
    session_key TEXT,
    linked_at   REAL,
    checked_at  REAL
)
"""


class FakePool:
    db_type = "mongodb"

    def __init__(self):
        self.collections = {}

    def documents(self, name):
        return MongoDocuments(name, self.collections.setdefault(name, Collection()))


def test_a_typed_link_is_stored_without_a_session_key():
    pool = FakePool()

    asyncio.run(_store.set_account(pool, 7, "Soren"))
    document = asyncio.run(_store.get_account_row(pool, 7))

    assert asyncio.run(_store.get_account(pool, 7)) == "Soren"
    assert document["username"] == "Soren"
    assert "session_key" not in document
    assert document["linked_at"] == document["checked_at"] > 0
    assert asyncio.run(_store.get_account(pool, 8)) is None


def test_an_approval_stores_the_key_and_a_typed_relink_keeps_it():
    pool = FakePool()

    asyncio.run(_store.set_account(pool, 7, "Soren", session_key="abc123"))
    assert asyncio.run(_store.get_account_row(pool, 7))["session_key"] == "abc123"

    # Typing the same handle again proves nothing new, so the proof stays and
    # the original link time is not rewritten.
    first = asyncio.run(_store.get_account_row(pool, 7))
    asyncio.run(_store.set_account(pool, 7, "soren"))
    second = asyncio.run(_store.get_account_row(pool, 7))

    assert second["session_key"] == "abc123"
    assert second["username"] == "soren"
    assert second["linked_at"] == first["linked_at"]
    assert second["checked_at"] >= first["checked_at"]


def test_typing_a_different_handle_drops_the_old_approval():
    pool = FakePool()

    asyncio.run(_store.set_account(pool, 7, "Old", session_key="abc123"))
    asyncio.run(_store.set_account(pool, 7, "New"))
    document = asyncio.run(_store.get_account_row(pool, 7))

    assert document["username"] == "New"
    assert document["session_key"] is None

    # A fresh approval puts the proof back for the new handle.
    asyncio.run(_store.set_account(pool, 7, "New", session_key="def456"))
    assert asyncio.run(_store.get_account_row(pool, 7))["session_key"] == "def456"


def test_links_are_read_in_bulk_and_removed_one_member_at_a_time():
    pool = FakePool()
    asyncio.run(_store.set_account(pool, 1, "one"))
    asyncio.run(_store.set_account(pool, 2, "two"))

    accounts = asyncio.run(_store.get_accounts(pool, [1, 2, 3]))

    assert accounts == {1: "one", 2: "two"}
    assert asyncio.run(_store.get_accounts(pool, [])) == {}

    asyncio.run(_store.remove_account(pool, 1))
    assert asyncio.run(_store.get_account(pool, 1)) is None
    assert asyncio.run(_store.get_account(pool, 2)) == "two"


def test_touching_an_account_records_when_it_was_seen():
    pool = FakePool()
    asyncio.run(_store.set_account(pool, 7, "Soren"))

    asyncio.run(_store.touch_account(pool, 7, checked_at=1234.5))

    document = asyncio.run(_store.get_account_row(pool, 7))
    assert document["checked_at"] == 1234.5
    assert document["username"] == "Soren"


def test_the_sqlite_table_serves_the_same_links():
    async def scenario():
        connection = await aiosqlite.connect(":memory:")
        try:
            pool = SQLitePool(connection)
            await pool.execute(SQLITE_SCHEMA)
            await _store.set_account(pool, 7, "Soren", session_key="abc123")
            await _store.set_account(pool, 7, "Other")
            await _store.set_account(pool, 9, "Nine")
            row = await pool.fetchrow(
                "SELECT username, session_key, linked_at FROM lastfm_users WHERE user_id = $1", 7,
            )
            accounts = await _store.get_accounts(pool, [7, 9])
            await _store.remove_account(pool, 7)
            return row, accounts, await _store.get_account(pool, 7)
        finally:
            await connection.close()

    row, accounts, removed = asyncio.run(scenario())
    assert row["username"] == "Other"
    assert row["session_key"] is None
    assert row["linked_at"]
    assert accounts == {7: "Other", 9: "Nine"}
    assert removed is None
