"""Moderation config on the document API.

Production stores this collection two ways: the startup migration wrote the
settings as a ``data`` JSON blob under an int ``_id``, and every save since
wrote them flat under a text ``_id``.  Both must load, and a save must land on
the same document every time instead of creating a third shape.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from cogs.moderation import utils as moderation
from database.documents import MongoDocuments
from mongo_fake import Collection

MIGRATED = {
    "_id": 555,
    "guild_id": 555,
    "data": json.dumps(
        {"automod": {"antispam": True}, "spam_threshold": 6, "badwords": True}
    ),
}

LIVE = {
    "_id": "555",
    "guild_id": 555,
    "spam_threshold": 9,
    "badwords_presets": ["slurs"],
}


class FakePool:
    db_type = "mongodb"

    def __init__(self, documents):
        self.collection_obj = Collection(documents)

    def collection(self, name):
        return self.collection_obj

    def documents(self, name):
        return MongoDocuments(name, self.collection_obj)


def test_the_migrated_blob_and_the_live_config_both_load(monkeypatch):
    pool = FakePool({555: dict(MIGRATED), "555": dict(LIVE)})
    monkeypatch.setattr(moderation, "_pool", lambda: pool)

    configs = asyncio.run(moderation._load_all_moderation_configs())

    # Settings only the migrated blob has survive, and the live flat keys win
    # where they overlap.
    assert configs["555"]["automod"] == {"antispam": True}
    assert configs["555"]["badwords"] is True
    assert configs["555"]["spam_threshold"] == 9
    assert configs["555"]["badwords_presets"] == ["slurs"]


def test_a_blob_only_guild_is_not_read_as_defaults(monkeypatch):
    pool = FakePool({555: dict(MIGRATED)})
    monkeypatch.setattr(moderation, "_pool", lambda: pool)

    configs = asyncio.run(moderation._load_all_moderation_configs())

    assert configs["555"]["spam_threshold"] == 6


def test_a_save_lands_on_the_canonical_document(monkeypatch):
    pool = FakePool({555: dict(MIGRATED), "555": dict(LIVE)})
    monkeypatch.setattr(moderation, "_pool", lambda: pool)

    asyncio.run(
        moderation._save_guild_moderation_config(
            555, {"automod": {"antispam": False}, "spam_threshold": 12}
        )
    )

    documents = pool.collection_obj.documents
    # The int-keyed document is the collection's canonical key, so the write
    # replaces it and drops the blob it supersedes.
    assert documents[555]["spam_threshold"] == 12
    assert documents[555]["automod"] == {"antispam": False}
    assert "data" not in documents[555]
    # The duplicate is data to merge, not something a save silently rewrites.
    assert documents["555"] == LIVE
