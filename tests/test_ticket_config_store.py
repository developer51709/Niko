"""The ticket config store on the document API.

One document per guild, with the panel settings and the open-ticket list in it.
The three list columns are JSON columns, so both backends hand them back as
lists and documents whose lists were stored as JSON text still load.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import aiosqlite
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import database  # noqa: E402
from database import SQLitePool  # noqa: E402
from database.documents import MongoDocuments  # noqa: E402
from mongo_fake import Collection  # noqa: E402
from utils.tickets import utils as ticket_utils  # noqa: E402
from utils.tickets.config import TicketConfig  # noqa: E402

GUILD = 11

SQLITE_SCHEMA = """
CREATE TABLE ticket_config (
    guild_id          INTEGER PRIMARY KEY,
    panel_title       TEXT,
    panel_description TEXT,
    panel_color       INTEGER,
    panel_image       TEXT,
    panel_categories  TEXT DEFAULT '[]',
    panel_channel_id  INTEGER,
    panel_message_id  INTEGER,
    support_roles     TEXT DEFAULT '[]',
    open_tickets      TEXT DEFAULT '[]',
    auto_transcript   INTEGER DEFAULT 0
)
"""


class FakePool:
    db_type = "mongodb"

    def __init__(self, documents=None):
        self.collection = Collection(documents)

    def documents(self, name):
        assert name == "ticket_config"
        return MongoDocuments(name, self.collection)


@pytest.fixture(autouse=True)
def _clean_cache(monkeypatch):
    monkeypatch.setattr(ticket_utils, "_ticket_configs", {}, raising=False)
    monkeypatch.setattr(ticket_utils, "_cache_loaded", False, raising=False)


def _use(monkeypatch, pool):
    monkeypatch.setattr(database, "_shared_pool", pool, raising=False)
    return pool


def _config(**overrides):
    config = TicketConfig(
        guild_id=GUILD,
        panel_title="Support",
        panel_description="Open a ticket",
        panel_color=0x5865F2,
        panel_categories=["General"],
        support_roles=[7],
        open_tickets=[{"channel_id": 99, "opener_id": 5, "status": "open"}],
        auto_transcript=True,
    )
    for key, value in overrides.items():
        setattr(config, key, value)
    return config


def test_a_config_is_one_document_per_guild(monkeypatch):
    pool = _use(monkeypatch, FakePool())

    assert asyncio.run(ticket_utils._save_config_to_db(GUILD, _config())) is True

    stored = pool.collection.documents[GUILD]
    assert stored["guild_id"] == GUILD
    assert stored["panel_title"] == "Support"
    assert stored["panel_categories"] == ["General"]
    assert stored["support_roles"] == [7]
    assert stored["open_tickets"] == [{"channel_id": 99, "opener_id": 5, "status": "open"}]
    assert stored["auto_transcript"] is True


def test_a_second_save_replaces_the_document_in_place(monkeypatch):
    pool = _use(monkeypatch, FakePool())

    asyncio.run(ticket_utils._save_config_to_db(GUILD, _config()))
    asyncio.run(ticket_utils._save_config_to_db(
        GUILD, _config(panel_title="Help", auto_transcript=False)
    ))

    assert list(pool.collection.documents) == [GUILD]
    assert pool.collection.documents[GUILD]["panel_title"] == "Help"
    assert pool.collection.documents[GUILD]["auto_transcript"] is False


def test_list_columns_stored_as_text_from_the_sql_path_still_load(monkeypatch):
    """Production documents hold these three columns as JSON text."""
    _use(
        monkeypatch,
        FakePool({
            GUILD: {
                "_id": GUILD,
                "guild_id": GUILD,
                "panel_title": "Support",
                "panel_categories": json.dumps(["General", "Billing"]),
                "support_roles": json.dumps([7, 8]),
                "open_tickets": json.dumps([{"channel_id": 99}]),
                "auto_transcript": None,
            }
        }),
    )

    configs = asyncio.run(ticket_utils._load_configs_from_db())

    config = configs[GUILD]
    assert config.panel_categories == ["General", "Billing"]
    assert config.support_roles == [7, 8]
    assert config.open_tickets == [{"channel_id": 99}]
    assert config.auto_transcript is False


def test_the_existence_check_uses_the_document(monkeypatch):
    pool = _use(monkeypatch, FakePool())

    assert asyncio.run(ticket_utils._config_exists_in_db(GUILD)) is False

    asyncio.run(ticket_utils._save_config_to_db(GUILD, _config()))

    assert asyncio.run(ticket_utils._config_exists_in_db(GUILD)) is True
    assert asyncio.run(ticket_utils._config_exists_in_db(GUILD + 1)) is False
    assert len(pool.collection.documents) == 1


def test_the_config_round_trips_on_sqlite(monkeypatch):
    async def scenario():
        connection = await aiosqlite.connect(":memory:")
        try:
            pool = SQLitePool(connection)
            await pool.execute(SQLITE_SCHEMA)
            _use(monkeypatch, pool)

            saved = await ticket_utils._save_config_to_db(GUILD, _config())
            configs = await ticket_utils._load_configs_from_db()
            raw = await pool.fetchrow(
                "SELECT panel_categories, support_roles, open_tickets "
                "FROM ticket_config WHERE guild_id = $1",
                GUILD,
            )
            return saved, configs, raw
        finally:
            await connection.close()

    saved, configs, raw = asyncio.run(scenario())
    assert saved is True
    config = configs[GUILD]
    assert config.panel_title == "Support"
    assert config.panel_categories == ["General"]
    assert config.support_roles == [7]
    assert config.open_tickets == [{"channel_id": 99, "opener_id": 5, "status": "open"}]
    assert config.auto_transcript is True
    # The table keeps its TEXT columns, as the SQL path left them.
    assert json.loads(raw["panel_categories"]) == ["General"]
    assert json.loads(raw["support_roles"]) == [7]
    assert json.loads(raw["open_tickets"]) == [
        {"channel_id": 99, "opener_id": 5, "status": "open"}
    ]
