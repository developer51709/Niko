"""The donor store on the document API.

One document per donor, with ``total_donated`` credited by an increment so two
payments add up instead of overwriting each other. The first credit creates the
document with the amount already in it, on both backends.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import aiosqlite

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import utils.donations as donations  # noqa: E402
from database import SQLitePool  # noqa: E402
from database.documents import MongoDocuments  # noqa: E402
from mongo_fake import Collection  # noqa: E402

USER = 7

SQLITE_SCHEMA = (
    """
    CREATE TABLE donors (
        user_id        INTEGER PRIMARY KEY,
        total_donated  REAL    DEFAULT 0,
        last_donation  TEXT,
        last_track_id  TEXT
    )
    """,
    """
    CREATE TABLE donation_invoices (
        order_id       TEXT PRIMARY KEY,
        amount         REAL NOT NULL,
        status         TEXT NOT NULL DEFAULT 'Waiting'
    )
    """,
)


class FakePool:
    db_type = "mongodb"

    def __init__(self, documents=None):
        self.collection = Collection(documents)

    def documents(self, name):
        assert name == "donors"
        return MongoDocuments(name, self.collection)


def _bot(pool):
    return SimpleNamespace(cxn=pool)


def test_a_first_donation_creates_the_donor_document():
    pool = FakePool()

    asyncio.run(donations.add_donor(_bot(pool), USER, 5.0, "USDT", "track-1"))

    stored = pool.collection.documents[USER]
    assert stored["user_id"] == USER
    assert stored["total_donated"] == 5.0
    assert stored["last_track_id"] == "track-1"
    assert stored["last_donation"]


def test_a_second_donation_adds_to_the_total():
    pool = FakePool()
    bot = _bot(pool)

    asyncio.run(donations.add_donor(bot, USER, 5.0, "USDT", "track-1"))
    asyncio.run(donations.add_donor(bot, USER, 2.5, "USDT", "track-2"))

    assert list(pool.collection.documents) == [USER]
    stored = pool.collection.documents[USER]
    assert stored["total_donated"] == 7.5
    assert stored["last_track_id"] == "track-2"
    assert asyncio.run(donations.get_total_donated(bot, USER)) == 7.5


def test_a_known_donor_is_a_supporter():
    pool = FakePool()
    bot = _bot(pool)

    assert asyncio.run(donations.is_supporter(bot, USER)) is False
    asyncio.run(donations.add_donor(bot, USER, 5.0, "USDT", "track-1"))

    assert asyncio.run(donations.is_supporter(bot, USER)) is True
    assert asyncio.run(donations.get_total_donated(bot, USER)) == 5.0


def test_the_donor_store_round_trips_on_sqlite():
    async def scenario():
        connection = await aiosqlite.connect(":memory:")
        try:
            pool = SQLitePool(connection)
            for statement in SQLITE_SCHEMA:
                await pool.execute(statement)
            bot = _bot(pool)

            await donations.add_donor(bot, USER, 5.0, "USDT", "track-1")
            await donations.add_donor(bot, USER, 2.5, "USDT", "track-2")
            raw = await pool.fetchrow(
                "SELECT total_donated, last_donation, last_track_id FROM donors "
                "WHERE user_id = $1",
                USER,
            )
            return (
                await donations.get_total_donated(bot, USER),
                await donations.is_supporter(bot, USER),
                await donations.get_donation_totals(bot),
                raw,
            )
        finally:
            await connection.close()

    total, supporter, totals, raw = asyncio.run(scenario())
    assert total == 7.5
    assert supporter is True
    assert totals["donor_count"] == 1
    # The table keeps its single row per donor, with the summed total.
    assert raw["total_donated"] == 7.5
    assert raw["last_track_id"] == "track-2"
    assert raw["last_donation"]
