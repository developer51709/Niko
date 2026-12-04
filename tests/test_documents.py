"""The JSON document API on both backends.

Production collections were written by the SQL translator, so these tests pin
the shapes that must keep working after a call site moves to documents: a
composite key joined into ``_id``, a single key stored as text, JSON columns
left as text, and a key change that has to move ``_id`` with it.

The SQLite half pins the opposite direction: the document API reads and writes
the same table the legacy SQL call sites still use.
"""

from __future__ import annotations

import asyncio
import json

import aiosqlite
import pytest

from database import SQLitePool
from database.documents import MongoDocuments


FOLLOWS_DDL = """
    CREATE TABLE follows (
        guild_id        INTEGER,
        platform        TEXT,
        username        TEXT,
        channel_id      INTEGER,
        template        TEXT DEFAULT '',
        last_post_id    TEXT,
        enabled         INTEGER NOT NULL DEFAULT 1,
        ping_role_id    INTEGER,
        failures        INTEGER NOT NULL DEFAULT 0,
        last_checked_at TEXT,
        PRIMARY KEY (guild_id, platform, username)
    )
"""

PREFIX_DDL = "CREATE TABLE prefix_config (guild_id INTEGER PRIMARY KEY, prefixes TEXT)"


# ── a MongoDB collection stand-in ───────────────────────────────────────────


def _matches(document: dict, filter_doc: dict | None) -> bool:
    for key, expected in (filter_doc or {}).items():
        actual = document.get(key)
        if isinstance(expected, dict):
            for operator, operand in expected.items():
                if operator == "$in" and actual not in operand:
                    return False
                if operator == "$ne" and actual == operand:
                    return False
                if operator == "$gt" and not (actual is not None and actual > operand):
                    return False
                if operator == "$gte" and not (actual is not None and actual >= operand):
                    return False
                if operator == "$lt" and not (actual is not None and actual < operand):
                    return False
                if operator == "$lte" and not (actual is not None and actual <= operand):
                    return False
            continue
        if actual != expected:
            return False
    return True


class _Result:
    def __init__(self, **fields):
        self.matched_count = 0
        self.modified_count = 0
        self.upserted_id = None
        self.deleted_count = 0
        for key, value in fields.items():
            setattr(self, key, value)


class _Cursor:
    def __init__(self, documents):
        self._documents = list(documents)

    def sort(self, keys):
        for key, direction in reversed(list(keys)):
            self._documents.sort(
                key=lambda document: document.get(key) or 0,
                reverse=int(direction) < 0,
            )
        return self

    def skip(self, count):
        self._documents = self._documents[int(count):]
        return self

    def limit(self, count):
        self._documents = self._documents[: int(count)]
        return self

    async def to_list(self, length=None):
        return [dict(document) for document in self._documents]


class _Collection:
    """The motor subset the document API uses, over a dict of documents."""

    def __init__(self):
        self.documents: dict = {}

    def find(self, filter_doc=None, projection=None):
        return _Cursor(
            [
                dict(document)
                for document in self.documents.values()
                if _matches(document, filter_doc)
            ]
        )

    async def find_one(self, filter_doc=None, projection=None):
        for document in self.documents.values():
            if _matches(document, filter_doc):
                return dict(document)
        return None

    async def replace_one(self, filter_doc, replacement, upsert=False):
        key = filter_doc["_id"]
        existed = key in self.documents
        if not existed and not upsert:
            return _Result()
        self.documents[key] = {"_id": key, **replacement}
        return _Result(
            matched_count=1 if existed else 0,
            modified_count=1 if existed else 0,
            upserted_id=None if existed else key,
        )

    async def update_one(self, filter_doc, update, upsert=False):
        for document in self.documents.values():
            if not _matches(document, filter_doc):
                continue
            for key, value in (update.get("$set") or {}).items():
                document[key] = value
            for key, value in (update.get("$inc") or {}).items():
                document[key] = int(document.get(key) or 0) + int(value)
            for key in update.get("$unset") or {}:
                document.pop(key, None)
            return _Result(matched_count=1, modified_count=1)
        if upsert:
            document = dict(update.get("$set") or {})
            document.update(update.get("$setOnInsert") or {})
            if "_id" in document:
                self.documents[document["_id"]] = document
                return _Result(upserted_id=document["_id"])
        return _Result()

    async def delete_one(self, filter_doc):
        for key, document in list(self.documents.items()):
            if _matches(document, filter_doc):
                del self.documents[key]
                return _Result(deleted_count=1)
        return _Result()

    async def delete_many(self, filter_doc):
        keys = [
            key
            for key, document in self.documents.items()
            if _matches(document, filter_doc)
        ]
        for key in keys:
            del self.documents[key]
        return _Result(deleted_count=len(keys))

    async def count_documents(self, filter_doc):
        return sum(
            1
            for document in self.documents.values()
            if _matches(document, filter_doc)
        )


# ── MongoDB: documents written by the SQL layer ─────────────────────────────


def test_a_composite_key_row_written_by_sql_is_found_and_updated():
    collection = _Collection()
    collection.documents["555_twitch_shroud"] = {
        "_id": "555_twitch_shroud",
        "guild_id": 555,
        "platform": "twitch",
        "username": "shroud",
        "channel_id": 321,
        "template": "",
        "last_post_id": "stream:1",
        "enabled": 1,
        "ping_role_id": None,
        "failures": 0,
        "last_checked_at": None,
    }
    documents = MongoDocuments("follows", collection)
    key = {"guild_id": 555, "platform": "twitch", "username": "shroud"}

    document = asyncio.run(documents.read_one(key))
    assert document["channel_id"] == 321
    assert document["enabled"] == 1

    asyncio.run(documents.update(key, {"$set": {"channel_id": 654}}))
    assert collection.documents["555_twitch_shroud"]["channel_id"] == 654
    assert asyncio.run(documents.count(key)) == 1


def test_a_json_column_left_as_text_is_parsed():
    collection = _Collection()
    collection.documents[7] = {
        "_id": 7,
        "guild_id": 7,
        "level_roles": '{"5": 9001}',
        "xp_excluded_channels": "[10, 11]",
    }
    documents = MongoDocuments("level_config", collection)

    document = asyncio.run(documents.read_one({"guild_id": 7}))
    assert document["level_roles"] == {"5": 9001}
    assert document["xp_excluded_channels"] == [10, 11]


def test_a_text_id_written_by_a_document_call_site_is_not_duplicated():
    collection = _Collection()
    # The onboarding store keyed its own documents as text; a document write
    # must replace that row, not add a second one for the same guild.
    collection.documents["42"] = {"_id": "42", "guild_id": 42, "welcome": "hi"}
    documents = MongoDocuments("onboarding", collection)

    result = asyncio.run(documents.write({"guild_id": 42, "welcome": "hello"}))

    assert result["created"] is False
    assert list(collection.documents) == ["42"]
    assert collection.documents["42"]["welcome"] == "hello"


def test_a_write_prefers_the_canonical_document_when_a_key_has_two():
    collection = _Collection()
    # The SQL layer keyed the guild as an int; a later native write keyed the
    # same guild as text. A document write must not alternate between them.
    collection.documents[555] = {"_id": 555, "guild_id": 555, "spam_threshold": 6}
    collection.documents["555"] = {"_id": "555", "guild_id": 555, "spam_threshold": 9}
    documents = MongoDocuments("moderation_config", collection)

    result = asyncio.run(documents.write({"guild_id": 555, "spam_threshold": 12}))

    assert result == {"id": 555, "created": False}
    assert collection.documents[555]["spam_threshold"] == 12
    assert collection.documents["555"]["spam_threshold"] == 9


def test_renaming_a_key_moves_the_id_with_it():
    collection = _Collection()
    collection.documents["555_twitch_shroud"] = {
        "_id": "555_twitch_shroud",
        "guild_id": 555,
        "platform": "twitch",
        "username": "shroud",
        "channel_id": 321,
    }
    documents = MongoDocuments("follows", collection)

    asyncio.run(
        documents.update(
            {"guild_id": 555, "platform": "twitch", "username": "shroud"},
            {"$set": {"username": "shroud2", "channel_id": 999}},
        )
    )

    assert "555_twitch_shroud" not in collection.documents
    renamed = collection.documents["555_twitch_shroud2"]
    assert renamed["username"] == "shroud2"
    assert renamed["channel_id"] == 999
    assert renamed["guild_id"] == 555
    assert asyncio.run(
        documents.read_one(
            {"guild_id": 555, "platform": "twitch", "username": "shroud2"}
        )
    )["channel_id"] == 999


def test_a_new_document_is_keyed_the_way_the_sql_layer_keys_it():
    collection = _Collection()
    documents = MongoDocuments("follows", collection)

    result = asyncio.run(
        documents.write(
            {
                "guild_id": 1,
                "platform": "reddit",
                "username": "r_place",
                "channel_id": 5,
            }
        )
    )

    assert result == {"id": "1_reddit_r_place", "created": True}
    assert collection.documents["1_reddit_r_place"]["username"] == "r_place"


def test_an_upsert_filtered_by_its_key_gets_that_key():
    collection = _Collection()
    documents = MongoDocuments("notifier_config", collection)

    asyncio.run(
        documents.update(
            {"guild_id": 9},
            {"$set": {"enabled": 0, "updated_at": "2026-12-04 00:00:00"}},
            upsert=True,
        )
    )

    assert collection.documents[9]["guild_id"] == 9
    assert collection.documents[9]["enabled"] == 0


# ── SQLite: the same rows the legacy SQL call sites use ─────────────────────


def test_sqlite_documents_read_write_the_follows_table(tmp_path):
    async def scenario():
        connection = await aiosqlite.connect(tmp_path / "database.db")
        pool = SQLitePool(connection)
        try:
            await pool.execute(FOLLOWS_DDL)
            # A row written by the legacy SQL surface.
            await pool.execute(
                "INSERT INTO follows (guild_id, platform, username, channel_id, "
                "enabled, failures) VALUES ($1, $2, $3, $4, $5, $6)",
                555,
                "twitch",
                "shroud",
                321,
                1,
                0,
            )

            documents = pool.documents("follows")
            key = {"guild_id": 555, "platform": "twitch", "username": "shroud"}
            document = await documents.read_one(key)
            assert document["channel_id"] == 321
            assert document["enabled"] == 1

            await documents.update(key, {"$set": {"channel_id": 654}})
            assert (await documents.read_one(key))["channel_id"] == 654

            await documents.update(key, {"$set": {"username": "shroud2"}})
            assert await documents.read_one(key) is None
            moved = {"guild_id": 555, "platform": "twitch", "username": "shroud2"}
            assert (await documents.read_one(moved))["channel_id"] == 654

            created = await documents.write(
                {
                    "guild_id": 556,
                    "platform": "youtube",
                    "username": "Display|UC123",
                    "channel_id": 10,
                    "enabled": 1,
                    "failures": 0,
                }
            )
            assert created["created"] is True
            assert await documents.count() == 2
            assert await documents.count({"guild_id": {"$in": [555, 556]}}) == 2

            assert await documents.delete(moved) == 1
            assert await documents.count() == 1

            with pytest.raises(ValueError):
                await documents.read({"guild_id": {"$regex": "5"}})
        finally:
            await connection.close()

    asyncio.run(scenario())


def test_sqlite_documents_round_trip_json_columns(tmp_path):
    async def scenario():
        connection = await aiosqlite.connect(tmp_path / "database.db")
        pool = SQLitePool(connection)
        try:
            await pool.execute(PREFIX_DDL)
            # Text written by the legacy SQL layer reads back as JSON.
            await pool.execute(
                "INSERT INTO prefix_config (guild_id, prefixes) VALUES ($1, $2)",
                1,
                json.dumps(["!", "?"]),
            )
            documents = pool.documents("prefix_config")
            assert (await documents.read_one({"guild_id": 1}))["prefixes"] == ["!", "?"]

            # A document write lands in that same table as text.
            await documents.write({"guild_id": 2, "prefixes": ["~"]})
            row = await pool.fetchrow(
                "SELECT prefixes FROM prefix_config WHERE guild_id = $1", 2
            )
            assert json.loads(row["prefixes"]) == ["~"]
        finally:
            await connection.close()

    asyncio.run(scenario())
