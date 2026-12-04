"""The dashboard's leveling reads on the document API.

The live-bot paths used to carry two implementations: a hand-rolled Mongo
reader and a SQL one through the translation layer. Both now read the
``levels`` collection through ``documents("levels")`` — one path for either
backend — while a web-only process keeps its direct SQLite and JSON fallbacks.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from database.documents import MongoDocuments  # noqa: E402
from mongo_fake import Collection  # noqa: E402
from webapp import database  # noqa: E402
from webapp.routes import developer_routes  # noqa: E402

ROWS = {
    "555_1": {"_id": "555_1", "guild_id": 555, "user_id": 1, "xp": 10, "level": 1},
    "555_2": {"_id": "555_2", "guild_id": 555, "user_id": 2, "xp": 90, "level": 2},
    "555_3": {"_id": "555_3", "guild_id": 555, "user_id": 3, "xp": 40, "level": 2},
    "777_4": {"_id": "777_4", "guild_id": 777, "user_id": 4, "xp": 999, "level": 9},
}


class FakePool:
    db_type = "mongodb"

    def __init__(self, documents=None):
        self.collection = Collection(documents)

    def documents(self, name):
        assert name == "levels", name
        return MongoDocuments(name, self.collection)


def _bot(pool):
    return SimpleNamespace(cxn=pool, get_guild=lambda guild_id: None)


def test_guild_page_reads_rank_order_in_pages():
    bot = _bot(FakePool(dict(ROWS)))
    with patch("webapp.runtime._discord_bot", bot), patch(
        "webapp.runtime.run_on_bot_loop", side_effect=lambda task: asyncio.run(task)
    ):
        first, total = database.get_runtime_guild_level_page("555", offset=0, limit=2)
        second, again = database.get_runtime_guild_level_page("555", offset=1, limit=1)

    assert total == again == 3
    # Level first, then XP, as `/leveling rank` counts positions.
    assert first == [
        {"user_id": "2", "xp": 90, "level": 2},
        {"user_id": "3", "xp": 40, "level": 2},
    ]
    assert second == [{"user_id": "3", "xp": 40, "level": 2}]


def test_top_members_read_is_ordered_and_capped():
    bot = _bot(FakePool(dict(ROWS)))
    with patch("webapp.runtime._discord_bot", bot), patch(
        "webapp.runtime.run_on_bot_loop", side_effect=lambda task: asyncio.run(task)
    ):
        rows = database._get_levels("555")

    assert [row["user_id"] for row in rows] == ["2", "3", "1"]


def test_a_missing_page_still_reports_the_guild_total():
    bot = _bot(FakePool(dict(ROWS)))
    with patch("webapp.runtime._discord_bot", bot), patch(
        "webapp.runtime.run_on_bot_loop", side_effect=lambda task: asyncio.run(task)
    ):
        rows, total = database.get_runtime_guild_level_page("555", offset=10, limit=5)

    assert rows == []
    assert total == 3


def test_an_unreadable_pool_reports_unavailable():
    class Broken:
        db_type = "mongodb"

        def documents(self, name):
            raise RuntimeError("database down")

    bot = _bot(Broken())
    with patch("webapp.runtime._discord_bot", bot), patch(
        "webapp.runtime.run_on_bot_loop", side_effect=lambda task: asyncio.run(task)
    ):
        assert database.get_runtime_guild_level_page("555", offset=0, limit=5) is None


def test_the_developer_endpoint_reads_one_member_level():
    bot = _bot(FakePool(dict(ROWS)))
    with patch.object(developer_routes, "_discord_bot", bot), patch.object(
        developer_routes, "run_on_bot_loop", side_effect=lambda task: asyncio.run(task)
    ):
        assert developer_routes._read_level("555", "2") == {"xp": 90, "level": 2}
        assert developer_routes._read_level("555", "99") is None
