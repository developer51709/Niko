"""The logging config store on the document API.

One document per guild, keyed on ``guild_id``, with the categories inside the
``data`` JSON column — the shape SQLite's single ``data`` column needs, and now
the shape both backends store. Documents written by the old flat Mongo writer
and by the old SQL import must keep loading.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from cogs.logging import formatters  # noqa: E402
from database.documents import MongoDocuments  # noqa: E402
from mongo_fake import Collection  # noqa: E402

CATEGORY = next(iter(formatters.CATEGORIES))


class FakePool:
    db_type = "mongodb"

    def __init__(self, documents=None):
        self.collection = Collection(documents)

    def documents(self, name):
        assert name == "logging_config"
        return MongoDocuments(name, self.collection)


class BrokenPool:
    db_type = "mongodb"

    def documents(self, name):
        class _Documents:
            async def read(self):
                raise RuntimeError("database unavailable")

        return _Documents()


def _pool(monkeypatch, pool):
    monkeypatch.setattr(formatters, "_pool", lambda: pool)
    return pool


def test_a_saved_config_reads_back(monkeypatch):
    pool = _pool(monkeypatch, FakePool())

    asyncio.run(
        formatters._save_guild_log_config(9, {CATEGORY: 12345, "disabled": [CATEGORY]})
    )

    stored = pool.collection.documents[9]
    assert stored["guild_id"] == 9
    assert stored["data"][CATEGORY] == 12345
    assert stored["data"]["disabled"] == [CATEGORY]
    # The document stores the whole category shape, not just the ones set.
    assert set(formatters.CATEGORIES) <= set(stored["data"])
    loaded = asyncio.run(formatters._load_log_config())
    assert loaded["9"][CATEGORY] == 12345
    assert loaded["9"]["disabled"] == [CATEGORY]


def test_a_flat_legacy_document_still_loads(monkeypatch):
    """The old Mongo writer put the categories beside the key columns."""
    _pool(
        monkeypatch,
        FakePool({9: {"_id": "9", "guild_id": 9, CATEGORY: 4321, "disabled": []}}),
    )

    loaded = asyncio.run(formatters._load_log_config())

    assert loaded["9"][CATEGORY] == 4321


def test_a_text_blob_document_still_loads(monkeypatch):
    """The old SQL import stored the categories as JSON text in ``data``."""
    _pool(
        monkeypatch,
        FakePool({9: {"_id": 9, "guild_id": 9, "data": json.dumps({CATEGORY: 77})}}),
    )

    loaded = asyncio.run(formatters._load_log_config())

    assert loaded["9"][CATEGORY] == 77


def test_a_save_replaces_a_legacy_document_in_place(monkeypatch):
    pool = _pool(
        monkeypatch,
        FakePool({"9": {"_id": "9", "guild_id": 9, CATEGORY: 1, "disabled": []}}),
    )

    asyncio.run(formatters._save_guild_log_config(9, {CATEGORY: 2}))

    assert list(pool.collection.documents) == ["9"]
    stored = pool.collection.documents["9"]
    assert stored["data"][CATEGORY] == 2
    # The flat key is gone: the document now has one shape.
    assert CATEGORY not in stored


def test_a_failed_read_is_visible_to_the_live_cog(monkeypatch):
    _pool(monkeypatch, BrokenPool())

    assert asyncio.run(formatters._load_log_config()) == {}
    with pytest.raises(formatters.LogConfigUnavailable):
        asyncio.run(formatters._load_log_config(raise_on_error=True))


def test_the_same_document_round_trips_on_sqlite(monkeypatch):
    import aiosqlite

    from database import SQLitePool

    async def scenario():
        connection = await aiosqlite.connect(":memory:")
        try:
            pool = SQLitePool(connection)
            await pool.execute(
                "CREATE TABLE logging_config (guild_id INTEGER PRIMARY KEY, data TEXT)"
            )
            _pool(monkeypatch, pool)
            await formatters._save_guild_log_config(9, {CATEGORY: 555, "disabled": []})
            row = await pool.fetchrow(
                "SELECT data FROM logging_config WHERE guild_id = $1", 9
            )
            return json.loads(row["data"]), await formatters._load_log_config()
        finally:
            await connection.close()

    stored, loaded = asyncio.run(scenario())
    assert stored[CATEGORY] == 555
    assert loaded["9"][CATEGORY] == 555
