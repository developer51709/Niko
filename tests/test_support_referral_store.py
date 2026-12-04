"""The support referral ledger on the document API.

One claim per member, ever: the first link that brings a member in keeps the
credit, a failed payout removes the claim, and a later click can neither pay
twice nor steal the credit. The standing counts and orders what the dashboard
card shows.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import aiosqlite
import discord

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from cogs.economy.referrals import REFERRAL_REWARD  # noqa: E402
from cogs.staff import support_referrals  # noqa: E402
from database import SQLitePool  # noqa: E402
from database.documents import MongoDocuments  # noqa: E402
from mongo_fake import Collection  # noqa: E402

SUPPORT_GUILD = support_referrals.SUPPORT_GUILD

SQLITE_SCHEMA = """
CREATE TABLE support_referral_joins (
    member_id   INTEGER PRIMARY KEY,
    referrer_id INTEGER NOT NULL,
    joined_at   INTEGER DEFAULT 0,
    reward      INTEGER DEFAULT 0
)
"""


class FakePool:
    db_type = "mongodb"

    def __init__(self):
        self.collections = {}

    def documents(self, name):
        return MongoDocuments(name, self.collections.setdefault(name, Collection()))


class FakeGuild:
    def __init__(self):
        self.id = SUPPORT_GUILD
        self.members = {}

    def get_member(self, user_id):
        return self.members.get(int(user_id))

    async def fetch_member(self, user_id):
        member = self.members.get(int(user_id))
        if member is None:
            raise discord.NotFound(
                SimpleNamespace(status=404, reason="Not Found"),
                {"code": 10007, "message": "Unknown Member"},
            )
        return member


class FakeBot:
    def __init__(self, pool, guild=None):
        self.cxn = pool
        self._guild = guild or FakeGuild()
        self.http = SimpleNamespace(request=mock.AsyncMock(return_value=None))

    def get_guild(self, guild_id):
        return self._guild if int(guild_id) == SUPPORT_GUILD else None


def _pool_documents(pool, name="support_referral_joins"):
    return pool.documents(name)


def test_a_join_claims_then_records_the_paid_reward(monkeypatch):
    pool = FakePool()
    bot = FakeBot(pool)
    pay = mock.AsyncMock(return_value={"reward": REFERRAL_REWARD})
    monkeypatch.setattr("cogs.economy.referrals.pay_referral", pay)

    result = asyncio.run(support_referrals.join_with_referral(bot, 500, 100, "token"))
    claim = asyncio.run(_pool_documents(pool).read_one({"member_id": 500}))

    assert result["status"] == "joined" and result["credited"] is True
    assert claim["referrer_id"] == 100 and claim["reward"] == REFERRAL_REWARD
    assert isinstance(claim["joined_at"], int) and claim["joined_at"] > 0
    pay.assert_awaited_once()


def test_a_second_click_neither_pays_nor_moves_the_credit(monkeypatch):
    pool = FakePool()
    bot = FakeBot(pool)
    pay = mock.AsyncMock(return_value={"reward": REFERRAL_REWARD})
    monkeypatch.setattr("cogs.economy.referrals.pay_referral", pay)

    asyncio.run(support_referrals.join_with_referral(bot, 500, 100, "token"))
    again = asyncio.run(support_referrals.join_with_referral(bot, 500, 777, "token"))
    claim = asyncio.run(_pool_documents(pool).read_one({"member_id": 500}))

    assert again == {"status": "joined"}
    assert claim["referrer_id"] == 100
    assert claim["reward"] == REFERRAL_REWARD
    assert pay.await_count == 1


def test_a_failed_payout_removes_the_claim(monkeypatch):
    pool = FakePool()
    bot = FakeBot(pool)
    monkeypatch.setattr(
        "cogs.economy.referrals.pay_referral", mock.AsyncMock(return_value=None)
    )

    result = asyncio.run(support_referrals.join_with_referral(bot, 500, 100, "token"))

    assert result["status"] == "joined" and "credited" not in result
    assert asyncio.run(_pool_documents(pool).read()) == []


def test_a_refused_add_never_writes_a_claim(monkeypatch):
    pool = FakePool()
    bot = FakeBot(pool)
    bot.http.request.side_effect = discord.Forbidden(
        SimpleNamespace(status=403, reason="Forbidden"),
        {"code": 50001, "message": "Missing Access"},
    )
    pay = mock.AsyncMock(return_value={"reward": REFERRAL_REWARD})
    monkeypatch.setattr("cogs.economy.referrals.pay_referral", pay)

    result = asyncio.run(support_referrals.join_with_referral(bot, 500, 100, "token"))

    assert result == {"status": "not_added"}
    assert asyncio.run(_pool_documents(pool).read()) == []
    pay.assert_not_awaited()


def test_the_standing_counts_and_orders_only_that_referrers_joins():
    pool = FakePool()
    store = _pool_documents(pool)
    for member_id, joined_at in ((1, 100), (2, 300), (3, 200), (4, 50), (5, 400), (6, 250)):
        asyncio.run(store.write({
            "member_id": member_id,
            "referrer_id": 900,
            "joined_at": joined_at,
            "reward": REFERRAL_REWARD,
        }))
    asyncio.run(store.write({
        "member_id": 7, "referrer_id": 901, "joined_at": 500, "reward": REFERRAL_REWARD,
    }))

    standing = asyncio.run(support_referrals.referral_standing(FakeBot(pool), 900))

    assert standing["invited"] == 6
    assert standing["coins"] == REFERRAL_REWARD * 6
    assert [entry["member_id"] for entry in standing["recent"]] == ["5", "2", "6", "3", "1"]
    assert standing["recent"][0] == {
        "member_id": "5", "joined_at": 400, "reward": REFERRAL_REWARD,
    }


def test_the_standing_is_empty_without_a_database():
    assert asyncio.run(support_referrals.referral_standing(SimpleNamespace(cxn=None), 900)) == {
        "invited": 0, "coins": 0, "recent": [],
    }


def test_the_sqlite_table_serves_the_same_claim(monkeypatch):
    async def scenario():
        connection = await aiosqlite.connect(":memory:")
        try:
            pool = SQLitePool(connection)
            await pool.execute(SQLITE_SCHEMA)
            bot = FakeBot(pool)
            first = await support_referrals.join_with_referral(bot, 500, 100, "token")
            second = await support_referrals.join_with_referral(bot, 500, 777, "token")
            row = await pool.fetchrow(
                "SELECT referrer_id, joined_at, reward FROM support_referral_joins "
                "WHERE member_id = $1",
                500,
            )
            standing = await support_referrals.referral_standing(bot, 100)
            return first, second, row, standing
        finally:
            await connection.close()

    monkeypatch.setattr(
        "cogs.economy.referrals.pay_referral",
        mock.AsyncMock(return_value={"reward": REFERRAL_REWARD}),
    )

    first, second, row, standing = asyncio.run(scenario())
    assert first["credited"] is True
    assert second == {"status": "joined"}
    assert row["referrer_id"] == 100
    assert row["reward"] == REFERRAL_REWARD
    assert standing["invited"] == 1
    assert standing["coins"] == REFERRAL_REWARD
