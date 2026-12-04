"""The AFK store on the document API.

AFK entries moved from SQL to documents, so these tests pin both directions:
a row data removal still deletes with SQL is readable as a document, and a
document write is visible to the SQL surface (and to the next restart's load).
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import aiosqlite

from cogs.utility import afk
from database import SQLitePool


AFK_DDL = (
    "CREATE TABLE afk_users (user_id INTEGER PRIMARY KEY, reason TEXT, since TEXT)"
)


def _bot(pool) -> SimpleNamespace:
    return SimpleNamespace(cxn=pool)


def test_afk_entries_round_trip_through_documents(tmp_path):
    async def scenario():
        connection = await aiosqlite.connect(tmp_path / "database.db")
        pool = SQLitePool(connection)
        try:
            await pool.execute(AFK_DDL)
            # A row written by the legacy SQL surface (as data removal leaves).
            since = datetime.now(timezone.utc) - timedelta(hours=2)
            await pool.execute(
                "INSERT INTO afk_users (user_id, reason, since) VALUES ($1, $2, $3)",
                42,
                "lunch",
                since.isoformat(),
            )

            cache = await afk._db_load_all_afk(_bot(pool))
            assert cache[42].reason == "lunch"
            assert cache[42].since.tzinfo is not None

            await afk._db_set_afk(_bot(pool), 7, "sleeping", datetime.now(timezone.utc))
            cache = await afk._db_load_all_afk(_bot(pool))
            assert set(cache) == {7, 42}
            assert cache[7].reason == "sleeping"

            # The SQL surface sees the document write.
            row = await pool.fetchrow(
                "SELECT reason FROM afk_users WHERE user_id = $1", 7
            )
            assert row["reason"] == "sleeping"

            await afk._db_remove_afk(_bot(pool), 42)
            cache = await afk._db_load_all_afk(_bot(pool))
            assert set(cache) == {7}
        finally:
            await connection.close()

    asyncio.run(scenario())


def test_a_malformed_row_does_not_drop_the_whole_cache(tmp_path):
    async def scenario():
        connection = await aiosqlite.connect(tmp_path / "database.db")
        pool = SQLitePool(connection)
        try:
            await pool.execute(AFK_DDL)
            await pool.execute(
                "INSERT INTO afk_users (user_id, reason, since) VALUES ($1, $2, $3)",
                1,
                "valid",
                "2026-01-01T00:00:00+00:00",
            )
            # An unparseable timestamp is skipped, not fatal.
            await pool.execute(
                "INSERT INTO afk_users (user_id, reason, since) VALUES ($1, $2, $3)",
                2,
                "broken",
                "not-a-date",
            )

            cache = await afk._db_load_all_afk(_bot(pool))
            assert set(cache) == {1}
        finally:
            await connection.close()

    asyncio.run(scenario())
