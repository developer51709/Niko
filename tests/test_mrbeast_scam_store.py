"""The scam-image filter store on the document API.

Two tables: confirmed perceptual hashes, and the reports staff review before a
hash joins the filter. The behaviours pinned here are the ones the filter
depends on — a hash added twice keeps its counters, a report is found by the
review message it was posted with, and a decision stamps the report without
touching the hashes it added.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import aiosqlite

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from cogs.automod import mrbeast_scam  # noqa: E402
from database import SQLitePool  # noqa: E402
from database.documents import MongoDocuments  # noqa: E402
from mongo_fake import Collection  # noqa: E402

BITS = [0, 1] * 32
BITS_SECOND = [1, 1] * 32
HEX = mrbeast_scam._hash_hex(BITS)

SQLITE_SCHEMA = (
    """
    CREATE TABLE mrbeast_scams (
        image_hash      TEXT PRIMARY KEY,
        hash_bits       TEXT NOT NULL,
        preview_url     TEXT,
        source_url      TEXT,
        confirmed_by    TEXT NOT NULL,
        confirmed_at    TEXT NOT NULL DEFAULT (datetime('now')),
        times_deleted   INTEGER NOT NULL DEFAULT 0,
        false_positives INTEGER NOT NULL DEFAULT 0
    )
    """,
    """
    CREATE TABLE mrbeast_scam_reports (
        report_id    TEXT PRIMARY KEY,
        message_id   INTEGER NOT NULL,
        guild_id     INTEGER NOT NULL,
        channel_id   INTEGER NOT NULL,
        reporter_id  INTEGER NOT NULL,
        author_id    INTEGER NOT NULL,
        content      TEXT NOT NULL DEFAULT '',
        attachments  TEXT NOT NULL DEFAULT '[]',
        image_hash   TEXT,
        status       TEXT NOT NULL DEFAULT 'pending',
        review_message_id INTEGER,
        created_at   TEXT NOT NULL DEFAULT (datetime('now')),
        resolved_by  TEXT,
        resolved_at  TEXT
    )
    """,
)


class FakePool:
    db_type = "mongodb"

    def __init__(self):
        self.collections = {}

    def documents(self, name):
        return MongoDocuments(name, self.collections.setdefault(name, Collection()))


def _cog(pool):
    cog = mrbeast_scam.MrBeastScam.__new__(mrbeast_scam.MrBeastScam)
    cog.bot = SimpleNamespace(cxn=pool)
    return cog


def _report(pool, *, report_id="900-7", review_message_id=55, **overrides):
    document = mrbeast_scam._report_document(
        report_id=report_id,
        message_id=900,
        guild_id=11,
        channel_id=22,
        reporter_id=7,
        author_id=8,
        content="free nitro",
        attachments=["https://cdn.example/a.png"],
        image_hashes=[HEX],
        review_message_id=review_message_id,
    )
    document.update(overrides)
    return document


def test_a_confirmed_hash_is_stored_once_with_its_bits():
    pool = FakePool()
    cog = _cog(pool)

    stored = asyncio.run(cog._store_bits(
        BITS, preview_url=None, confirmed_by=7,
        fallback_preview_url="https://cdn.example/reporter.png",
    ))

    assert stored == HEX
    document = asyncio.run(pool.documents("mrbeast_scams").read_one({"image_hash": HEX}))
    assert document["hash_bits"] == "".join(map(str, BITS))
    assert document["preview_url"] == "https://cdn.example/reporter.png"
    assert document["confirmed_by"] == "7"
    assert document["times_deleted"] == 0
    assert document["false_positives"] == 0
    assert document["confirmed_at"]


def test_confirming_the_same_hash_again_keeps_its_counters():
    pool = FakePool()
    cog = _cog(pool)
    asyncio.run(cog._store_bits(BITS, preview_url=None, confirmed_by=7))
    store = pool.documents("mrbeast_scams")
    asyncio.run(store.update({"image_hash": HEX}, {"$inc": {"times_deleted": 2}}))
    asyncio.run(store.update({"image_hash": HEX}, {"$inc": {"false_positives": 1}}))

    asyncio.run(cog._store_bits(
        BITS, preview_url="https://cdn.example/durable.png", confirmed_by=9
    ))

    document = asyncio.run(store.read_one({"image_hash": HEX}))
    assert document["times_deleted"] == 2
    assert document["false_positives"] == 1
    assert document["preview_url"] == "https://cdn.example/durable.png"
    assert document["confirmed_by"] == "9"


def test_the_filter_lists_every_confirmed_hash():
    pool = FakePool()
    cog = _cog(pool)
    asyncio.run(cog._store_bits(BITS, preview_url=None, confirmed_by=7))
    asyncio.run(cog._store_bits(BITS_SECOND, preview_url=None, confirmed_by=7))

    rows = asyncio.run(cog._known_hashes())

    assert {row["image_hash"] for row in rows} == {
        HEX, mrbeast_scam._hash_hex(BITS_SECOND),
    }
    assert all(row["hash_bits"] for row in rows)


def test_a_report_is_found_by_its_review_message_while_pending():
    pool = FakePool()
    store = pool.documents("mrbeast_scam_reports")
    asyncio.run(store.write(_report(pool)))

    pending = asyncio.run(store.read_one(
        {"review_message_id": 55, "status": mrbeast_scam.STATE_PENDING}
    ))

    assert pending["report_id"] == "900-7"
    assert pending["attachments"] == ["https://cdn.example/a.png"]
    assert json.loads(pending["image_hash"]) == [HEX]
    assert pending["created_at"]
    assert asyncio.run(store.read_one(
        {"review_message_id": 56, "status": mrbeast_scam.STATE_PENDING}
    )) is None


def test_a_decision_marks_the_report_and_leaves_other_reports_alone():
    pool = FakePool()
    store = pool.documents("mrbeast_scam_reports")
    asyncio.run(store.write(_report(pool, report_id="900-7", review_message_id=55)))
    asyncio.run(store.write(_report(pool, report_id="901-7", review_message_id=56)))

    asyncio.run(mrbeast_scam._resolve_report(
        pool, "900-7", mrbeast_scam.STATE_CONFIRMED, 4242
    ))

    resolved = asyncio.run(store.read_one({"report_id": "900-7"}))
    untouched = asyncio.run(store.read_one({"report_id": "901-7"}))
    assert resolved["status"] == mrbeast_scam.STATE_CONFIRMED
    assert resolved["resolved_by"] == "4242"
    assert resolved["resolved_at"]
    assert untouched["status"] == mrbeast_scam.STATE_PENDING
    assert untouched.get("resolved_by") is None
    # The decision must not drop what the report carried.
    assert resolved["attachments"] == ["https://cdn.example/a.png"]
    assert resolved["image_hash"] == json.dumps([HEX])


def test_the_fingerprint_can_be_removed():
    pool = FakePool()
    cog = _cog(pool)
    asyncio.run(cog._store_bits(BITS, preview_url=None, confirmed_by=7))

    removed = asyncio.run(
        pool.documents("mrbeast_scams").delete({"image_hash": HEX})
    )

    assert removed == 1
    assert asyncio.run(pool.documents("mrbeast_scams").read()) == []


def test_the_sqlite_tables_serve_the_same_operations():
    async def scenario():
        connection = await aiosqlite.connect(":memory:")
        try:
            pool = SQLitePool(connection)
            for statement in SQLITE_SCHEMA:
                await pool.execute(statement)
            cog = _cog(pool)
            stored = await cog._store_bits(
                BITS, preview_url="https://cdn.example/a.png", confirmed_by=7
            )
            await pool.documents("mrbeast_scam_reports").write(_report(pool))
            await mrbeast_scam._resolve_report(
                pool, "900-7", mrbeast_scam.STATE_REJECTED, 4242
            )
            await pool.documents("mrbeast_scams").update(
                {"image_hash": stored}, {"$inc": {"times_deleted": 1}}
            )
            scam = await pool.fetchrow(
                "SELECT hash_bits, times_deleted, confirmed_by FROM mrbeast_scams "
                "WHERE image_hash = $1",
                stored,
            )
            report = await pool.fetchrow(
                "SELECT attachments, image_hash, status, resolved_by "
                "FROM mrbeast_scam_reports WHERE report_id = $1",
                "900-7",
            )
            return stored, scam, report
        finally:
            await connection.close()

    stored, scam, report = asyncio.run(scenario())
    assert stored == HEX
    assert scam["hash_bits"] == "".join(map(str, BITS))
    assert scam["times_deleted"] == 1
    assert scam["confirmed_by"] == "7"
    assert json.loads(report["attachments"]) == ["https://cdn.example/a.png"]
    assert json.loads(report["image_hash"]) == [HEX]
    assert report["status"] == mrbeast_scam.STATE_REJECTED
    assert report["resolved_by"] == "4242"
