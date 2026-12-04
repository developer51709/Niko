"""Last.fm scrobble consent on the document API.

One document per member in the music database. Reading a missing document means
"not opted in", and writing one flips the flag without losing the timestamp.
"""

from __future__ import annotations

import asyncio
import re
import sys
from pathlib import Path

import aiosqlite

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from database import SQLitePool  # noqa: E402
from database.documents import MongoDocuments  # noqa: E402
from mongo_fake import Collection  # noqa: E402
from utils.music.database import MusicDatabase  # noqa: E402

SQLITE_SCHEMA = """
CREATE TABLE music_scrobble_optins (
    user_id    INTEGER PRIMARY KEY,
    enabled    INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT    NOT NULL DEFAULT (datetime('now'))
)
"""

TIMESTAMP = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")


class FakePool:
    db_type = "mongodb"

    def __init__(self):
        self.collection = Collection()

    def documents(self, name):
        assert name == "music_scrobble_optins"
        return MongoDocuments(name, self.collection)


def _database(pool) -> MusicDatabase:
    database = MusicDatabase()
    database.pool = pool
    database._ready = True
    return database


def test_a_member_without_a_document_has_not_opted_in():
    database = _database(FakePool())

    assert asyncio.run(database.scrobble_enabled(42)) is False


def test_opting_in_writes_the_flag_and_a_timestamp():
    pool = FakePool()
    database = _database(pool)

    asyncio.run(database.set_scrobble_enabled(42, True))

    assert asyncio.run(database.scrobble_enabled(42)) is True
    document = pool.collection.documents[42]
    assert document["enabled"] == 1
    assert TIMESTAMP.match(document["updated_at"])


def test_opting_out_flips_the_flag_without_adding_a_document():
    pool = FakePool()
    database = _database(pool)

    asyncio.run(database.set_scrobble_enabled(42, True))
    asyncio.run(database.set_scrobble_enabled(42, False))

    assert asyncio.run(database.scrobble_enabled(42)) is False
    assert list(pool.collection.documents) == [42]
    assert pool.collection.documents[42]["enabled"] == 0


def test_consent_is_per_member():
    pool = FakePool()
    database = _database(pool)

    asyncio.run(database.set_scrobble_enabled(42, True))
    asyncio.run(database.set_scrobble_enabled(43, True))
    asyncio.run(database.set_scrobble_enabled(43, False))

    assert asyncio.run(database.scrobble_enabled(42)) is True
    assert asyncio.run(database.scrobble_enabled(43)) is False
    assert len(pool.collection.documents) == 2


def test_consent_round_trips_on_sqlite():
    async def scenario():
        connection = await aiosqlite.connect(":memory:")
        try:
            pool = SQLitePool(connection)
            await pool.execute(SQLITE_SCHEMA)
            database = _database(pool)
            await database.set_scrobble_enabled(42, True)
            enabled = await database.scrobble_enabled(42)
            await database.set_scrobble_enabled(42, False)
            row = await pool.fetchrow(
                "SELECT enabled, updated_at FROM music_scrobble_optins WHERE user_id = $1",
                42,
            )
            return enabled, await database.scrobble_enabled(42), row
        finally:
            await connection.close()

    enabled, disabled, row = asyncio.run(scenario())
    assert enabled is True
    assert disabled is False
    assert row["enabled"] == 0
    assert TIMESTAMP.match(row["updated_at"])
