"""The staff broadcast store on the document API.

One document per broadcast, keyed by ``broadcast_id``. Delivery counters are
written after every copy, and reserving a draft zeroes them for the run.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import aiosqlite

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from database import SQLitePool  # noqa: E402
from database.documents import MongoDocuments  # noqa: E402
from mongo_fake import Collection  # noqa: E402
import utils.broadcast as broadcast  # noqa: E402

SQLITE_SCHEMA = """
CREATE TABLE staff_broadcasts (
    broadcast_id     TEXT PRIMARY KEY,
    title            TEXT NOT NULL DEFAULT '',
    body             TEXT NOT NULL DEFAULT '',
    accent           TEXT NOT NULL DEFAULT 'C8A882',
    footer           TEXT NOT NULL DEFAULT 'Official Niko staff announcement',
    status           TEXT NOT NULL DEFAULT 'draft',
    created_by       INTEGER NOT NULL,
    created_at       REAL NOT NULL,
    updated_at       REAL NOT NULL,
    target_count     INTEGER NOT NULL DEFAULT 0,
    sent_count       INTEGER NOT NULL DEFAULT 0,
    failed_count     INTEGER NOT NULL DEFAULT 0,
    skipped_count    INTEGER NOT NULL DEFAULT 0,
    edited_count     INTEGER NOT NULL DEFAULT 0,
    last_error       TEXT,
    spoiler          INTEGER NOT NULL DEFAULT 0,
    allowed_mentions TEXT NOT NULL DEFAULT 'everyone,roles,users'
)
"""


class FakePool:
    db_type = "mongodb"

    def __init__(self):
        self.collection = Collection()

    def documents(self, name):
        assert name == "staff_broadcasts"
        return MongoDocuments(name, self.collection)

    async def execute(self, query, *args):
        # Only staff_broadcast_targets statements reach the pool now.
        assert "staff_broadcast_targets" in query, query

    async def fetchval(self, query, *args):
        assert "staff_broadcast_targets" in query, query
        return 0


def _draft(pool, broadcast_id="bc1", **overrides):
    document = {
        "broadcast_id": broadcast_id,
        "title": "Title",
        "body": "Body",
        "accent": "C8A882",
        "footer": "Official Niko staff announcement",
        "status": "draft",
        "created_by": 7,
        "created_at": 1.0,
        "updated_at": 1.0,
        "spoiler": 0,
        "allowed_mentions": "everyone,roles,users",
        **overrides,
    }
    asyncio.run(pool.documents("staff_broadcasts").write(document))
    return document


class _Bot:
    def __init__(self, cxn):
        self.cxn = cxn

    def is_ready(self):
        return True

    def get_guild(self, guild_id):
        return None

    def get_channel(self, channel_id):
        return None


def test_a_stored_broadcast_reads_back_whole():
    pool = FakePool()
    _draft(pool)

    document = asyncio.run(
        pool.documents("staff_broadcasts").read_one({"broadcast_id": "bc1"})
    )

    assert document["title"] == "Title"
    assert document["status"] == "draft"
    assert document["created_by"] == 7
    assert len(pool.collection.documents) == 1


def test_progress_adds_up_on_the_document():
    pool = FakePool()
    _draft(pool)

    asyncio.run(broadcast._write_progress(pool, "bc1", 3, 1, 2))

    document = pool.collection.documents["bc1"]
    assert (document["sent_count"], document["failed_count"], document["skipped_count"]) == (3, 1, 2)
    assert document["updated_at"] > 1.0


def test_begin_delivery_resets_a_draft_for_the_run():
    pool = FakePool()
    # A draft's counters can only be left over from an abandoned run.
    _draft(
        pool,
        failed_count=2, skipped_count=1, edited_count=3,
        target_count=9, last_error="old",
    )

    error = asyncio.run(broadcast.begin_delivery(_Bot(pool), "bc1"))

    assert error is None
    document = pool.collection.documents["bc1"]
    assert document["status"] == "sending"
    assert (
        document["target_count"], document["sent_count"], document["failed_count"],
        document["skipped_count"], document["edited_count"],
    ) == (0, 0, 0, 0, 0)
    assert document["last_error"] is None


def test_begin_delivery_refuses_an_active_or_sent_broadcast():
    pool = FakePool()
    _draft(pool, broadcast_id="active", status="sending")
    _draft(pool, broadcast_id="sent", status="sent")

    active = asyncio.run(broadcast.begin_delivery(_Bot(pool), "active"))
    sent = asyncio.run(broadcast.begin_delivery(_Bot(pool), "sent"))
    missing = asyncio.run(broadcast.begin_delivery(_Bot(pool), "gone"))

    assert "already being delivered" in active
    assert "already sent" in sent
    assert "no longer exists" in missing
    assert pool.collection.documents["active"]["status"] == "sending"


def test_a_failed_run_keeps_the_counters_and_the_error():
    pool = FakePool()
    _draft(pool, status="sending")

    asyncio.run(broadcast._finish_failed(pool, "bc1", 2, 1, 0, "Discord said no"))

    document = pool.collection.documents["bc1"]
    assert document["status"] == "failed"
    assert document["last_error"] == "Discord said no"
    assert (document["sent_count"], document["failed_count"]) == (2, 1)


def test_deleting_removes_only_that_broadcast():
    pool = FakePool()
    _draft(pool, broadcast_id="bc1")
    _draft(pool, broadcast_id="bc2")

    asyncio.run(pool.documents("staff_broadcasts").delete({"broadcast_id": "bc1"}))

    assert list(pool.collection.documents) == ["bc2"]


def test_the_broadcast_round_trips_on_sqlite():
    async def scenario():
        connection = await aiosqlite.connect(":memory:")
        try:
            pool = SQLitePool(connection)
            await pool.execute(SQLITE_SCHEMA)
            await pool.documents("staff_broadcasts").write({
                "broadcast_id": "bc1",
                "title": "Maintenance",
                "body": "Back at 20:00",
                "accent": "C8A882",
                "footer": "Official Niko staff announcement",
                "spoiler": 0,
                "allowed_mentions": "everyone,roles,users",
                "status": "draft",
                "created_by": 7,
                "created_at": 1.0,
                "updated_at": 1.0,
            })
            await broadcast._write_progress(pool, "bc1", 5, 0, 1)
            await pool.documents("staff_broadcasts").update(
                {"broadcast_id": "bc1"},
                {"$set": {"status": "sent", "edited_count": 2}},
            )
            return await pool.fetchrow(
                "SELECT title, status, sent_count, skipped_count, edited_count "
                "FROM staff_broadcasts WHERE broadcast_id = $1",
                "bc1",
            )
        finally:
            await connection.close()

    row = asyncio.run(scenario())
    assert dict(row) == {
        "title": "Maintenance",
        "status": "sent",
        "sent_count": 5,
        "skipped_count": 1,
        "edited_count": 2,
    }
