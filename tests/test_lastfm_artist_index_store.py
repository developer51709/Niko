"""The per-guild Last.fm artist index on the document API.

One document per (guild, member, artist). Indexing only ever raises a stored
playcount, listeners rank by that count, and every lookup the cog makes is a
keyed read.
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
CREATE TABLE lastfm_artist_index (
    guild_id    INTEGER NOT NULL,
    user_id     INTEGER NOT NULL,
    artist_key  TEXT    NOT NULL,
    artist_name TEXT    NOT NULL,
    playcount   INTEGER NOT NULL DEFAULT 0,
    updated_at  REAL    NOT NULL,
    PRIMARY KEY (guild_id, user_id, artist_key)
)
"""


class FakePool:
    db_type = "mongodb"

    def __init__(self):
        self.collection = Collection()

    def documents(self, name):
        assert name == "lastfm_artist_index"
        return MongoDocuments(name, self.collection)


def test_indexing_writes_one_document_per_guild_member_and_artist():
    pool = FakePool()

    written = asyncio.run(
        _store.index_artists(pool, 10, 20, [("Radiohead", 40), ("Björk", 7)])
    )

    assert written == 2
    assert len(pool.collection.documents) == 2
    radiohead = next(
        document
        for document in pool.collection.documents.values()
        if document["artist_key"] == "radiohead"
    )
    assert radiohead["guild_id"] == 10
    assert radiohead["user_id"] == 20
    assert radiohead["artist_name"] == "Radiohead"
    assert radiohead["playcount"] == 40
    assert isinstance(radiohead["updated_at"], float)


def test_indexing_only_raises_a_count_and_skips_repeats():
    pool = FakePool()

    asyncio.run(_store.index_artists(pool, 10, 20, [("Radiohead", 500)]))
    lowered = asyncio.run(_store.index_artists(pool, 10, 20, [("Radiohead", 20)]))
    repeats = asyncio.run(_store.index_artists(pool, 10, 20, [("Radiohead", 500)]))
    raised = asyncio.run(_store.index_artists(pool, 10, 20, [("Radiohead", 900)]))

    assert (lowered, repeats, raised) == (0, 0, 1)
    assert len(pool.collection.documents) == 1
    assert asyncio.run(_store.user_index(pool, 10, 20)) == {"radiohead": 900}


def test_listeners_rank_by_playcount_and_respect_the_limit():
    pool = FakePool()

    asyncio.run(_store.index_artists(pool, 10, 1, [("Radiohead", 40)]))
    asyncio.run(_store.index_artists(pool, 10, 2, [("Radiohead", 900)]))
    asyncio.run(_store.index_artists(pool, 10, 3, [("Radiohead", 7)]))
    asyncio.run(_store.index_artists(pool, 11, 4, [("Radiohead", 5000)]))

    listeners = asyncio.run(_store.artist_listeners(pool, 10, "radiohead"))

    assert [row["user_id"] for row in listeners] == [2, 1, 3]
    assert [row["playcount"] for row in listeners] == [900, 40, 7]
    assert len(asyncio.run(_store.artist_listeners(pool, 10, "Radiohead", limit=2))) == 2
    assert asyncio.run(_store.artist_listeners(pool, 12, "Radiohead")) == []


def test_the_keyed_reads_answer_from_the_index():
    pool = FakePool()
    asyncio.run(_store.index_artists(pool, 10, 20, [("Radiohead", 40), ("Björk", 7)]))
    asyncio.run(_store.index_artists(pool, 10, 21, [("Björk", 3)]))
    asyncio.run(_store.index_artists(pool, 11, 22, [("Björk", 70)]))

    row = asyncio.run(_store.user_artist_row(pool, 10, 20, "  the beatles "))
    assert row is None
    row = asyncio.run(_store.user_artist_row(pool, 10, 20, "BJÖRK"))
    assert row["playcount"] == 7

    guild = asyncio.run(_store.guild_index(pool, 10))
    assert len(guild) == 3
    assert asyncio.run(_store.indexed_user_ids(pool, 10)) == {20, 21}
    assert asyncio.run(_store.indexed_user_ids(pool, 12)) == set()


def test_the_index_round_trips_on_sqlite():
    async def scenario():
        connection = await aiosqlite.connect(":memory:")
        try:
            pool = SQLitePool(connection)
            await pool.execute(SQLITE_SCHEMA)
            await _store.index_artists(pool, 10, 20, [("Radiohead", 500)])
            await _store.index_artists(pool, 10, 20, [("Radiohead", 20)])
            await _store.index_artists(pool, 10, 21, [("Radiohead", 900)])
            await _store.index_artists(pool, 10, 21, [("Radiohead", 1200)])
            return (
                await _store.user_index(pool, 10, 20),
                await _store.artist_listeners(pool, 10, "Radiohead"),
                await pool.fetch(
                    "SELECT user_id, playcount FROM lastfm_artist_index ORDER BY user_id"
                ),
            )
        finally:
            await connection.close()

    user, listeners, rows = asyncio.run(scenario())
    assert user == {"radiohead": 500}
    assert [(row["user_id"], row["playcount"]) for row in listeners] == [(21, 1200), (20, 500)]
    assert [dict(row) for row in rows] == [
        {"user_id": 20, "playcount": 500},
        {"user_id": 21, "playcount": 1200},
    ]
