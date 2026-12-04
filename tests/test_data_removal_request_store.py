"""The data-removal request queue on the document API.

Requests are keyed by a generated ``request_id``: the overview and owner queue
read them newest first, a request can only leave ``pending`` once, and the
24-hour rate check filters by ``created_at``.
"""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

import aiosqlite

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from database import SQLitePool  # noqa: E402
from database.documents import MongoDocuments  # noqa: E402
from mongo_fake import Collection  # noqa: E402

SQLITE_SCHEMA = """
CREATE TABLE data_removal_requests (
    request_id       TEXT PRIMARY KEY,
    user_id          INTEGER NOT NULL,
    scope            TEXT NOT NULL,
    guild_id         INTEGER,
    guild_name       TEXT,
    reason           TEXT NOT NULL DEFAULT '',
    status           TEXT NOT NULL DEFAULT 'pending',
    ownership_note   TEXT,
    created_at       REAL NOT NULL,
    updated_at       REAL NOT NULL,
    reviewed_by      INTEGER,
    reviewed_at      REAL,
    review_note      TEXT,
    completed_at     REAL,
    result           TEXT
)
"""


class FakePool:
    db_type = "mongodb"

    def __init__(self):
        self.collections = {}

    def documents(self, name):
        return MongoDocuments(name, self.collections.setdefault(name, Collection()))


def _request(request_id: str, user_id: int = 42, *, scope="account", guild_id=None, created_at=None):
    now = time.time() if created_at is None else created_at
    return {
        "request_id": request_id,
        "user_id": user_id,
        "scope": scope,
        "guild_id": guild_id,
        "guild_name": "Test Server" if guild_id is not None else None,
        "reason": "delete my data please",
        "status": "pending",
        "created_at": now,
        "updated_at": now,
    }


def test_a_request_round_trips_by_its_id():
    pool = FakePool()
    store = pool.documents("data_removal_requests")
    asyncio.run(store.write(_request("r1")))

    stored = asyncio.run(store.read_one({"request_id": "r1"}))

    assert stored["user_id"] == 42
    assert stored["scope"] == "account"
    assert stored["status"] == "pending"
    assert isinstance(stored["created_at"], float)
    assert asyncio.run(store.read_one({"request_id": "nope"})) is None


def test_a_pending_request_leaves_pending_exactly_once():
    pool = FakePool()
    store = pool.documents("data_removal_requests")
    asyncio.run(store.write(_request("r1")))

    asyncio.run(
        store.update(
            {"request_id": "r1", "status": "pending"},
            {"$set": {"status": "completed", "completed_at": 100.0, "reviewed_by": 7}},
        )
    )
    # The second decision still filters on status = pending, so it is a no-op.
    asyncio.run(
        store.update(
            {"request_id": "r1", "status": "pending"},
            {"$set": {"status": "denied", "reviewed_by": 9}},
        )
    )
    stored = asyncio.run(store.read_one({"request_id": "r1"}))

    assert stored["status"] == "completed"
    assert stored["completed_at"] == 100.0
    assert stored["reviewed_by"] == 7


def test_the_overview_and_the_daily_check_see_the_right_requests():
    pool = FakePool()
    store = pool.documents("data_removal_requests")
    now = time.time()
    asyncio.run(store.write(_request("old", created_at=now - 200_000)))
    asyncio.run(store.write(_request("new", created_at=now - 60)))
    asyncio.run(store.write(_request("other", user_id=99, created_at=now - 30)))

    mine = asyncio.run(store.read({"user_id": 42}, sort=[("created_at", -1)]))
    recent = asyncio.run(
        store.read(
            {"user_id": 42, "created_at": {"$gt": now - 86400}},
            projection={"request_id": True, "scope": True, "guild_id": True, "status": True},
        )
    )

    assert [row["request_id"] for row in mine] == ["new", "old"]
    assert [row["request_id"] for row in recent] == ["new"]


def test_the_owner_queue_is_newest_first_across_members():
    pool = FakePool()
    store = pool.documents("data_removal_requests")
    now = time.time()
    asyncio.run(store.write(_request("a", user_id=1, created_at=now - 10)))
    asyncio.run(store.write(_request("b", user_id=2, created_at=now - 5)))

    queue = asyncio.run(store.read(sort=[("created_at", -1)]))

    assert [row["request_id"] for row in queue] == ["b", "a"]
    assert queue[0]["user_id"] == 2


def test_the_sqlite_table_serves_the_same_operations():
    async def scenario():
        connection = await aiosqlite.connect(":memory:")
        try:
            pool = SQLitePool(connection)
            await pool.execute(SQLITE_SCHEMA)
            store = pool.documents("data_removal_requests")
            await store.write(_request("r1", created_at=100.0))
            await store.update(
                {"request_id": "r1", "status": "pending"},
                {"$set": {"status": "withdrawn", "updated_at": 200.0}},
            )
            stored = await store.read_one({"request_id": "r1"})
            listed = await store.read({"user_id": 42}, sort=[("created_at", -1)])
            return stored, listed
        finally:
            await connection.close()

    stored, listed = asyncio.run(scenario())
    assert stored["status"] == "withdrawn"
    assert stored["updated_at"] == 200.0
    assert [row["request_id"] for row in listed] == ["r1"]
