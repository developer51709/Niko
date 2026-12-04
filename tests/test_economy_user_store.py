"""The economy account document API.

One document per member, global by user id. These tests pin the shape the
dashboard and leaderboard read: JSON columns arrive as real lists/maps, the
derived ``net_worth`` is stored with the account, and a bounded, ordered page
plus its count come back without loading every account.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import aiosqlite

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from cogs.economy import data as economy_data  # noqa: E402
from database import SQLitePool  # noqa: E402
from database.documents import MongoDocuments  # noqa: E402
from mongo_fake import Collection  # noqa: E402
from webapp import database as webapp_database, runtime  # noqa: E402
from webapp.routes import economy_routes  # noqa: E402

SQLITE_SCHEMA = """
CREATE TABLE economy_users (
    user_id INTEGER PRIMARY KEY,
    balance INTEGER DEFAULT 100,
    bank INTEGER DEFAULT 0,
    net_worth INTEGER DEFAULT 100,
    leaderboard_private INTEGER NOT NULL DEFAULT 0,
    total_earned INTEGER DEFAULT 100,
    total_spent INTEGER DEFAULT 0,
    xp INTEGER DEFAULT 0,
    level INTEGER DEFAULT 0,
    job TEXT DEFAULT 'barista',
    times_worked INTEGER DEFAULT 0,
    bank_tier INTEGER DEFAULT 0,
    last_interest INTEGER DEFAULT 0,
    last_interest_day TEXT,
    daily_streak INTEGER DEFAULT 0,
    last_daily INTEGER DEFAULT 0,
    last_work INTEGER DEFAULT 0,
    last_crime INTEGER DEFAULT 0,
    last_rob INTEGER DEFAULT 0,
    last_heist INTEGER DEFAULT 0,
    last_slots INTEGER DEFAULT 0,
    last_blackjack INTEGER DEFAULT 0,
    last_roulette INTEGER DEFAULT 0,
    last_casino INTEGER DEFAULT 0,
    last_gamble INTEGER DEFAULT 0,
    last_bet INTEGER DEFAULT 0,
    last_race INTEGER DEFAULT 0,
    last_fight INTEGER DEFAULT 0,
    last_duel INTEGER DEFAULT 0,
    inventory TEXT DEFAULT '{}',
    effects TEXT DEFAULT '{}',
    lottery_tickets INTEGER DEFAULT 0,
    lottery_tickets_bought INTEGER DEFAULT 0,
    lottery_wins INTEGER DEFAULT 0,
    transactions TEXT DEFAULT '[]',
    achievements TEXT DEFAULT '[]',
    season_progress TEXT,
    votes INTEGER DEFAULT 0,
    vote_streak INTEGER DEFAULT 0,
    best_vote_streak INTEGER DEFAULT 0,
    last_vote INTEGER DEFAULT 0,
    referral_count INTEGER DEFAULT 0
)
"""


class FakePool:
    db_type = "mongodb"

    def __init__(self, accounts=None):
        self.collections = {"economy_users": Collection(dict(accounts or {}))}

    def documents(self, name):
        return MongoDocuments(name, self.collections.setdefault(name, Collection()))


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
    }
    document.update(overrides)
    return document


def _bot(pool):
    return SimpleNamespace(
        cxn=pool,
        get_guild=lambda _guild_id: None,
        get_user=lambda _user_id: None,
        get_cog=lambda _name: None,
    )


def _on_loop(task):
    return asyncio.run(task)


def test_a_saved_account_round_trips_with_native_json_columns():
    pool = FakePool()
    bot = _bot(pool)
    account = {
        "balance": 250,
        "bank": 50,
        "inventory": {"apple": 2},
        "effects": {"lucky": 1},
        "achievements": ["first_earn"],
        "transactions": [{"kind": "work", "amount": 40}],
        "season_progress": {"xp": 3},
        "level": 4,
        "job": "barista",
    }

    asyncio.run(economy_data._save_user_to_db(bot, 7, account))
    stored = pool.collections["economy_users"].documents[7]

    assert stored["net_worth"] == 300
    assert stored["balance"] == 250 and stored["bank"] == 50
    assert stored["inventory"] == {"apple": 2}
    assert stored["achievements"] == ["first_earn"]
    # Only the undeclared JSON column keeps its text form.
    assert json.loads(stored["season_progress"]) == {"xp": 3}

    loaded = asyncio.run(economy_data._get_user_from_db(bot, 7))
    assert loaded["balance"] == 250
    assert loaded["inventory"] == {"apple": 2}
    assert loaded["effects"] == {"lucky": 1}
    assert loaded["achievements"] == ["first_earn"]
    assert loaded["transactions"] == [{"kind": "work", "amount": 40}]
    assert loaded["season_progress"] == {"xp": 3}


def test_a_missing_account_reads_as_none():
    assert asyncio.run(economy_data._get_user_from_db(_bot(FakePool()), 404)) is None


def test_the_leaderboard_page_is_ordered_bounded_and_counted():
    accounts = {
        1: _account(1, 100, 0),
        2: _account(2, 500, 100),
        3: _account(3, 400, 200),
    }
    bot = _bot(FakePool(accounts))

    with patch.object(runtime, "_discord_bot", bot), patch.object(
        runtime, "run_on_bot_loop", side_effect=_on_loop
    ):
        rows, total = webapp_database.get_runtime_leaderboard_page(0, 2)
        second, _ = webapp_database.get_runtime_leaderboard_page(2, 2)

    assert total == 3
    assert [row["user_id"] for row in rows] == ["2", "3"]
    assert [row["net_worth"] for row in rows] == [600, 600]
    assert [row["user_id"] for row in second] == ["1"]


def test_the_global_rank_counts_only_higher_net_worths():
    accounts = {
        1: _account(1, 100, 0),
        2: _account(2, 500, 100),
        3: _account(3, 400, 200),
    }
    bot = _bot(FakePool(accounts))

    with patch.object(economy_routes, "_discord_bot", bot), patch.object(
        economy_routes, "run_on_bot_loop", side_effect=_on_loop
    ):
        assert economy_routes._global_rank(600) == 1
        assert economy_routes._global_rank(100) == 3
        assert economy_routes._account_count() == 3


def test_the_dashboard_rows_keep_their_shape():
    accounts = {2: _account(2, 500, 100, achievements=["first"])}
    bot = _bot(FakePool(accounts))

    with patch.object(runtime, "_discord_bot", bot), patch.object(
        runtime, "run_on_bot_loop", side_effect=_on_loop
    ):
        rows = webapp_database.get_runtime_economy_rows()

    assert rows == [{
        "user_id": "2",
        "balance": 500,
        "bank": 100,
        "net_worth": 600,
        "leaderboard_private": False,
        "level": 1,
        "job": "barista",
        "daily_streak": 0,
        # The dashboard shape counts unlocked badges, it does not list them.
        "achievements": 1,
        "total_earned": 500,
    }]


def test_the_sqlite_table_round_trips_its_json_columns():
    async def scenario():
        connection = await aiosqlite.connect(":memory:")
        try:
            pool = SQLitePool(connection)
            await pool.execute(SQLITE_SCHEMA)
            bot = _bot(pool)
            await economy_data._save_user_to_db(bot, 7, {
                "balance": 250,
                "bank": 50,
                "inventory": {"apple": 2},
                "achievements": ["first_earn"],
                "transactions": [{"kind": "work", "amount": 40}],
            })
            raw = await pool.fetchrow(
                "SELECT net_worth, inventory, achievements, transactions "
                "FROM economy_users WHERE user_id = $1",
                7,
            )
            return raw, await economy_data._get_user_from_db(bot, 7)
        finally:
            await connection.close()

    raw, loaded = asyncio.run(scenario())
    assert raw["net_worth"] == 300
    assert json.loads(raw["inventory"]) == {"apple": 2}
    assert json.loads(raw["achievements"]) == ["first_earn"]
    assert json.loads(raw["transactions"]) == [{"kind": "work", "amount": 40}]
    assert loaded["inventory"] == {"apple": 2}
    assert loaded["achievements"] == ["first_earn"]
    assert loaded["transactions"] == [{"kind": "work", "amount": 40}]
