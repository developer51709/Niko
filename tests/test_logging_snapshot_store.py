"""The revert snapshot store on the document API.

One document per snapshot, keyed on its id: a restore button carries only the
id, so the state a rerun needs has to live beside it. The payload is a JSON
column, which both backends serve back as a dict, and snapshots the old SQL
path wrote as JSON text still load.
"""

from __future__ import annotations

import asyncio
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import aiosqlite
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import database  # noqa: E402
from cogs.logging import revert  # noqa: E402
from database import SQLitePool  # noqa: E402
from database.documents import MongoDocuments  # noqa: E402
from mongo_fake import Collection  # noqa: E402

GUILD = 11

SQLITE_SCHEMA = """
CREATE TABLE logging_snapshots (
    snapshot_id TEXT PRIMARY KEY,
    guild_id    INTEGER NOT NULL,
    kind        TEXT NOT NULL,
    payload     TEXT NOT NULL,
    created_at  TEXT NOT NULL
)
"""


class FakePool:
    db_type = "mongodb"

    def __init__(self, documents=None):
        self.collection = Collection(documents)

    def documents(self, name):
        assert name == "logging_snapshots"
        return MongoDocuments(name, self.collection)


@pytest.fixture(autouse=True)
def _fresh_prune(monkeypatch):
    # Pruning runs at most once an hour in the process, so every test starts
    # with the clock reset rather than inheriting the previous test's prune.
    monkeypatch.setattr(revert, "_last_prune", 0.0)


def _use(monkeypatch, pool):
    monkeypatch.setattr(database, "_shared_pool", pool, raising=False)
    return pool


def _document(snapshot_id, payload, created_at):
    return {
        "_id": snapshot_id,
        "snapshot_id": snapshot_id,
        "guild_id": GUILD,
        "kind": "role",
        "payload": payload,
        "created_at": created_at,
    }


def test_a_snapshot_is_one_document_with_a_nested_payload(monkeypatch):
    pool = _use(monkeypatch, FakePool())

    snapshot_id = asyncio.run(
        revert.save_snapshot(GUILD, "role", {"name": "Moderator", "colour": 7})
    )

    stored = pool.collection.documents[snapshot_id]
    assert stored["snapshot_id"] == snapshot_id
    assert stored["guild_id"] == GUILD
    assert stored["kind"] == "role"
    assert stored["payload"] == {"name": "Moderator", "colour": 7}
    assert asyncio.run(revert.load_snapshot(snapshot_id))["payload"] == {
        "name": "Moderator",
        "colour": 7,
    }


def test_a_legacy_text_payload_still_loads(monkeypatch):
    """The SQL translator stored a JSON column as text in MongoDB."""
    snapshot_id = "a1b2c3d4e5f6"
    _use(
        monkeypatch,
        FakePool({
            snapshot_id: _document(
                snapshot_id,
                json.dumps({"name": "Moderator"}),
                datetime.now(timezone.utc).isoformat(),
            )
        }),
    )

    state = asyncio.run(revert.load_snapshot(snapshot_id))

    assert state["guild_id"] == GUILD
    assert state["payload"] == {"name": "Moderator"}


def test_a_payload_that_is_not_an_object_is_refused(monkeypatch):
    snapshot_id = "a1b2c3d4e5f6"
    _use(
        monkeypatch,
        FakePool({
            snapshot_id: _document(
                snapshot_id, json.dumps(["not", "a", "dict"]),
                datetime.now(timezone.utc).isoformat(),
            )
        }),
    )

    assert asyncio.run(revert.load_snapshot(snapshot_id)) is None


def test_pruning_drops_only_snapshots_past_their_ttl(monkeypatch):
    now = datetime.now(timezone.utc)
    old_id, fresh_id = "0" * 12, "f" * 12
    pool = _use(
        monkeypatch,
        FakePool({
            old_id: _document(
                old_id, {}, (now - revert.SNAPSHOT_TTL - timedelta(hours=1)).isoformat()
            ),
            fresh_id: _document(fresh_id, {}, now.isoformat()),
        }),
    )

    asyncio.run(revert._prune(pool, now))

    assert list(pool.collection.documents) == [fresh_id]


def test_the_same_snapshot_round_trips_on_sqlite(monkeypatch):
    async def scenario():
        connection = await aiosqlite.connect(":memory:")
        try:
            pool = SQLitePool(connection)
            await pool.execute(SQLITE_SCHEMA)
            _use(monkeypatch, pool)

            snapshot_id = await revert.save_snapshot(GUILD, "role", {"name": "Moderator"})
            loaded = await revert.load_snapshot(snapshot_id)
            raw = await pool.fetchrow(
                "SELECT payload FROM logging_snapshots WHERE snapshot_id = $1",
                snapshot_id,
            )
            await revert.drop_snapshot(snapshot_id)
            after_drop = await revert.load_snapshot(snapshot_id)
            return loaded, raw["payload"], after_drop
        finally:
            await connection.close()

    loaded, raw_payload, after_drop = asyncio.run(scenario())
    assert loaded["payload"] == {"name": "Moderator"}
    # The table keeps its single TEXT column, as the SQL path left it.
    assert json.loads(raw_payload) == {"name": "Moderator"}
    assert after_drop is None


def test_sqlite_pruning_drops_the_expired_row(monkeypatch):
    now = datetime.now(timezone.utc)
    old = (now - revert.SNAPSHOT_TTL - timedelta(days=1)).isoformat()

    async def scenario():
        connection = await aiosqlite.connect(":memory:")
        try:
            pool = SQLitePool(connection)
            await pool.execute(SQLITE_SCHEMA)
            await pool.execute(
                "INSERT INTO logging_snapshots "
                "(snapshot_id, guild_id, kind, payload, created_at) "
                "VALUES ($1, $2, $3, $4, $5)",
                "a1b2c3d4e5f6", GUILD, "role", "{}", old,
            )
            _use(monkeypatch, pool)
            await revert._prune(pool, now)
            return await pool.fetch("SELECT snapshot_id FROM logging_snapshots")
        finally:
            await connection.close()

    assert asyncio.run(scenario()) == []
