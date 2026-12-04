"""The dashboard's economy reads on the document API.

The live-bot paths used to be SQL through the translation layer (plus a direct
sqlite3 branch for a web-only process). They now read ``economy_users`` and
``economy_lottery`` through ``documents(...)``; the SQLite branches stay for the
process that has no bot pool.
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
from webapp import database, runtime  # noqa: E402
from webapp.routes import economy_routes  # noqa: E402


def _account(user_id, balance, bank, **overrides):
    document = {
        "_id": user_id,
        "user_id": user_id,
        "balance": balance,
        "bank": bank,
        "net_worth": balance + bank,
        "leaderboard_private": 0,
        "level": 1,
        "job": "barista",
        "daily_streak": 0,
        "achievements": [],
        "total_earned": balance,
        "lottery_tickets": 0,
    }
    document.update(overrides)
    return document


ACCOUNTS = {
    1: _account(1, 100, 0),
    2: _account(2, 500, 100, achievements=["first"]),
    3: _account(3, 400, 200),
}


class FakePool:
    db_type = "mongodb"

    def __init__(self, collections=None):
        self.collections = {
            name: Collection(documents)
            for name, documents in (collections or {}).items()
        }

    def documents(self, name):
        return MongoDocuments(name, self.collections.setdefault(name, Collection()))


def _bot(pool):
    return SimpleNamespace(
        cxn=pool,
        get_guild=lambda _guild_id: None,
        get_user=lambda _user_id: None,
        get_cog=lambda _name: None,
    )


def _on_loop(task):
    return asyncio.run(task)


def test_the_global_leaderboard_reads_a_page_in_net_worth_order():
    bot = _bot(FakePool({"economy_users": dict(ACCOUNTS)}))
    with patch.object(runtime, "_discord_bot", bot), patch.object(
        runtime, "run_on_bot_loop", side_effect=_on_loop
    ):
        first, total = database.get_runtime_leaderboard_page(0, 2)
        second, again = database.get_runtime_leaderboard_page(1, 1)

    assert total == again == 3
    # net_worth descending, user_id ascending on the tie.
    assert [row["user_id"] for row in first] == ["2", "3"]
    # The board reads only the columns it prints, so the fields it does not
    # project normalise to their defaults, exactly as the old SELECT did.
    assert second == [
        {"user_id": "3", "balance": 400, "bank": 200, "net_worth": 600,
         "leaderboard_private": False, "level": 0, "job": "barista",
         "daily_streak": 0, "achievements": 0, "total_earned": 0}
    ]


def test_economy_rows_keep_the_dashboard_shape():
    bot = _bot(FakePool({"economy_users": dict(ACCOUNTS)}))
    with patch.object(runtime, "_discord_bot", bot), patch.object(
        runtime, "run_on_bot_loop", side_effect=_on_loop
    ):
        rows = database.get_runtime_economy_rows()

    assert [row["user_id"] for row in rows] == ["1", "2", "3"]
    assert rows[1]["net_worth"] == 600
    # achievements stay a list on the document and are reported as a count.
    assert rows[1]["achievements"] == 1


def test_a_member_account_is_read_through_documents():
    bot = _bot(FakePool({"economy_users": dict(ACCOUNTS)}))
    with patch.object(economy_routes, "_discord_bot", bot), patch.object(
        economy_routes, "run_on_bot_loop", side_effect=_on_loop
    ):
        account = economy_routes._read_account("2")
        missing = economy_routes._read_account("99")

    assert account["balance"] == 500
    assert missing is None


def test_the_lottery_counts_entrants_and_their_tickets():
    pool = FakePool(
        {
            "economy_users": {
                1: _account(1, 10, 0, lottery_tickets=3),
                2: _account(2, 20, 0, lottery_tickets=0),
                3: _account(3, 30, 0, lottery_tickets=2),
            },
            "economy_lottery": {
                1: {
                    "_id": 1,
                    "id": 1,
                    "pot": 5000,
                    "next_draw": 123,
                    "last_winner": None,
                    "last_pot": 0,
                }
            },
        }
    )
    bot = _bot(pool)
    with patch.object(economy_routes, "_discord_bot", bot), patch.object(
        economy_routes, "run_on_bot_loop", side_effect=_on_loop
    ):
        state = economy_routes._lottery_state()

    assert state["pot"] == 5000
    assert state["next_draw"] == 123
    assert state["participants"] == 2
    assert state["tickets"] == 5
