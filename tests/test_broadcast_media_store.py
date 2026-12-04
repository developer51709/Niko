"""Broadcast images and per-guild delivery rows on the document API.

Media is one document per image, ordered by ``position``; delivery rows are
keyed by ``(broadcast_id, guild_id)`` so two broadcasts that both go to the same
guild keep separate histories. Reserving a draft clears the rows of that
broadcast only.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import aiosqlite

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

import utils.broadcast as broadcast  # noqa: E402
from database import SQLitePool  # noqa: E402
from database.documents import MongoDocuments  # noqa: E402
from mongo_fake import Collection  # noqa: E402

SQLITE_SCHEMA = (
    """
    CREATE TABLE staff_broadcasts (
        broadcast_id TEXT PRIMARY KEY,
        title        TEXT NOT NULL DEFAULT '',
        body         TEXT NOT NULL DEFAULT '',
        status       TEXT NOT NULL DEFAULT 'draft',
        created_by   INTEGER NOT NULL,
        created_at   REAL NOT NULL,
        updated_at   REAL NOT NULL,
        target_count INTEGER NOT NULL DEFAULT 0,
        sent_count   INTEGER NOT NULL DEFAULT 0,
        failed_count INTEGER NOT NULL DEFAULT 0,
        skipped_count INTEGER NOT NULL DEFAULT 0,
        edited_count INTEGER NOT NULL DEFAULT 0,
        last_error   TEXT
    )
    """,
    """
    CREATE TABLE staff_broadcast_media (
        media_id     TEXT PRIMARY KEY,
        broadcast_id TEXT NOT NULL,
        filename     TEXT NOT NULL,
        content_type TEXT NOT NULL,
        size         INTEGER NOT NULL,
        position     INTEGER NOT NULL,
        data         TEXT NOT NULL,
        created_at   REAL NOT NULL,
        spoiler      INTEGER NOT NULL DEFAULT 0
    )
    """,
    """
    CREATE TABLE staff_broadcast_targets (
        broadcast_id TEXT NOT NULL,
        guild_id     INTEGER NOT NULL,
        channel_id   INTEGER,
        message_id   INTEGER,
        status       TEXT NOT NULL DEFAULT 'pending',
        error        TEXT,
        updated_at   REAL,
        PRIMARY KEY (broadcast_id, guild_id)
    )
    """,
)


class FakePool:
    db_type = "mongodb"

    def __init__(self):
        self.collections = {}

    def documents(self, name):
        return MongoDocuments(name, self.collections.setdefault(name, Collection()))


def _media(pool, media_id, position, broadcast_id="bc1", **overrides):
    document = {
        "media_id": media_id,
        "broadcast_id": broadcast_id,
        "filename": f"{media_id}.png",
        "content_type": "image/png",
        "size": 3,
        "position": position,
        "data": "YWJj",
        "created_at": 1.0,
        "spoiler": 0,
        **overrides,
    }
    asyncio.run(pool.documents("staff_broadcast_media").write(document))
    return document


def _target(pool, broadcast_id, guild_id, **overrides):
    document = {
        "broadcast_id": broadcast_id,
        "guild_id": guild_id,
        "channel_id": 900 + guild_id,
        "status": "pending",
        **overrides,
    }
    asyncio.run(pool.documents("staff_broadcast_targets").write(document))
    return document


class _Bot:
    def __init__(self, cxn):
        self.cxn = cxn

    def is_ready(self):
        return True

    def get_guild(self, guild_id):
        return None


def test_media_reads_back_in_position_order_without_the_payload():
    pool = FakePool()
    _media(pool, "third", 2)
    _media(pool, "first", 0)
    _media(pool, "second", 1)
    _media(pool, "other", 0, broadcast_id="bc2")

    ordered = asyncio.run(broadcast._load_media(pool, "bc1"))
    listing = asyncio.run(
        pool.documents("staff_broadcast_media").read(
            {"broadcast_id": "bc1"},
            projection={"media_id": 1, "filename": 1, "position": 1},
            sort=[("position", 1)],
        )
    )

    assert [item["media_id"] for item in ordered] == ["first", "second", "third"]
    # The delivery job decodes the bytes once per run; the listing stays light.
    assert [item["payload"] for item in ordered] == [b"abc", b"abc", b"abc"]
    assert [item["media_id"] for item in listing] == ["first", "second", "third"]
    assert all("data" not in item for item in listing)


def test_targets_are_keyed_by_broadcast_and_guild():
    pool = FakePool()
    _target(pool, "bc1", 10)
    _target(pool, "bc1", 20)
    _target(pool, "bc2", 10)

    bc1 = asyncio.run(
        pool.documents("staff_broadcast_targets").read({"broadcast_id": "bc1"})
    )
    bc2 = asyncio.run(
        pool.documents("staff_broadcast_targets").read({"broadcast_id": "bc2"})
    )
    shared = asyncio.run(
        pool.documents("staff_broadcast_targets").read_one(
            {"broadcast_id": "bc2", "guild_id": 10}
        )
    )

    assert sorted(row["guild_id"] for row in bc1) == [10, 20]
    assert [row["guild_id"] for row in bc2] == [10]
    assert shared["channel_id"] == 910
    # Re-snapshotting one broadcast replaces its own rows only.
    _target(pool, "bc1", 10, channel_id=111, status="sent")
    assert asyncio.run(
        pool.documents("staff_broadcast_targets").count({"broadcast_id": "bc1"})
    ) == 2


def test_a_delivery_result_updates_only_that_guild():
    pool = FakePool()
    _target(pool, "bc1", 10)
    _target(pool, "bc1", 20)

    asyncio.run(
        pool.documents("staff_broadcast_targets").update(
            {"broadcast_id": "bc1", "guild_id": 10},
            {"$set": {"status": "sent", "message_id": 555, "error": None}},
        )
    )

    sent = asyncio.run(
        pool.documents("staff_broadcast_targets").read(
            {"broadcast_id": "bc1", "status": "pending"}
        )
    )
    assert [row["guild_id"] for row in sent] == [20]
    assert asyncio.run(
        pool.documents("staff_broadcast_targets").read_one(
            {"broadcast_id": "bc1", "guild_id": 10}
        )
    )["message_id"] == 555


def test_reserving_a_draft_clears_only_its_own_delivery_rows():
    pool = FakePool()
    asyncio.run(pool.documents("staff_broadcasts").write({
        "broadcast_id": "bc1", "title": "T", "body": "B", "status": "draft",
        "created_by": 1, "created_at": 1.0, "updated_at": 1.0,
    }))
    _target(pool, "bc1", 10)
    _target(pool, "bc2", 10)

    error = asyncio.run(broadcast.begin_delivery(_Bot(pool), "bc1"))

    assert error is None
    assert asyncio.run(
        pool.documents("staff_broadcast_targets").count({"broadcast_id": "bc1"})
    ) == 0
    assert asyncio.run(
        pool.documents("staff_broadcast_targets").count({"broadcast_id": "bc2"})
    ) == 1


def test_media_and_targets_round_trip_on_sqlite():
    async def scenario():
        connection = await aiosqlite.connect(":memory:")
        try:
            pool = SQLitePool(connection)
            for statement in SQLITE_SCHEMA:
                await pool.execute(statement)
            media = pool.documents("staff_broadcast_media")
            await media.write({
                "media_id": "m1", "broadcast_id": "bc1", "filename": "a.png",
                "content_type": "image/png", "size": 3, "position": 0,
                "data": "YWJj", "created_at": 1.0, "spoiler": 1,
            })
            targets = pool.documents("staff_broadcast_targets")
            await targets.write({
                "broadcast_id": "bc1", "guild_id": 10, "channel_id": 910,
                "status": "pending",
            })
            await targets.update(
                {"broadcast_id": "bc1", "guild_id": 10},
                {"$set": {"status": "sent", "message_id": 555}},
            )
            return (
                await media.read({"broadcast_id": "bc1"}, sort=[("position", 1)]),
                await targets.read_one({"broadcast_id": "bc1", "guild_id": 10}),
            )
        finally:
            await connection.close()

    rows, target = asyncio.run(scenario())
    assert [(row["media_id"], row["spoiler"]) for row in rows] == [("m1", 1)]
    assert (target["status"], target["message_id"]) == ("sent", 555)
