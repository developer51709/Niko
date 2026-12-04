"""Daily server activity on the document API.

One document per guild per day, keyed by ``<guild>_<date>``. The flush adds its
buffered counts onto whatever is already stored, so a retried flush and a fresh
flush never overwrite each other.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import aiosqlite

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from cogs.system.server_stats import _persist_activity  # noqa: E402
from database import SQLitePool  # noqa: E402
from database.documents import MongoDocuments  # noqa: E402
from mongo_fake import Collection  # noqa: E402

SQLITE_SCHEMA = """
CREATE TABLE server_activity (
    activity_id   TEXT PRIMARY KEY,
    guild_id      INTEGER NOT NULL,
    activity_date TEXT NOT NULL,
    messages      INTEGER NOT NULL DEFAULT 0,
    joins         INTEGER NOT NULL DEFAULT 0,
    leaves        INTEGER NOT NULL DEFAULT 0,
    UNIQUE (guild_id, activity_date)
)
"""


class FakePool:
    db_type = "mongodb"

    def __init__(self):
        self.collection = Collection()

    def documents(self, name):
        assert name == "server_activity"
        return MongoDocuments(name, self.collection)


def test_a_flush_creates_the_days_document():
    pool = FakePool()

    asyncio.run(
        _persist_activity(pool, 5, "2026-01-02", {"messages": 2, "joins": 0, "leaves": 0})
    )

    document = pool.collection.documents["5_2026-01-02"]
    assert document["activity_id"] == "5_2026-01-02"
    assert document["guild_id"] == 5
    assert document["activity_date"] == "2026-01-02"
    assert document["messages"] == 2
    assert document["joins"] == 0
    assert document["leaves"] == 0


def test_a_later_flush_adds_to_the_stored_totals():
    pool = FakePool()

    asyncio.run(
        _persist_activity(pool, 5, "2026-01-02", {"messages": 2, "joins": 1, "leaves": 0})
    )
    asyncio.run(
        _persist_activity(pool, 5, "2026-01-02", {"messages": 3, "joins": 0, "leaves": 1})
    )

    assert len(pool.collection.documents) == 1
    document = pool.collection.documents["5_2026-01-02"]
    assert document["messages"] == 5
    assert document["joins"] == 1
    assert document["leaves"] == 1


def test_each_guild_and_day_is_its_own_document():
    pool = FakePool()

    asyncio.run(_persist_activity(pool, 5, "2026-01-02", {"messages": 2, "joins": 0, "leaves": 0}))
    asyncio.run(_persist_activity(pool, 5, "2026-01-03", {"messages": 1, "joins": 0, "leaves": 0}))
    asyncio.run(_persist_activity(pool, 6, "2026-01-02", {"messages": 4, "joins": 0, "leaves": 0}))

    assert sorted(pool.collection.documents) == ["5_2026-01-02", "5_2026-01-03", "6_2026-01-02"]


def test_the_days_totals_round_trip_on_sqlite():
    async def scenario():
        connection = await aiosqlite.connect(":memory:")
        try:
            pool = SQLitePool(connection)
            await pool.execute(SQLITE_SCHEMA)
            await _persist_activity(pool, 5, "2026-01-02", {"messages": 2, "joins": 1, "leaves": 0})
            await _persist_activity(pool, 5, "2026-01-02", {"messages": 3, "joins": 0, "leaves": 1})
            return await pool.fetch(
                "SELECT activity_date, messages, joins, leaves FROM server_activity "
                "WHERE guild_id = $1 ORDER BY activity_date",
                5,
            )
        finally:
            await connection.close()

    rows = asyncio.run(scenario())
    assert [dict(row) for row in rows] == [
        {"activity_date": "2026-01-02", "messages": 5, "joins": 1, "leaves": 1}
    ]
