"""Regression tests for MongoDB-backed leveling persistence."""

import asyncio
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace


SRC_DIR = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC_DIR))

from database import MongoPool, Row
from database.documents import MongoDocuments
from mongo_fake import Collection


class FakeCursor:
    def __init__(self, rows=None):
        self.rows = rows or []

    async def to_list(self, length=None):
        return list(self.rows)


class FakeCollection:
    def __init__(self):
        self.deleted_filters = []
        self.replacements = []
        self.find_filters = []
        self.documents = {}

    def find(self, filter_dict, projection=None):
        self.find_filters.append(filter_dict)
        return FakeCursor()

    async def find_one(self, filter_dict, projection=None):
        self.find_filters.append(filter_dict)
        doc = self.documents.get(filter_dict.get("_id"))
        return dict(doc) if doc else None

    async def delete_many(self, filter_dict):
        self.deleted_filters.append(filter_dict)

    async def replace_one(self, filter_dict, document, upsert=False):
        self.replacements.append((filter_dict, document, upsert))
        if upsert:
            self.documents[filter_dict["_id"]] = document


class FakeDatabase(dict):
    def __getitem__(self, collection_name):
        return self.setdefault(collection_name, FakeCollection())


class FakeClient:
    def __init__(self):
        self.database = FakeDatabase()

    def __getitem__(self, database_name):
        return self.database


def make_pool():
    client = FakeClient()
    return MongoPool(client, "test"), client.database


class SeededCollection(FakeCollection):
    """FakeCollection that also serves the documents it holds."""

    def __init__(self, docs=None):
        super().__init__()
        self.documents = {doc.get("_id"): doc for doc in docs or []}

    def find(self, filter_dict, projection=None):
        self.find_filters.append(filter_dict)
        doc = self.documents.get(filter_dict.get("_id"))
        return FakeCursor([doc] if doc else [])


class SingleRowCxn:
    """Stand-in for the bot pool that serves one prepared config document."""

    def __init__(self, row):
        self.row = row

    def documents(self, name):
        assert name == "level_config"
        row = {key: value for key, value in self.row.items() if key != "_id"}

        class _Documents:
            async def read_one(self, filter_doc):
                assert filter_doc == {"guild_id": 555}
                return dict(row)

        return _Documents()


def level_config_row(level_roles):
    return {
        "_id": 555,
        "guild_id": 555,
        "xp_enabled": 1,
        "xp_multiplier": 1.0,
        "xp_cooldown": 0,
        "level_up_channel": None,
        "level_up_message": None,
        "level_roles": level_roles,
        "xp_excluded_channels": json.dumps([]),
        "xp_vc_enabled": 0,
    }


def read_leveling_cfg(row):
    """Run the cog's own config read against a prepared document."""
    from cogs.leveling.cog import Leveling

    cog = object.__new__(Leveling)
    cog.bot = SimpleNamespace(cxn=SingleRowCxn(row))
    return asyncio.run(cog._guild_cfg(555))


class MongoLevelingTests(unittest.TestCase):
    def test_a_level_write_uses_the_guild_and_user_composite_id(self):
        pool, database = make_pool()

        asyncio.run(pool.documents("levels").write({
            "guild_id": 123,
            "user_id": 456,
            "xp": 0,
            "level": 7,
        }))

        self.assertEqual(database["levels"].replacements, [(
            {"_id": "123_456"},
            {"guild_id": 123, "user_id": 456, "xp": 0, "level": 7},
            True,
        )])

    def test_a_level_lookup_filters_on_the_composite_id(self):
        pool, database = make_pool()

        asyncio.run(pool.documents("levels").read_one(
            {"guild_id": 123, "user_id": 456}
        ))

        self.assertEqual(database["levels"].find_filters, [{"_id": "123_456"}])

    def test_a_legacy_user_only_document_is_not_replaced(self):
        pool, database = make_pool()
        collection = SeededCollection(
            [{"_id": 456, "guild_id": 999, "user_id": 456}]
        )
        database["levels"] = collection

        asyncio.run(pool.documents("levels").write({
            "guild_id": 123,
            "user_id": 456,
            "xp": 0,
            "level": 7,
        }))

        self.assertIn(456, collection.documents)
        self.assertEqual(collection.documents[456]["guild_id"], 999)


class MongoLevelConfigReadTests(unittest.TestCase):
    """A saved reward must survive the read that follows it.

    The document API decodes the JSON columns while SQLite hands them over as
    text. The cog used to call ``json.loads`` unconditionally, so on MongoDB the
    parsed dict raised, the ``except`` branch set the mapping to ``{}``, and a
    reward added in the dashboard disappeared on the next page load (and never
    granted its role).
    """

    def stored(self, level_roles):
        collection = Collection({555: {**level_config_row(level_roles), "_id": 555}})
        return asyncio.run(
            MongoDocuments("level_config", collection).read_one({"guild_id": 555})
        )

    def test_the_document_api_decodes_the_level_roles_column(self):
        document = self.stored(json.dumps({"5": 123456789012345678}))

        self.assertIsInstance(document["level_roles"], dict)

    def test_mongo_backed_level_roles_are_read_back(self):
        document = self.stored(json.dumps({
            "5": 123456789012345678,
            "10": 987654321098765432,
        }))

        cfg = read_leveling_cfg(document)

        self.assertEqual(cfg["level_roles"], {
            "5": 123456789012345678,
            "10": 987654321098765432,
        })

    def test_sqlite_text_level_roles_are_still_parsed(self):
        row = Row(level_config_row(json.dumps({"7": 123456789012345678})))

        cfg = read_leveling_cfg(row)

        self.assertEqual(cfg["level_roles"], {"7": 123456789012345678})

    def test_unreadable_level_roles_fall_back_to_empty(self):
        cfg = read_leveling_cfg(level_config_row("not json"))

        self.assertEqual(cfg["level_roles"], {})


if __name__ == "__main__":
    unittest.main()
