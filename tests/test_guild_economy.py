"""Per-server custom economy: settings, isolation, premium gating, and expiry.

A premium server's economy must never touch the global tables, and a lapsed
subscription must pause the custom economy without deleting settings or
member progress, so renewing restores everything as it was.
"""

from __future__ import annotations

import asyncio
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from cogs.economy import data as economy_data  # noqa: E402
from database import _convert_query, _make_row, _serialize_args  # noqa: E402
from utils import guild_economy  # noqa: E402

GUILD = 1111
OTHER_GUILD = 2222
USER = 42

USER_COLUMNS = (
    "guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL, "
    "balance INTEGER DEFAULT 100, bank INTEGER DEFAULT 0, net_worth INTEGER DEFAULT 100, "
    "leaderboard_private INTEGER NOT NULL DEFAULT 0, total_earned INTEGER DEFAULT 100, "
    "total_spent INTEGER DEFAULT 0, xp INTEGER DEFAULT 0, level INTEGER DEFAULT 0, "
    "job TEXT DEFAULT 'barista', times_worked INTEGER DEFAULT 0, bank_tier INTEGER DEFAULT 0, "
    "last_interest INTEGER DEFAULT 0, last_interest_day TEXT, daily_streak INTEGER DEFAULT 0, "
    "last_daily INTEGER DEFAULT 0, last_work INTEGER DEFAULT 0, last_crime INTEGER DEFAULT 0, "
    "last_rob INTEGER DEFAULT 0, last_heist INTEGER DEFAULT 0, last_slots INTEGER DEFAULT 0, "
    "last_blackjack INTEGER DEFAULT 0, last_roulette INTEGER DEFAULT 0, "
    "last_casino INTEGER DEFAULT 0, last_gamble INTEGER DEFAULT 0, last_bet INTEGER DEFAULT 0, "
    "last_race INTEGER DEFAULT 0, last_fight INTEGER DEFAULT 0, last_duel INTEGER DEFAULT 0, "
    "inventory TEXT DEFAULT '{}', effects TEXT DEFAULT '{}', "
    "lottery_tickets INTEGER DEFAULT 0, lottery_tickets_bought INTEGER DEFAULT 0, "
    "lottery_wins INTEGER DEFAULT 0, transactions TEXT DEFAULT '[]', "
    "achievements TEXT DEFAULT '[]', season_progress TEXT DEFAULT '{}', "
    "votes INTEGER DEFAULT 0, vote_streak INTEGER DEFAULT 0, "
    "best_vote_streak INTEGER DEFAULT 0, last_vote INTEGER DEFAULT 0, "
    "referral_count INTEGER DEFAULT 0, PRIMARY KEY (guild_id, user_id)"
)

SCHEMA = (
    "CREATE TABLE guild_economy_config ("
    "guild_id INTEGER PRIMARY KEY, enabled INTEGER NOT NULL DEFAULT 0, "
    "currency_name TEXT NOT NULL DEFAULT 'Coins', currency_symbol TEXT NOT NULL DEFAULT '🪙', "
    "starting_balance INTEGER NOT NULL DEFAULT 100, "
    "card_accent TEXT NOT NULL DEFAULT '#c8a882', lottery_channel_id INTEGER, updated_at TEXT)",
    f"CREATE TABLE guild_economy_users ({USER_COLUMNS})",
    "CREATE TABLE guild_economy_lottery ("
    "guild_id INTEGER PRIMARY KEY, pot INTEGER DEFAULT 1000, next_draw INTEGER DEFAULT 0, "
    "last_winner INTEGER, last_pot INTEGER DEFAULT 0)",
    "CREATE TABLE economy_users ("
    "user_id INTEGER PRIMARY KEY, balance INTEGER DEFAULT 100, bank INTEGER DEFAULT 0, "
    "net_worth INTEGER DEFAULT 100, leaderboard_private INTEGER NOT NULL DEFAULT 0, "
    "total_earned INTEGER DEFAULT 100, total_spent INTEGER DEFAULT 0, xp INTEGER DEFAULT 0, "
    "level INTEGER DEFAULT 0, job TEXT DEFAULT 'barista', times_worked INTEGER DEFAULT 0, "
    "bank_tier INTEGER DEFAULT 0, last_interest INTEGER DEFAULT 0, last_interest_day TEXT, "
    "daily_streak INTEGER DEFAULT 0, last_daily INTEGER DEFAULT 0, last_work INTEGER DEFAULT 0, "
    "last_crime INTEGER DEFAULT 0, last_rob INTEGER DEFAULT 0, last_heist INTEGER DEFAULT 0, "
    "last_slots INTEGER DEFAULT 0, last_blackjack INTEGER DEFAULT 0, "
    "last_roulette INTEGER DEFAULT 0, last_casino INTEGER DEFAULT 0, "
    "last_gamble INTEGER DEFAULT 0, last_bet INTEGER DEFAULT 0, last_race INTEGER DEFAULT 0, "
    "last_fight INTEGER DEFAULT 0, last_duel INTEGER DEFAULT 0, inventory TEXT DEFAULT '{}', "
    "effects TEXT DEFAULT '{}', lottery_tickets INTEGER DEFAULT 0, "
    "lottery_tickets_bought INTEGER DEFAULT 0, lottery_wins INTEGER DEFAULT 0, "
    "transactions TEXT DEFAULT '[]', achievements TEXT DEFAULT '[]', "
    "season_progress TEXT DEFAULT '{}', votes INTEGER DEFAULT 0, "
    "vote_streak INTEGER DEFAULT 0, best_vote_streak INTEGER DEFAULT 0, "
    "last_vote INTEGER DEFAULT 0, referral_count INTEGER DEFAULT 0)",
    "CREATE TABLE economy_lottery ("
    "id INTEGER PRIMARY KEY DEFAULT 1, pot INTEGER DEFAULT 1000, next_draw INTEGER DEFAULT 0, "
    "last_winner INTEGER, last_pot INTEGER DEFAULT 0)",
    "CREATE TABLE premium_subscriptions ("
    "guild_id INTEGER PRIMARY KEY, status TEXT NOT NULL DEFAULT 'active', "
    "expires_at TEXT NOT NULL, plan TEXT DEFAULT 'premium_monthly', "
    "price_cents INTEGER DEFAULT 1500, currency TEXT DEFAULT 'USD', "
    "started_at TEXT, source TEXT DEFAULT 'purchase', gifted_by INTEGER, "
    "gifted_by_name TEXT)",
)


class FakePool:
    db_type = "sqlite"

    def __init__(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        for statement in SCHEMA:
            self.db.execute(statement)
        self.db.commit()

    async def execute(self, query, *args):
        self.db.execute(_convert_query(query), _serialize_args(list(args)))
        self.db.commit()

    async def fetch(self, query, *args):
        cursor = self.db.execute(_convert_query(query), _serialize_args(list(args)))
        return [_make_row(cursor, row) for row in cursor.fetchall()]

    async def fetchval(self, query, *args):
        cursor = self.db.execute(_convert_query(query), _serialize_args(list(args)))
        row = cursor.fetchone()
        return None if row is None else row[0]

    def documents(self, name):
        from database.documents import SQLiteDocuments

        return SQLiteDocuments(self, name)

    def set_premium(self, guild_id, *, active):
        expires = "2099-01-01 00:00:00" if active else "2020-01-01 00:00:00"
        self.db.execute(
            "INSERT OR REPLACE INTO premium_subscriptions (guild_id, status, expires_at) "
            "VALUES (?, 'active', ?)",
            (int(guild_id), expires),
        )
        self.db.commit()


def _bot(pool):
    return SimpleNamespace(cxn=pool)


def test_defaults_are_returned_when_nothing_is_saved():
    pool = FakePool()
    settings = asyncio.run(guild_economy.get_settings(pool, GUILD))
    assert settings == guild_economy.DEFAULT_SETTINGS
    assert settings["enabled"] is False


def test_settings_validation_rejects_bad_values():
    for raw in (
        {"currency_name": ""},
        {"currency_name": "x" * 25},
        {"currency_symbol": ""},
        {"currency_symbol": "123456789"},
        {"starting_balance": -1},
        {"starting_balance": "lots"},
        {"card_accent": "gold"},
        {"lottery_channel_id": "abc"},
    ):
        try:
            guild_economy.normalize_settings(raw)
        except ValueError:
            continue
        raise AssertionError(f"expected ValueError for {raw!r}")


def test_settings_round_trip_and_partial_update():
    pool = FakePool()
    cleaned = guild_economy.normalize_settings({
        "enabled": True,
        "currency_name": "  Gems ",
        "currency_symbol": "💎",
        "starting_balance": 250,
        "card_accent": "#A1B2C3",
        "lottery_channel_id": "987654321",
    })
    asyncio.run(guild_economy.save_settings(pool, GUILD, cleaned))
    stored = asyncio.run(guild_economy.get_settings(pool, GUILD))
    assert stored["enabled"] is True
    assert stored["currency_name"] == "Gems"
    assert stored["currency_symbol"] == "💎"
    assert stored["starting_balance"] == 250
    assert stored["card_accent"] == "#a1b2c3"
    assert stored["lottery_channel_id"] == 987654321

    # A partial update keeps the fields it does not mention.
    updated = guild_economy.normalize_settings({"starting_balance": 500}, base=stored)
    assert updated["currency_name"] == "Gems"
    assert updated["starting_balance"] == 500
    assert updated["lottery_channel_id"] == 987654321


def test_custom_economy_needs_both_enabled_and_active_premium():
    pool = FakePool()
    settings = {"enabled": True, "currency_name": "Gems"}
    asyncio.run(guild_economy.save_settings(pool, GUILD, settings))

    # No premium yet: the global economy applies, settings are still stored.
    assert asyncio.run(guild_economy.active_guild_economy(pool, GUILD)) is None
    assert asyncio.run(guild_economy.get_settings(pool, GUILD))["currency_name"] == "Gems"

    pool.set_premium(GUILD, active=True)
    active = asyncio.run(guild_economy.active_guild_economy(pool, GUILD))
    assert active is not None
    assert active["guild_id"] == GUILD
    assert active["settings"]["currency_name"] == "Gems"

    # Disabled on an active premium server: back to the global economy.
    asyncio.run(guild_economy.save_settings(pool, GUILD, {"enabled": False}))
    assert asyncio.run(guild_economy.active_guild_economy(pool, GUILD)) is None


def test_lapsed_premium_keeps_settings_and_progress_for_renewal():
    pool = FakePool()
    pool.set_premium(GUILD, active=True)
    asyncio.run(guild_economy.save_settings(pool, GUILD, {
        "enabled": True, "currency_name": "Gems", "starting_balance": 500,
    }))
    bot = _bot(pool)
    token = guild_economy.ACTIVE_GUILD_ECONOMY.set(
        {"guild_id": GUILD, "settings": asyncio.run(guild_economy.get_settings(pool, GUILD))}
    )
    try:
        account = economy_data._default_guild_user(500)
        account["balance"] = 777
        asyncio.run(economy_data._save_guild_user_to_db(bot, GUILD, USER, account))
    finally:
        guild_economy.ACTIVE_GUILD_ECONOMY.reset(token)

    # Premium lapses: the custom economy is not active, but nothing is lost.
    pool.set_premium(GUILD, active=False)
    assert asyncio.run(guild_economy.active_guild_economy(pool, GUILD)) is None
    assert asyncio.run(guild_economy.get_settings(pool, GUILD))["currency_name"] == "Gems"
    saved = asyncio.run(economy_data._get_guild_user_from_db(bot, GUILD, USER))
    assert saved["balance"] == 777

    # Renewal brings the exact same economy back.
    pool.set_premium(GUILD, active=True)
    active = asyncio.run(guild_economy.active_guild_economy(pool, GUILD))
    assert active["settings"]["starting_balance"] == 500
    assert asyncio.run(economy_data._get_guild_user_from_db(bot, GUILD, USER))["balance"] == 777


def test_server_economies_are_isolated_from_each_other_and_from_global():
    pool = FakePool()
    bot = _bot(pool)

    first = economy_data._default_guild_user(100)
    first["balance"] = 900
    asyncio.run(economy_data._save_guild_user_to_db(bot, GUILD, USER, first))

    second = economy_data._default_guild_user(100)
    second["balance"] = 250
    asyncio.run(economy_data._save_guild_user_to_db(bot, OTHER_GUILD, USER, second))

    global_account = economy_data._default_user()
    global_account["balance"] = 50
    asyncio.run(economy_data._save_user_to_db(bot, USER, global_account))

    assert asyncio.run(economy_data._get_guild_user_from_db(bot, GUILD, USER))["balance"] == 900
    assert asyncio.run(economy_data._get_guild_user_from_db(bot, OTHER_GUILD, USER))["balance"] == 250
    assert asyncio.run(economy_data._get_user_from_db(bot, USER))["balance"] == 50


def test_a_new_server_account_starts_with_the_configured_balance():
    account = economy_data._default_guild_user(750)
    assert account["balance"] == 750
    assert account["total_earned"] == 750
    assert account["net_worth"] == 750


def test_lottery_reads_and_writes_the_active_servers_own_state():
    pool = FakePool()
    bot = _bot(pool)
    token = guild_economy.ACTIVE_GUILD_ECONOMY.set({"guild_id": GUILD, "settings": {}})
    try:
        state = asyncio.run(economy_data._get_lottery_from_db(bot))
        assert state["pot"] == economy_data.LOTTERY_BASE_POT
        state["pot"] = 4321
        state["next_draw"] = 123456
        asyncio.run(economy_data._save_lottery_to_db(bot, state))
    finally:
        guild_economy.ACTIVE_GUILD_ECONOMY.reset(token)

    stored = asyncio.run(pool.documents("guild_economy_lottery").read_one({"guild_id": GUILD}))
    assert stored["pot"] == 4321
    # The global lottery row was not touched.
    assert asyncio.run(pool.documents("economy_lottery").read_one({"id": 1})) is None
    # Another server still sees the default state.
    other = asyncio.run(economy_data._get_lottery_from_db(bot, OTHER_GUILD))
    assert other["pot"] == economy_data.LOTTERY_BASE_POT


def test_custom_currency_wording_in_economy_and_casino_replies():
    from utils.i18n import make_flat_msg

    plain = "You need **50** 🪙, you have **10** 🪙."
    assert guild_economy.apply_custom_currency(plain, "en") == plain

    settings = {"currency_name": "Gems", "currency_symbol": "💎"}
    token = guild_economy.ACTIVE_GUILD_ECONOMY.set({"guild_id": GUILD, "settings": settings})
    try:
        assert guild_economy.apply_custom_currency("You earned 50 coins!", "en") == "You earned 50 Gems!"
        assert guild_economy.apply_custom_currency("Du verdienst 50 Münzen!", "de") == "Du verdienst 50 Gems!"
        assert guild_economy.apply_custom_currency("Ganaste 50 monedas!", "es") == "Ganaste 50 Gems!"
        assert guild_economy.apply_custom_currency("Tu as gagné 50 pièces !", "fr") == "Tu as gagné 50 Gems !"
        assert guild_economy.apply_custom_currency("Вы получили 50 монет!", "ru") == "Вы получили 50 Gems!"
        assert guild_economy.apply_custom_currency("You need **50** 🪙.", "en") == "You need **50** 💎."
        assert guild_economy.apply_custom_currency("Du brauchst **50** 🪙.", "de") == "Du brauchst **50** 💎."

        # Localized economy replies go through the shared helper.
        T = economy_data.locale_t({"en": {"costs": "Costs **{price}** 🪙 — {price} coins"}})
        assert T("en", "costs", price="50") == "Costs **50** 💎 — 50 Gems"

        # Flat casino messages use the same formatting.
        msg = make_flat_msg({"en": {"bet": "Bet **{amount}** 🪙 to win coins"}})
        assert msg(None, "bet", amount="10") == "Bet **10** 💎 to win Gems"

        # A custom symbol with the default name still swaps the glyph only.
        token2 = guild_economy.ACTIVE_GUILD_ECONOMY.set(
            {"guild_id": GUILD, "settings": {"currency_name": "Coins", "currency_symbol": "⭐"}}
        )
        try:
            assert guild_economy.apply_custom_currency("You need **50** 🪙 coins.", "en") == "You need **50** ⭐ coins."
        finally:
            guild_economy.ACTIVE_GUILD_ECONOMY.reset(token2)
    finally:
        guild_economy.ACTIVE_GUILD_ECONOMY.reset(token)


def test_enabled_accepts_text_booleans_and_rejects_other_text():
    assert guild_economy.normalize_settings({"enabled": "false"})["enabled"] is False
    assert guild_economy.normalize_settings({"enabled": "true"})["enabled"] is True
    assert guild_economy.normalize_settings({"enabled": "0"})["enabled"] is False
    try:
        guild_economy.normalize_settings({"enabled": "maybe"})
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError for enabled='maybe'")


def test_interaction_callback_binds_its_own_servers_economy():
    pool = FakePool()
    pool.set_premium(GUILD, active=True)
    asyncio.run(guild_economy.save_settings(pool, GUILD, {"enabled": True, "currency_name": "Gems"}))
    seen = []

    class FakeView:
        cog = SimpleNamespace(bot=_bot(pool))

        @guild_economy.with_guild_economy
        async def callback(self, interaction):
            seen.append(guild_economy.current_guild_economy())

    interaction = SimpleNamespace(guild=SimpleNamespace(id=GUILD), client=None)

    async def run():
        assert guild_economy.current_guild_economy() is None
        await FakeView().callback(interaction)
        assert guild_economy.current_guild_economy() is None

    asyncio.run(run())
    assert seen and seen[0]["guild_id"] == GUILD
    assert seen[0]["settings"]["currency_name"] == "Gems"


def test_slot_payout_legend_keeps_its_coin_symbol():
    from utils.i18n import make_flat_msg

    messages = {
        "en": {
            "bet": "Bet **{amount}** 🪙 to win coins",
            "slots_payouts_title": "Payouts 🪙",
            "slots_payouts_body": "🪙 ×3 pays 50 coins",
        }
    }
    token = guild_economy.ACTIVE_GUILD_ECONOMY.set(
        {"guild_id": GUILD, "settings": {"currency_name": "Gems", "currency_symbol": "💎"}}
    )
    try:
        msg = make_flat_msg(messages)
        assert msg(None, "bet", amount="10") == "Bet **10** 💎 to win Gems"
        assert msg(None, "slots_payouts_title") == "Payouts 🪙"
        assert msg(None, "slots_payouts_body") == "🪙 ×3 pays 50 coins"
    finally:
        guild_economy.ACTIVE_GUILD_ECONOMY.reset(token)
