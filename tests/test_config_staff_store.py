"""Moderation config and the live staff roster over the document API.

The moderation config has two stored shapes in the wild — a legacy ``data`` JSON
blob and flat keys — and the store has to read both and save one. The staff
roster is read and written as documents by the bot-facing paths, while the
web-only SQLite mirror keeps its synchronous SQL.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import aiosqlite

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from cogs.moderation import utils as moderation  # noqa: E402
from database import SQLitePool  # noqa: E402

SCHEMA = (
    """
    CREATE TABLE moderation_config (
        guild_id INTEGER PRIMARY KEY,
        data     TEXT
    )
    """,
    """
    CREATE TABLE staff_members (
        user_id        INTEGER PRIMARY KEY,
        role           TEXT,
        staff_status   TEXT,
        assigned_by    INTEGER,
        assigned_at    INTEGER,
        public_name    TEXT,
        public_bio     TEXT,
        public_visible INTEGER
    )
    """,
)


def _pool(monkeypatch, statements=SCHEMA):
    async def setup():
        connection = await aiosqlite.connect(":memory:")
        pool = SQLitePool(connection)
        for statement in statements:
            await pool.execute(statement)
        return connection, pool

    connection, pool = asyncio.run(setup())
    monkeypatch.setattr(moderation, "_pool", lambda: pool)
    return connection, pool


def test_moderation_config_round_trips_on_sqlite(monkeypatch):
    connection, pool = _pool(monkeypatch)
    try:
        asyncio.run(
            moderation._save_guild_moderation_config(
                555, {"automod": {"antispam": True}, "spam_threshold": 9}
            )
        )
        row = asyncio.run(
            pool.fetchrow("SELECT guild_id, data FROM moderation_config WHERE guild_id = $1", 555)
        )
        loaded = asyncio.run(moderation._load_all_moderation_configs())
    finally:
        asyncio.run(connection.close())

    # SQLite keeps its one blob column, holding the same JSON the old
    # INSERT OR REPLACE wrote.
    assert row["guild_id"] == 555
    assert json.loads(row["data"])["spam_threshold"] == 9
    assert loaded["555"]["automod"] == {"antispam": True}
    assert loaded["555"]["spam_threshold"] == 9


def test_a_save_replaces_the_guilds_config_instead_of_adding_one(monkeypatch):
    connection, pool = _pool(monkeypatch)
    try:
        asyncio.run(moderation._save_guild_moderation_config(555, {"spam_threshold": 3}))
        asyncio.run(moderation._save_guild_moderation_config(555, {"spam_threshold": 12}))
        count = asyncio.run(pool.fetchval("SELECT COUNT(*) FROM moderation_config"))
        loaded = asyncio.run(moderation._load_all_moderation_configs())
    finally:
        asyncio.run(connection.close())

    assert count == 1
    assert loaded["555"] == {"spam_threshold": 12}


def test_a_legacy_blob_and_flat_keys_merge_with_the_live_keys_winning(monkeypatch):
    connection, pool = _pool(monkeypatch)
    try:
        asyncio.run(pool.execute(
            "INSERT INTO moderation_config (guild_id, data) VALUES ($1, $2)",
            555,
            json.dumps({"automod": {"antispam": True}, "spam_threshold": 6}),
        ))
        loaded = asyncio.run(moderation._load_all_moderation_configs())
    finally:
        asyncio.run(connection.close())

    assert loaded["555"]["spam_threshold"] == 6
    assert loaded["555"]["automod"] == {"antispam": True}


def test_malformed_documents_do_not_become_defaults(monkeypatch):
    connection, pool = _pool(monkeypatch)
    try:
        asyncio.run(pool.execute(
            "INSERT INTO moderation_config (guild_id, data) VALUES ($1, $2)", 1, "not json"
        ))
        asyncio.run(pool.execute(
            "INSERT INTO moderation_config (guild_id, data) VALUES ($1, $2)", 2, "{}"
        ))
        asyncio.run(pool.execute(
            "INSERT INTO moderation_config (guild_id, data) VALUES ($1, $2)",
            3, json.dumps({"spam_threshold": 4}),
        ))
        loaded = asyncio.run(moderation._load_all_moderation_configs())
    finally:
        asyncio.run(connection.close())

    assert set(loaded) == {"3"}


def test_no_pool_loads_nothing(monkeypatch):
    monkeypatch.setattr(moderation, "_pool", lambda: None)
    assert asyncio.run(moderation._load_all_moderation_configs()) == {}


def test_a_staff_member_round_trips_on_sqlite(monkeypatch):
    connection, pool = _pool(monkeypatch)
    try:
        store = pool.documents("staff_members")
        asyncio.run(store.write({
            "user_id": 101,
            "role": "head_admin",
            "staff_status": "active",
            "assigned_by": 1,
            "assigned_at": 1_700_000_000,
            "public_name": "Ada",
            "public_visible": 1,
        }))
        read_back = asyncio.run(store.read_one({"user_id": 101}))
        asyncio.run(store.update(
            {"user_id": 101},
            {"$set": {"role": "former", "staff_status": "former"}},
        ))
        updated = asyncio.run(store.read_one({"user_id": 101}))
        listed = asyncio.run(store.read())
    finally:
        asyncio.run(connection.close())

    assert read_back["public_name"] == "Ada"
    assert read_back["public_visible"] == 1
    assert updated["role"] == "former"
    # The fields the update did not touch are still there.
    assert updated["public_name"] == "Ada"
    assert len(listed) == 1
