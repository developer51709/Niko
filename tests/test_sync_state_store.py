"""The command sync state on the document API.

One small key/value table backs three unrelated decisions: the slash-command
fingerprint that skips a redundant sync, the map of command IDs used in
mentions, and the owner's automatic locale-sync choice. Each of them has to
round-trip through the store and treat a missing key as "never set".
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

from database import SQLitePool  # noqa: E402
from database.documents import MongoDocuments  # noqa: E402
from events.startup import sync as startup_sync  # noqa: E402
from mongo_fake import Collection  # noqa: E402
from utils import command_ids  # noqa: E402
from webapp import locale_feed  # noqa: E402

SQLITE_SCHEMA = "CREATE TABLE sync_state (key TEXT PRIMARY KEY, value TEXT)"


class FakePool:
    db_type = "mongodb"

    def __init__(self):
        self.collections = {}

    def documents(self, name):
        return MongoDocuments(name, self.collections.setdefault(name, Collection()))


def _bot(pool):
    return SimpleNamespace(cxn=pool)


def test_the_fingerprint_round_trips_and_a_missing_key_is_none():
    pool = FakePool()

    assert asyncio.run(startup_sync._db_stored_fingerprint(_bot(pool))) is None

    asyncio.run(startup_sync._db_store_fingerprint(_bot(pool), "abc123"))
    assert asyncio.run(startup_sync._db_stored_fingerprint(_bot(pool))) == "abc123"

    asyncio.run(startup_sync._db_store_fingerprint(_bot(pool), "def456"))
    assert asyncio.run(startup_sync._db_stored_fingerprint(_bot(pool))) == "def456"
    assert len(pool.collections["sync_state"].documents) == 1


def test_the_command_id_map_round_trips():
    pool = FakePool()
    command_ids.remember({})
    tree = [SimpleNamespace(name="setup", id=42, type=1, options=[])]

    saved = asyncio.run(command_ids.save(_bot(pool), tree))
    assert saved == {"setup": 42}

    command_ids.remember({})
    assert asyncio.run(command_ids.load(_bot(pool))) == {"setup": 42}
    assert command_ids.mention("setup") == "</setup:42>"

    document = asyncio.run(
        pool.documents("sync_state").read_one({"key": command_ids.COMMAND_IDS_KEY})
    )
    assert json.loads(document["value"]) == {"setup": 42}


def test_the_automatic_locale_sync_choice_defaults_to_on():
    pool = FakePool()

    assert asyncio.run(locale_feed.load_settings(_bot(pool))) is True
    assert locale_feed._settings["auto"] is True

    asyncio.run(locale_feed.set_auto_sync(False, actor="tester", bot=_bot(pool)))
    stored = asyncio.run(pool.documents("sync_state").read_one({"key": locale_feed._AUTO_SYNC_KEY}))
    assert stored["value"] == "0"

    assert asyncio.run(locale_feed.load_settings(_bot(pool))) is False

    # Turning it back on removes the document rather than storing "1".
    asyncio.run(locale_feed.set_auto_sync(True, actor="tester", bot=_bot(pool)))
    assert asyncio.run(pool.documents("sync_state").read_one({"key": locale_feed._AUTO_SYNC_KEY})) is None
    assert asyncio.run(locale_feed.load_settings(_bot(pool))) is True


def test_a_missing_command_map_leaves_the_known_map_alone():
    pool = FakePool()
    command_ids.remember({"setup": 42})

    assert asyncio.run(command_ids.load(_bot(pool))) == {"setup": 42}


def test_the_sqlite_table_serves_the_same_store():
    async def scenario():
        connection = await aiosqlite.connect(":memory:")
        try:
            pool = SQLitePool(connection)
            await pool.execute(SQLITE_SCHEMA)
            store = pool.documents("sync_state")
            await store.update({"key": "fingerprint"}, {"$set": {"value": "abc"}}, upsert=True)
            await store.update({"key": "fingerprint"}, {"$set": {"value": "def"}}, upsert=True)
            await store.write({"key": "auto_sync", "value": "0"})
            auto = await store.read_one({"key": "auto_sync"})
            await store.delete({"key": "auto_sync"})
            row = await pool.fetchrow("SELECT value FROM sync_state WHERE key = $1", "fingerprint")
            count = await store.count()
            return row, auto, await store.read_one({"key": "auto_sync"}), count
        finally:
            await connection.close()

    row, auto, gone, count = asyncio.run(scenario())
    assert row["value"] == "def"
    assert auto["value"] == "0"
    assert gone is None
    assert count == 1
