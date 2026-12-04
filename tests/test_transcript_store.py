"""The ticket transcript store on the document API.

A transcript is one document keyed by its short id. Saving keeps the metadata
and the serialized messages, reading parses them back, refreshing a reopened
ticket rewrites the same document, and the guild listing stays a bounded,
newest-first index that never ships the message bodies.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import aiosqlite

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from database import SQLitePool  # noqa: E402
from database.documents import MongoDocuments  # noqa: E402
from mongo_fake import Collection  # noqa: E402
from utils.tickets import transcripts  # noqa: E402

MESSAGES = [
    {
        "timestamp": "2026-01-01 00:00:00 UTC",
        "author": "Ada#0001",
        "author_id": 7,
        "content": "hello",
        "attachments": [],
        "embeds": [],
    }
]

SQLITE_SCHEMA = """
CREATE TABLE transcripts (
    transcript_id TEXT PRIMARY KEY,
    guild_id      INTEGER NOT NULL,
    channel_id    INTEGER NOT NULL,
    channel_name  TEXT NOT NULL,
    opener_id     INTEGER NOT NULL,
    category      TEXT NOT NULL,
    claimed_by    INTEGER,
    message_count INTEGER NOT NULL DEFAULT 0,
    messages      TEXT NOT NULL DEFAULT '[]',
    created_at    TEXT NOT NULL
)
"""


class FakePool:
    db_type = "mongodb"

    def __init__(self):
        self.collections = {}

    def documents(self, name):
        return MongoDocuments(name, self.collections.setdefault(name, Collection()))


def _save(pool, transcript_id="abc123", **overrides):
    values = {
        "transcript_id": transcript_id,
        "guild_id": 111,
        "channel_id": 99,
        "channel_name": "ticket-0099",
        "opener_id": 7,
        "category": "Billing",
        "messages": MESSAGES,
        "claimed_by": None,
    }
    values.update(overrides)
    return asyncio.run(transcripts.save_transcript(pool, **values))


def test_a_saved_transcript_reads_back_with_its_messages_parsed():
    pool = FakePool()

    assert _save(pool) == "abc123"
    stored = asyncio.run(transcripts.get_transcript(pool, "abc123"))

    assert stored["transcript_id"] == "abc123"
    assert stored["guild_id"] == 111
    assert stored["channel_id"] == 99
    assert stored["channel_name"] == "ticket-0099"
    assert stored["opener_id"] == 7
    assert stored["category"] == "Billing"
    assert stored["claimed_by"] is None
    assert stored["message_count"] == 1
    assert stored["messages"] == MESSAGES
    assert stored["created_at"]
    assert asyncio.run(transcripts.get_transcript(pool, "missing")) is None


def test_a_claimed_transcript_keeps_the_staff_member():
    pool = FakePool()
    _save(pool, claimed_by=42)

    stored = asyncio.run(transcripts.get_transcript(pool, "abc123"))

    assert stored["claimed_by"] == 42
    assert asyncio.run(transcripts.transcript_exists(pool, "abc123")) is True
    assert asyncio.run(transcripts.transcript_exists(pool, "nope")) is False


def test_refreshing_a_reopened_ticket_rewrites_the_same_document():
    pool = FakePool()
    _save(pool)
    first = asyncio.run(transcripts.get_transcript(pool, "abc123"))
    more = MESSAGES + [
        {
            "timestamp": "2026-01-01 00:01:00 UTC",
            "author": "Kit#0002",
            "author_id": 8,
            "content": "hi again",
            "attachments": [],
            "embeds": [],
        }
    ]

    asyncio.run(
        transcripts.update_transcript(
            pool,
            "abc123",
            channel_name="ticket-renamed",
            category="General",
            claimed_by=9,
            messages=more,
        )
    )
    updated = asyncio.run(transcripts.get_transcript(pool, "abc123"))

    assert len(pool.collections["transcripts"].documents) == 1
    assert updated["created_at"] == first["created_at"]
    assert updated["channel_id"] == 99
    assert updated["channel_name"] == "ticket-renamed"
    assert updated["category"] == "General"
    assert updated["claimed_by"] == 9
    assert updated["message_count"] == 2
    assert [m["content"] for m in updated["messages"]] == ["hello", "hi again"]


def test_the_guild_index_is_bounded_newest_first_and_body_free():
    pool = FakePool()
    store = pool.documents("transcripts")
    for transcript_id, created_at in (
        ("t1", "2026-01-01 00:00:00"),
        ("t2", "2026-01-03 00:00:00"),
        ("t3", "2026-01-02 00:00:00"),
        ("t4", "2026-01-04 00:00:00"),
    ):
        asyncio.run(store.write({
            "transcript_id": transcript_id,
            "guild_id": 111,
            "channel_id": 1,
            "channel_name": f"ticket-{transcript_id}",
            "opener_id": 7,
            "category": "General",
            "claimed_by": None,
            "message_count": 1,
            "messages": json.dumps(MESSAGES),
            "created_at": created_at,
        }))
    asyncio.run(store.write({
        "transcript_id": "other",
        "guild_id": 222,
        "channel_id": 2,
        "channel_name": "ticket-other",
        "opener_id": 7,
        "category": "General",
        "claimed_by": None,
        "message_count": 1,
        "messages": json.dumps(MESSAGES),
        "created_at": "2026-01-05 00:00:00",
    }))

    page = asyncio.run(transcripts.get_guild_transcripts(pool, 111, limit=2))
    next_page = asyncio.run(transcripts.get_guild_transcripts(pool, 111, limit=2, offset=2))

    assert [row["transcript_id"] for row in page] == ["t4", "t2"]
    assert [row["transcript_id"] for row in next_page] == ["t3", "t1"]
    assert "messages" not in page[0]
    assert page[0]["channel_name"] == "ticket-t4"
    assert asyncio.run(transcripts.get_guild_transcripts(pool, 999)) == []


def test_the_sqlite_table_serves_the_same_lifecycle():
    async def scenario():
        connection = await aiosqlite.connect(":memory:")
        try:
            pool = SQLitePool(connection)
            await pool.execute(SQLITE_SCHEMA)
            await transcripts.save_transcript(
                pool,
                transcript_id="abc123",
                guild_id=111,
                channel_id=99,
                channel_name="ticket-0099",
                opener_id=7,
                category="Billing",
                messages=MESSAGES,
                claimed_by=42,
            )
            before = await transcripts.get_transcript(pool, "abc123")
            await transcripts.update_transcript(
                pool,
                "abc123",
                channel_name="ticket-renamed",
                category="General",
                claimed_by=None,
                messages=MESSAGES * 2,
            )
            after = await transcripts.get_transcript(pool, "abc123")
            listed = await transcripts.get_guild_transcripts(pool, 111)
            exists = await transcripts.transcript_exists(pool, "abc123")
            return before, after, listed, exists
        finally:
            await connection.close()

    before, after, listed, exists = asyncio.run(scenario())
    assert before["messages"] == MESSAGES
    assert before["claimed_by"] == 42
    assert after["channel_name"] == "ticket-renamed"
    assert after["category"] == "General"
    assert after["claimed_by"] is None
    assert after["message_count"] == 2
    assert [row["transcript_id"] for row in listed] == ["abc123"]
    assert "messages" not in listed[0]
    assert exists is True
