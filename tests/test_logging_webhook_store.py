"""The log webhook store on the document API.

One document per logging channel, keyed on ``(guild_id, channel_id)``: a
recreated webhook replaces the channel's document rather than leaving a second
one behind, and forgetting a stale webhook removes only that channel's.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import database  # noqa: E402
from cogs.logging.cog import ServerLogger  # noqa: E402
from database.documents import MongoDocuments  # noqa: E402
from mongo_fake import Collection  # noqa: E402

GUILD = 11
CHANNEL = 22


class FakePool:
    db_type = "mongodb"

    def __init__(self, documents=None):
        self.collection = Collection(documents)

    def documents(self, name):
        assert name == "logging_webhooks"
        return MongoDocuments(name, self.collection)


def _cog():
    # __init__ takes a bot and registers listeners; the store helpers do not.
    return ServerLogger.__new__(ServerLogger)


def _webhook(webhook_id=900, token="tok"):
    return SimpleNamespace(id=webhook_id, token=token)


def _use(monkeypatch, pool):
    monkeypatch.setattr(database, "_shared_pool", pool, raising=False)
    return pool


def test_a_webhook_is_stored_under_its_channel(monkeypatch):
    pool = _use(monkeypatch, FakePool())
    cog = _cog()

    asyncio.run(cog._store_log_webhook(GUILD, CHANNEL, _webhook()))

    stored = pool.collection.documents[f"{GUILD}_{CHANNEL}"]
    assert stored["guild_id"] == GUILD
    assert stored["channel_id"] == CHANNEL
    assert stored["webhook_id"] == 900
    assert stored["token"] == "tok"
    assert asyncio.run(cog._stored_log_webhook(GUILD, CHANNEL))["webhook_id"] == 900


def test_recreating_a_webhook_replaces_the_document(monkeypatch):
    pool = _use(monkeypatch, FakePool())
    cog = _cog()

    asyncio.run(cog._store_log_webhook(GUILD, CHANNEL, _webhook(900, "old")))
    asyncio.run(cog._store_log_webhook(GUILD, CHANNEL, _webhook(901, "new")))

    assert len(pool.collection.documents) == 1
    assert pool.collection.documents[f"{GUILD}_{CHANNEL}"]["webhook_id"] == 901


def test_a_legacy_document_is_read_and_replaced_in_place(monkeypatch):
    pool = _use(
        monkeypatch,
        FakePool({
            f"{GUILD}_{CHANNEL}": {
                "_id": f"{GUILD}_{CHANNEL}",
                "guild_id": GUILD,
                "channel_id": CHANNEL,
                "webhook_id": 5,
                "token": "legacy",
            }
        }),
    )
    cog = _cog()

    assert asyncio.run(cog._stored_log_webhook(GUILD, CHANNEL))["token"] == "legacy"

    asyncio.run(cog._store_log_webhook(GUILD, CHANNEL, _webhook(6, "fresh")))

    assert len(pool.collection.documents) == 1
    assert pool.collection.documents[f"{GUILD}_{CHANNEL}"]["token"] == "fresh"


def test_forgetting_a_webhook_leaves_other_channels_alone(monkeypatch):
    pool = _use(monkeypatch, FakePool())
    cog = _cog()
    asyncio.run(cog._store_log_webhook(GUILD, CHANNEL, _webhook()))
    asyncio.run(cog._store_log_webhook(GUILD, 23, _webhook()))

    asyncio.run(cog._forget_log_webhook(GUILD, CHANNEL))

    assert list(pool.collection.documents) == [f"{GUILD}_23"]
    assert asyncio.run(cog._stored_log_webhook(GUILD, CHANNEL)) is None


def test_without_a_pool_the_store_is_silent(monkeypatch):
    monkeypatch.setattr(database, "_shared_pool", None, raising=False)
    cog = _cog()

    assert asyncio.run(cog._stored_log_webhook(GUILD, CHANNEL)) is None
    asyncio.run(cog._store_log_webhook(GUILD, CHANNEL, _webhook()))
    asyncio.run(cog._forget_log_webhook(GUILD, CHANNEL))
