"""The suggestion stores on the document API.

One config document per guild and one document per suggestion, keyed on the
card's message id. Votes live in the ``voters`` JSON column, so both backends
hand it back as a dict, and suggestions the SQL path wrote as text still load.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import aiosqlite
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from cogs.social.suggestions import Suggestions  # noqa: E402
from database import SQLitePool  # noqa: E402
from database.documents import MongoDocuments  # noqa: E402
from mongo_fake import Collection  # noqa: E402

GUILD = 10
MESSAGE = 777

SQLITE_SCHEMA = """
CREATE TABLE suggestion_config (
    guild_id  INTEGER PRIMARY KEY,
    channel_id INTEGER,
    next_id   INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE suggestions (
    message_id INTEGER PRIMARY KEY,
    guild_id   INTEGER NOT NULL,
    suggestion_id INTEGER NOT NULL,
    text       TEXT NOT NULL,
    author_id  INTEGER NOT NULL,
    status     TEXT NOT NULL DEFAULT 'open',
    up         INTEGER NOT NULL DEFAULT 0,
    down       INTEGER NOT NULL DEFAULT 0,
    voters     TEXT NOT NULL DEFAULT '{}',
    channel_id INTEGER NOT NULL,
    verdict    TEXT,
    created_at INTEGER NOT NULL
);
"""


class FakePool:
    db_type = "mongodb"

    def __init__(self, documents=None):
        self.collections = {
            name: Collection(docs) for name, docs in (documents or {}).items()
        }

    def documents(self, name):
        return MongoDocuments(name, self.collections.setdefault(name, Collection()))

    def stored(self, name):
        return self.collections.setdefault(name, Collection()).documents


def _cog(pool):
    cog = Suggestions.__new__(Suggestions)
    cog.bot = SimpleNamespace(cxn=pool)
    cog.data = {"guilds": {}}
    return cog


def _suggestion(**overrides):
    suggestion = {
        "id": 1,
        "text": "Add a music channel",
        "author_id": 99,
        "status": "open",
        "up": 0,
        "down": 0,
        "voters": {},
        "message_id": MESSAGE,
        "channel_id": 55,
        "verdict": None,
        "created_at": 1_700_000_000,
    }
    suggestion.update(overrides)
    return suggestion


def test_a_config_is_one_document_per_guild():
    pool = FakePool()

    asyncio.run(_cog(pool)._persist_config(GUILD, {"channel_id": 55, "next_id": 3}))

    stored = pool.stored("suggestion_config")[GUILD]
    assert stored["guild_id"] == GUILD
    assert stored["channel_id"] == 55
    assert stored["next_id"] == 3


def test_a_suggestion_is_one_document_keyed_on_its_message():
    pool = FakePool()

    asyncio.run(_cog(pool)._persist_suggestion(GUILD, _suggestion(voters={"99": "up"})))

    stored = pool.stored("suggestions")[MESSAGE]
    assert stored["guild_id"] == GUILD
    assert stored["suggestion_id"] == 1
    assert stored["voters"] == {"99": "up"}
    assert stored["verdict"] is None


def test_a_second_vote_replaces_the_suggestion_in_place():
    pool = FakePool()
    cog = _cog(pool)

    asyncio.run(cog._persist_suggestion(GUILD, _suggestion()))
    asyncio.run(cog._persist_suggestion(GUILD, _suggestion(up=1, voters={"99": "up"})))

    assert list(pool.stored("suggestions")) == [MESSAGE]
    assert pool.stored("suggestions")[MESSAGE]["up"] == 1
    assert pool.stored("suggestions")[MESSAGE]["voters"] == {"99": "up"}


def test_the_cache_loads_from_documents_including_legacy_voter_text():
    pool = FakePool({
        "suggestion_config": {
            GUILD: {"_id": GUILD, "guild_id": GUILD, "channel_id": 55, "next_id": 4},
        },
        "suggestions": {
            MESSAGE: {
                "_id": MESSAGE,
                "message_id": MESSAGE,
                "guild_id": GUILD,
                "suggestion_id": 3,
                "text": "Ship it",
                "author_id": 99,
                "status": "approved",
                "up": 2,
                "down": 1,
                "voters": json.dumps({"99": "up", "98": "down"}),
                "channel_id": 55,
                "verdict": json.dumps({"by": "admin", "reason": "yes"}),
                "created_at": 1_700_000_000,
            },
        },
    })

    cog = _cog(pool)

    asyncio.run(cog._load_database())

    stored = cog.data["guilds"][str(GUILD)]
    assert stored["channel_id"] == 55
    assert stored["next_id"] == 4
    item = stored["items"]["3"]
    assert item["id"] == 3
    assert item["voters"] == {"99": "up", "98": "down"}
    assert item["verdict"] == {"by": "admin", "reason": "yes"}


def test_both_stores_round_trip_on_sqlite():
    async def scenario():
        connection = await aiosqlite.connect(":memory:")
        try:
            pool = SQLitePool(connection)
            await connection.executescript(SQLITE_SCHEMA)
            await connection.commit()

            writer = _cog(pool)
            await writer._persist_config(GUILD, {"channel_id": 55, "next_id": 2})
            await writer._persist_suggestion(
                GUILD, _suggestion(voters={"99": "down"}, verdict={"by": "admin", "reason": "no"})
            )

            reader = _cog(pool)
            await reader._load_database()
            raw = await pool.fetchrow(
                "SELECT voters, verdict FROM suggestions WHERE message_id = $1", MESSAGE
            )
            return reader.data["guilds"][str(GUILD)], raw
        finally:
            await connection.close()

    guild, raw = asyncio.run(scenario())
    assert guild["channel_id"] == 55
    assert guild["next_id"] == 2
    item = guild["items"]["1"]
    assert item["voters"] == {"99": "down"}
    assert item["verdict"] == {"by": "admin", "reason": "no"}
    # The table keeps its single TEXT columns, as the SQL path left them.
    assert json.loads(raw["voters"]) == {"99": "down"}
    assert json.loads(raw["verdict"]) == {"by": "admin", "reason": "no"}
