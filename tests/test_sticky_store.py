"""The sticky message store on the document API.

One document per channel, keyed on ``channel_id``.  The repost only changes
``message_id``, so it must not drop the sticky's content or its creator.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from cogs.utility.sticky import COLLECTION, StickyCog  # noqa: E402
from database.documents import MongoDocuments  # noqa: E402
from mongo_fake import Collection  # noqa: E402

GUILD_ID = 11
CHANNEL_ID = 22


class FakePool:
    db_type = "mongodb"

    def __init__(self, documents=None):
        self.collection = Collection(documents)

    def documents(self, name):
        assert name == COLLECTION
        return MongoDocuments(name, self.collection)


def _cog(pool):
    return StickyCog(SimpleNamespace(cxn=pool))


def _sticky(**overrides):
    document = {
        "channel_id": CHANNEL_ID,
        "guild_id": GUILD_ID,
        "content": "Read the rules",
        "color": 0x5865F2,
        "message_id": 900,
        "created_by": 5,
        "created_at": "2026-01-01 00:00:00",
    }
    document.update(overrides)
    return document


def test_a_sticky_is_stored_under_its_channel_and_read_back():
    pool = FakePool()

    asyncio.run(_cog(pool)._save(_sticky()))

    stored = pool.collection.documents[CHANNEL_ID]
    assert stored["content"] == "Read the rules"
    assert asyncio.run(_cog(pool)._get(GUILD_ID, CHANNEL_ID))["content"] == "Read the rules"


def test_an_unknown_channel_has_no_sticky():
    assert asyncio.run(_cog(FakePool())._get(GUILD_ID, CHANNEL_ID)) is None


def test_saving_again_replaces_the_same_document():
    pool = FakePool()
    cog = _cog(pool)

    asyncio.run(cog._save(_sticky()))
    asyncio.run(cog._save(_sticky(content="Updated rules", message_id=901)))

    assert len(pool.collection.documents) == 1
    assert pool.collection.documents[CHANNEL_ID]["content"] == "Updated rules"


def test_the_guild_count_ignores_other_guilds():
    pool = FakePool()
    cog = _cog(pool)

    asyncio.run(cog._save(_sticky()))
    asyncio.run(cog._save(_sticky(channel_id=23)))
    asyncio.run(cog._save(_sticky(channel_id=24, guild_id=12)))

    assert asyncio.run(cog._get_count(GUILD_ID)) == 2
    assert asyncio.run(cog._get_count(12)) == 1


def test_a_repost_only_changes_the_message_id():
    pool = FakePool()
    cog = _cog(pool)
    asyncio.run(cog._save(_sticky()))

    asyncio.run(cog._set_message_id(CHANNEL_ID, 999))

    stored = pool.collection.documents[CHANNEL_ID]
    assert stored["message_id"] == 999
    assert stored["content"] == "Read the rules"
    assert stored["created_by"] == 5
    assert stored["created_at"] == "2026-01-01 00:00:00"


def test_removing_a_sticky_deletes_its_document():
    pool = FakePool()
    cog = _cog(pool)
    asyncio.run(cog._save(_sticky()))

    asyncio.run(cog._remove(CHANNEL_ID))

    assert pool.collection.documents == {}
    assert asyncio.run(cog._get(GUILD_ID, CHANNEL_ID)) is None
