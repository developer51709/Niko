"""The announcement opt-in and persistent panel stores on the document API.

``notification_channels`` is one row per guild, so saving a new channel moves
that guild's row rather than adding a second one. Both panel tables are one row
per channel in a guild: re-running the command must replace the stored message
id instead of stacking a second panel, and the refresh loop has to find the
stored panels through the document store.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import aiosqlite

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from cogs.staff.panels import status as status_module  # noqa: E402
from database import SQLitePool  # noqa: E402
from database.documents import MongoDocuments  # noqa: E402
from mongo_fake import Collection  # noqa: E402
from utils import broadcast  # noqa: E402

OPT_IN_SCHEMA = """
CREATE TABLE notification_channels (
    guild_id   INTEGER PRIMARY KEY,
    channel_id INTEGER NOT NULL,
    updated_at TEXT
);
"""

PANELS_SCHEMA = """
CREATE TABLE persistent_status_panels (
    channel_id INTEGER NOT NULL,
    guild_id   INTEGER NOT NULL,
    message_id INTEGER NOT NULL,
    created_at TEXT DEFAULT (datetime('now')),
    PRIMARY KEY (channel_id, guild_id)
);
CREATE TABLE persistent_rules_panels (
    channel_id INTEGER NOT NULL,
    guild_id   INTEGER NOT NULL,
    message_id INTEGER NOT NULL,
    created_at TEXT DEFAULT (datetime('now')),
    PRIMARY KEY (channel_id, guild_id)
);
"""


class FakePool:
    db_type = "mongodb"

    def __init__(self):
        self.collections = {}

    def documents(self, name):
        return MongoDocuments(name, self.collections.setdefault(name, Collection()))


def test_the_opt_in_is_one_row_per_guild_and_refreshes_updated_at():
    pool = FakePool()
    store = pool.documents("notification_channels")

    asyncio.run(store.update(
        {"guild_id": 10},
        {"$set": {"channel_id": 100, "updated_at": "2026-01-01 00:00:00"}},
        upsert=True,
    ))
    asyncio.run(store.update(
        {"guild_id": 10},
        {"$set": {"channel_id": 101, "updated_at": "2026-01-02 00:00:00"}},
        upsert=True,
    ))

    stored = asyncio.run(store.read_one({"guild_id": 10}))
    assert stored["channel_id"] == 101
    assert stored["updated_at"] == "2026-01-02 00:00:00"
    assert asyncio.run(store.count()) == 1


def test_a_stale_opt_in_is_removed_by_its_guild():
    pool = FakePool()
    store = pool.documents("notification_channels")
    asyncio.run(store.write({"guild_id": 10, "channel_id": 100}))
    asyncio.run(store.write({"guild_id": 20, "channel_id": 200}))

    asyncio.run(broadcast._forget_stale_channel(pool, 10, 100))

    assert asyncio.run(store.read_one({"guild_id": 10})) is None
    assert asyncio.run(store.read_one({"guild_id": 20}))["channel_id"] == 200


def test_re_running_a_panel_replaces_the_channel_row():
    pool = FakePool()
    panels = pool.documents("persistent_status_panels")

    asyncio.run(panels.write({
        "channel_id": 100, "guild_id": 10, "message_id": 1,
        "created_at": "2026-01-01 00:00:00",
    }))
    # A re-run deletes the old row and writes the fresh message id.
    asyncio.run(panels.delete({"channel_id": 100, "guild_id": 10}))
    asyncio.run(panels.write({
        "channel_id": 100, "guild_id": 10, "message_id": 2,
        "created_at": "2026-01-02 00:00:00",
    }))
    # The same channel id in another guild is a different panel.
    asyncio.run(panels.write({
        "channel_id": 100, "guild_id": 20, "message_id": 3,
        "created_at": "2026-01-02 00:00:00",
    }))

    rows = asyncio.run(panels.read())
    assert len(rows) == 2
    mine = asyncio.run(panels.read_one({"channel_id": 100, "guild_id": 10}))
    assert mine["message_id"] == 2


def test_the_refresh_loop_edits_every_stored_panel():
    pool = FakePool()
    panels = pool.documents("persistent_status_panels")
    asyncio.run(panels.write({
        "channel_id": 100, "guild_id": 10, "message_id": 1,
        "created_at": "2026-01-01 00:00:00",
    }))
    asyncio.run(panels.write({
        "channel_id": 200, "guild_id": 10, "message_id": 2,
        "created_at": "2026-01-01 00:00:00",
    }))

    edits: list[int] = []

    class _Message:
        def __init__(self, message_id):
            self.message_id = message_id

        async def edit(self, *, view):
            edits.append(self.message_id)

    class _Channel:
        def get_partial_message(self, message_id):
            return _Message(message_id)

    class _Bot:
        def __init__(self):
            self.cxn = pool

        async def wait_until_ready(self):
            return None

        def is_closed(self):
            # One tick is enough: the loop exits once an edit was recorded.
            return bool(edits)

        def get_channel(self, channel_id):
            return _Channel() if channel_id in (100, 200) else None

    interval = status_module.STATUS_PANEL_INTERVAL
    lead = status_module.STATUS_PANEL_PREFETCH_LEAD
    collect = status_module._collect_status
    build = status_module._build_status_panel

    async def fake_collect(bot):
        return {}

    status_module.STATUS_PANEL_INTERVAL = 0
    status_module.STATUS_PANEL_PREFETCH_LEAD = 0
    status_module._collect_status = fake_collect
    status_module._build_status_panel = lambda bot, status: None
    try:
        asyncio.run(asyncio.wait_for(status_module._status_refresh_loop(_Bot()), 2))
    finally:
        status_module.STATUS_PANEL_INTERVAL = interval
        status_module.STATUS_PANEL_PREFETCH_LEAD = lead
        status_module._collect_status = collect
        status_module._build_status_panel = build

    assert edits == [1, 2]


def test_the_sqlite_tables_round_trip():
    async def scenario():
        connection = await aiosqlite.connect(":memory:")
        try:
            await connection.executescript(OPT_IN_SCHEMA + PANELS_SCHEMA)
            pool = SQLitePool(connection)
            opt_in = pool.documents("notification_channels")
            panels = pool.documents("persistent_status_panels")

            await opt_in.update(
                {"guild_id": 10},
                {"$set": {"channel_id": 100, "updated_at": "2026-01-01 00:00:00"}},
                upsert=True,
            )
            await opt_in.update(
                {"guild_id": 10},
                {"$set": {"channel_id": 101, "updated_at": "2026-01-02 00:00:00"}},
                upsert=True,
            )
            await panels.write({
                "channel_id": 100, "guild_id": 10, "message_id": 1,
                "created_at": "2026-01-01 00:00:00",
            })
            await panels.write({
                "channel_id": 100, "guild_id": 10, "message_id": 2,
                "created_at": "2026-01-02 00:00:00",
            })

            stored_opt_in = await opt_in.read_one({"guild_id": 10})
            stored_panels = await panels.read()
            removed = await opt_in.delete({"guild_id": 10, "channel_id": 101})
            return stored_opt_in, stored_panels, removed
        finally:
            await connection.close()

    stored_opt_in, stored_panels, removed = asyncio.run(scenario())

    assert stored_opt_in["channel_id"] == 101
    assert stored_opt_in["updated_at"] == "2026-01-02 00:00:00"
    assert len(stored_panels) == 1
    assert stored_panels[0]["message_id"] == 2
    assert removed == 1
