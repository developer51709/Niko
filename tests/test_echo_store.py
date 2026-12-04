"""The echo message and report stores against both database backends."""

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
from mongo_fake import Collection, Database  # noqa: E402
from utils import echo_reports  # noqa: E402

SCHEMA = """
CREATE TABLE echo_messages (
    echo_id TEXT PRIMARY KEY, message_id INTEGER NOT NULL UNIQUE,
    guild_id INTEGER NOT NULL, channel_id INTEGER NOT NULL,
    author_id INTEGER NOT NULL, content TEXT NOT NULL,
    truncated INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL,
    removed_at REAL
);
CREATE TABLE echo_reports (
    report_id TEXT PRIMARY KEY, echo_id TEXT NOT NULL,
    reporter_id INTEGER NOT NULL, reason TEXT,
    status TEXT NOT NULL DEFAULT 'pending', created_at REAL NOT NULL,
    reviewed_by INTEGER, reviewed_at REAL
);
"""


async def _sqlite_pool() -> SQLitePool:
    conn = await aiosqlite.connect(":memory:")
    await conn.executescript(SCHEMA)
    await conn.commit()
    return SQLitePool(conn)


def _mongo_pool() -> Database:
    database = Database()
    database.collections["echo_messages"] = Collection()
    database.collections["echo_reports"] = Collection()
    return database


class _DocumentPool:
    """The document API over a MongoDB-shaped fake collection."""

    def __init__(self, database: Database) -> None:
        self._database = database

    def documents(self, name: str) -> MongoDocuments:
        return MongoDocuments(name, self._database[name])


async def _round_trip(pool):
    stored = await echo_reports.record_echo_message(
        pool,
        echo_id="echo-1",
        message_id=900,
        guild_id=10,
        channel_id=11,
        author_id=20,
        content="hello",
        truncated=True,
    )
    assert stored["truncated"] is True
    assert stored["removed_at"] is None

    read = await echo_reports.get_echo_message(pool, "echo-1")
    assert set(read) == set(echo_reports.MESSAGE_FIELDS)
    assert read["message_id"] == 900
    assert read["guild_id"] == 10
    assert read["channel_id"] == 11
    assert read["author_id"] == 20
    assert read["content"] == "hello"
    # The stored flag stays the 0/1 integer the column held, and the
    # timestamp stays a float epoch.
    assert read["truncated"] == 1
    assert isinstance(read["created_at"], float)
    assert await echo_reports.get_echo_message(pool, "echo-missing") is None

    await echo_reports.mark_echo_removed(pool, "echo-1")
    removed = await echo_reports.get_echo_message(pool, "echo-1")
    assert isinstance(removed["removed_at"], float)


def test_a_message_round_trips_with_the_stored_types_on_sqlite():
    async def exercise():
        pool = await _sqlite_pool()
        try:
            await _round_trip(pool)
        finally:
            await pool._db.close()

    asyncio.run(exercise())


def test_a_message_round_trips_with_the_stored_types_on_mongo():
    asyncio.run(_round_trip(_DocumentPool(_mongo_pool())))


def test_reports_are_counted_per_echo():
    async def exercise():
        pool = await _sqlite_pool()
        try:
            for echo_id in ("echo-1", "echo-1", "echo-2"):
                await echo_reports.record_echo_message(
                    pool, echo_id=echo_id, message_id=900, guild_id=10,
                    channel_id=11, author_id=20, content="hello", truncated=False,
                )
            await echo_reports.create_echo_report(
                pool, echo_id="echo-1", reporter_id=21, reason="spam",
            )
            await echo_reports.create_echo_report(
                pool, echo_id="echo-1", reporter_id=22,
            )
            await echo_reports.create_echo_report(
                pool, echo_id="echo-2", reporter_id=21,
            )
            assert await echo_reports.report_count(pool, "echo-1") == 2
            assert await echo_reports.report_count(pool, "echo-2") == 1
            assert await echo_reports.report_count(pool, "echo-3") == 0
        finally:
            await pool._db.close()

    asyncio.run(exercise())


def test_a_reporter_gets_their_own_pending_report_back_once():
    async def exercise():
        pool = await _sqlite_pool()
        try:
            first, created = await echo_reports.create_echo_report(
                pool, echo_id="echo-1", reporter_id=21, reason="first",
            )
            assert created is True
            assert first["status"] == "pending"
            assert first["reviewed_by"] is None
            assert first["reviewed_at"] is None
            assert set(first) == set(echo_reports.REPORT_FIELDS)

            duplicate, created_again = await echo_reports.create_echo_report(
                pool, echo_id="echo-1", reporter_id=21, reason="second",
            )
            assert created_again is False
            assert duplicate == first
            assert await echo_reports.report_count(pool, "echo-1") == 1

            # Another reporter on the same echo is a separate report, and a
            # long reason is still cut to the stored limit.
            other, created_other = await echo_reports.create_echo_report(
                pool, echo_id="echo-1", reporter_id=22, reason="x" * 1200,
            )
            assert created_other is True
            assert len(other["reason"]) == 1000
            assert await echo_reports.report_count(pool, "echo-1") == 2
        finally:
            await pool._db.close()

    asyncio.run(exercise())


def test_resolving_a_report_happens_once():
    async def exercise():
        pool = await _sqlite_pool()
        try:
            report, _ = await echo_reports.create_echo_report(
                pool, echo_id="echo-1", reporter_id=21,
            )
            resolved = await echo_reports.resolve_echo_report(
                pool, report["report_id"], status="valid", reviewer_id=30,
            )
            assert resolved["status"] == "valid"
            assert resolved["reviewed_by"] == 30
            assert isinstance(resolved["reviewed_at"], float)
            stored = await echo_reports.get_echo_report(pool, report["report_id"])
            assert stored["status"] == "valid"

            assert await echo_reports.resolve_echo_report(
                pool, report["report_id"], status="invalid", reviewer_id=31,
            ) is None
            stored = await echo_reports.get_echo_report(pool, report["report_id"])
            assert stored["status"] == "valid"
            assert stored["reviewed_by"] == 30

            assert await echo_reports.resolve_echo_report(
                pool, "missing", status="valid", reviewer_id=30,
            ) is None
        finally:
            await pool._db.close()

    asyncio.run(exercise())


def test_deleting_only_discards_a_still_pending_report():
    async def exercise():
        pool = await _sqlite_pool()
        try:
            pending, _ = await echo_reports.create_echo_report(
                pool, echo_id="echo-1", reporter_id=21,
            )
            resolved, _ = await echo_reports.create_echo_report(
                pool, echo_id="echo-1", reporter_id=22,
            )
            await echo_reports.resolve_echo_report(
                pool, resolved["report_id"], status="valid", reviewer_id=30,
            )

            await echo_reports.delete_echo_report(pool, resolved["report_id"])
            assert await echo_reports.get_echo_report(pool, resolved["report_id"]) is not None

            await echo_reports.delete_echo_report(pool, pending["report_id"])
            assert await echo_reports.get_echo_report(pool, pending["report_id"]) is None
            assert await echo_reports.report_count(pool, "echo-1") == 1
        finally:
            await pool._db.close()

    asyncio.run(exercise())
