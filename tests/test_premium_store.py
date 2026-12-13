"""Premium subscriptions, payments and beta grants on the document API.

One document per guild for a subscription, one per checkout for a payment, and
one per member for a staff-granted beta permission. The behaviours pinned here
are the ones billing depends on: extending keeps the gift attribution, a
provider retry cannot pay a checkout twice, and expiry only touches lapsed
active rows.
"""

from __future__ import annotations

import asyncio
import sys
from datetime import timedelta
from pathlib import Path

import aiosqlite

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from database import SQLitePool  # noqa: E402
from database.documents import MongoDocuments  # noqa: E402
from mongo_fake import Collection  # noqa: E402
from utils import premium  # noqa: E402

SQLITE_SCHEMA = (
    """
    CREATE TABLE premium_subscriptions (
        guild_id         INTEGER PRIMARY KEY,
        plan             TEXT NOT NULL DEFAULT 'premium_monthly',
        status           TEXT NOT NULL DEFAULT 'active',
        price_cents      INTEGER NOT NULL DEFAULT 1500,
        currency         TEXT NOT NULL DEFAULT 'USD',
        started_at       TEXT NOT NULL,
        expires_at       TEXT NOT NULL,
        auto_renew       INTEGER NOT NULL DEFAULT 1,
        source           TEXT NOT NULL DEFAULT 'purchase',
        gifted_by        INTEGER,
        gifted_by_name   TEXT,
        owner_id         INTEGER,
        reminder_sent_at TEXT,
        updated_at       TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE premium_payments (
        order_id     TEXT PRIMARY KEY,
        track_id     TEXT UNIQUE,
        guild_id     INTEGER NOT NULL,
        payer_id     INTEGER NOT NULL,
        kind         TEXT NOT NULL DEFAULT 'purchase',
        months       INTEGER NOT NULL DEFAULT 1,
        amount_cents INTEGER NOT NULL DEFAULT 1500,
        currency     TEXT NOT NULL DEFAULT 'USD',
        pay_currency TEXT,
        address      TEXT,
        pay_amount   REAL,
        qr_code      TEXT,
        status       TEXT NOT NULL DEFAULT 'Waiting',
        issue_status TEXT,
        issue_note   TEXT,
        resolved_by  INTEGER,
        resolved_at  TEXT,
        created_at   TEXT NOT NULL,
        paid_at      TEXT,
        expires_at   INTEGER,
        list_cents   INTEGER,
        promo        TEXT,
        grant_pending INTEGER,
        granted_at   TEXT
    )
    """,
    "CREATE TABLE premium_users (user_id INTEGER PRIMARY KEY)",
)


class FakePool:
    db_type = "mongodb"

    def __init__(self):
        self.collections = {}

    def documents(self, name):
        return MongoDocuments(name, self.collections.setdefault(name, Collection()))


def _grant(pool, guild_id=5, **kwargs):
    return asyncio.run(premium.activate_subscription(pool, guild_id=guild_id, **kwargs))


def test_activating_then_extending_keeps_the_gift_attribution():
    pool = FakePool()

    first = _grant(pool, gifted_by=42, gifted_by_name="Kit", months=1)
    second = _grant(pool, months=1)

    assert first["status"] == "active"
    assert second["expires_at"] > first["expires_at"]
    assert second["gifted_by"] == 42
    assert second["gifted_by_name"] == "Kit"
    assert second["reminder_sent_at"] is None
    assert len(pool.collections["premium_subscriptions"].documents) == 1
    assert asyncio.run(premium.is_premium(pool, 5)) is True
    assert asyncio.run(premium.is_premium(pool, 6)) is False


def test_expiry_only_touches_lapsed_active_rows():
    pool = FakePool()
    _grant(pool, guild_id=1, months=1)
    _grant(pool, guild_id=2, months=1)
    # Push guild 1 into the past the same way the store would write it.
    asyncio.run(
        pool.documents("premium_subscriptions").update(
            {"guild_id": 1}, {"$set": {"expires_at": premium.to_iso(premium.utcnow() - timedelta(days=1))}}
        )
    )

    changed = asyncio.run(premium.expire_lapsed(pool))

    assert [row["guild_id"] for row in changed] == [1]
    assert asyncio.run(premium.get_subscription(pool, 1))["status"] == "expired"
    assert asyncio.run(premium.get_subscription(pool, 2))["status"] == "active"


def test_a_checkout_pays_exactly_once():
    pool = FakePool()
    asyncio.run(premium.record_payment(
        pool, order_id="order-1", track_id="track-1", guild_id=5, payer_id=9,
    ))
    payment = asyncio.run(premium.get_payment(pool, track_id="track-1"))
    assert payment["status"] == "Waiting"
    assert payment["order_id"] == "order-1"
    assert payment["amount_cents"] == premium.PREMIUM_PRICE_CENTS
    assert payment["list_cents"] == premium.PREMIUM_PRICE_CENTS
    assert payment["paid_at"] is None

    paid, newly = asyncio.run(premium.confirm_payment(pool, "track-1"))
    again, second_newly = asyncio.run(premium.confirm_payment(pool, "track-1"))

    assert (newly, second_newly) == (True, False)
    assert paid["status"] == "Paid" and paid["paid_at"]
    assert again["status"] == "Paid"
    assert asyncio.run(premium.get_payment(pool, order_id="order-1"))["status"] == "Paid"


def test_a_crashed_grant_can_be_retried_without_paying_twice():
    pool = FakePool()
    asyncio.run(premium.record_payment(
        pool, order_id="order-1", track_id="track-1", guild_id=5, payer_id=9,
    ))

    paid, newly = asyncio.run(premium.confirm_payment(pool, "track-1"))
    assert newly is True and paid["grant_pending"] is True

    # The grant crashed before it finished, so the flag is still set. The
    # provider's retry is not a new payment, but it must still grant.
    again, second_newly = asyncio.run(premium.confirm_payment(pool, "track-1"))
    assert (second_newly, again["grant_pending"]) == (False, True)

    asyncio.run(premium.mark_grant_done(pool, "track-1"))
    done = asyncio.run(premium.get_payment(pool, track_id="track-1"))
    assert done["grant_pending"] is False and done["granted_at"]


def test_a_late_callback_cannot_undo_a_paid_checkout():
    pool = FakePool()
    asyncio.run(premium.record_payment(
        pool, order_id="order-1", track_id="track-1", guild_id=5, payer_id=9,
    ))
    asyncio.run(premium.confirm_payment(pool, "track-1"))

    # OxaPay can retry an older ``waiting`` callback after the paid one. That
    # must not put the order back to unpaid, or the next retry grants again.
    asyncio.run(premium.update_payment_status(pool, "track-1", "Waiting"))

    row = asyncio.run(premium.get_payment(pool, track_id="track-1"))
    assert row["status"] == "Paid" and row["paid_at"]


class YieldingPool(FakePool):
    """FakePool whose payment write suspends once, so a race can interleave."""

    def documents(self, name):
        store = super().documents(name)
        if name != "premium_payments":
            return store
        update = store.update

        async def slow_update(*args, **kwargs):
            await asyncio.sleep(0.01)
            return await update(*args, **kwargs)

        store.update = slow_update
        return store


def test_two_paid_callbacks_together_grant_once():
    pool = YieldingPool()
    asyncio.run(premium.record_payment(
        pool, order_id="order-1", track_id="track-1", guild_id=5, payer_id=9,
    ))

    async def both():
        # Both callbacks read Waiting before either write lands. Without the
        # per-track lock the second one reports a fresh payment too.
        return await asyncio.gather(
            premium.confirm_payment(pool, "track-1"),
            premium.confirm_payment(pool, "track-1"),
        )

    results = asyncio.run(both())

    assert [newly for _, newly in results].count(True) == 1


def test_billing_totals_only_count_paid_payments():
    pool = FakePool()
    asyncio.run(premium.record_payment(pool, order_id="o1", track_id="t1", guild_id=5, payer_id=9))
    asyncio.run(premium.record_payment(pool, order_id="o2", track_id="t2", guild_id=6, payer_id=9))
    asyncio.run(premium.confirm_payment(pool, "t1"))

    assert asyncio.run(premium.billing_totals(pool)) == {
        "paid_count": 1, "paid_cents": premium.PREMIUM_PRICE_CENTS,
    }
    recent = asyncio.run(premium.recent_payments(pool))
    assert {row["order_id"] for row in recent} == {"o1", "o2"}


def test_a_billing_decision_can_be_changed_and_cleared():
    pool = FakePool()
    asyncio.run(premium.record_payment(pool, order_id="o1", track_id="t1", guild_id=5, payer_id=9))

    asyncio.run(premium.resolve_payment(pool, order_id="o1", status="open", note="check", staff_id=7))
    opened = asyncio.run(premium.get_payment(pool, order_id="o1"))
    assert (opened["issue_status"], opened["issue_note"], opened["resolved_by"]) == ("open", "check", 7)

    asyncio.run(premium.resolve_payment(pool, order_id="o1", status=None, note=""))
    cleared = asyncio.run(premium.get_payment(pool, order_id="o1"))
    assert cleared["issue_status"] is None
    assert cleared["resolved_at"] is None


def test_beta_grants_are_per_member():
    pool = FakePool()

    assert asyncio.run(premium.BetaAccess.is_granted(pool, 11)) is False
    assert asyncio.run(premium.BetaAccess.add(pool, 11)) is True
    assert asyncio.run(premium.BetaAccess.add(pool, 11)) is False
    asyncio.run(premium.BetaAccess.add(pool, 12))

    assert asyncio.run(premium.BetaAccess.is_granted(pool, 11)) is True
    assert asyncio.run(premium.BetaAccess.list_users(pool)) == [11, 12]
    assert asyncio.run(premium.BetaAccess.remove(pool, 11)) is True
    assert asyncio.run(premium.BetaAccess.remove(pool, 11)) is False
    assert asyncio.run(premium.BetaAccess.list_users(pool)) == [12]


def test_the_premium_tables_round_trip_on_sqlite():
    async def scenario():
        connection = await aiosqlite.connect(":memory:")
        try:
            pool = SQLitePool(connection)
            for statement in SQLITE_SCHEMA:
                await pool.execute(statement)
            await premium.activate_subscription(
                pool, guild_id=5, gifted_by=42, gifted_by_name="Kit", months=1,
            )
            await premium.record_payment(
                pool, order_id="o1", track_id="t1", guild_id=5, payer_id=9,
            )
            await premium.BetaAccess.add(pool, 11)
            subscription = await pool.fetchrow(
                "SELECT status, gifted_by, expires_at FROM premium_subscriptions WHERE guild_id = $1", 5,
            )
            payment = await pool.fetchrow(
                "SELECT status, amount_cents FROM premium_payments WHERE order_id = $1", "o1",
            )
            return subscription, payment, await premium.BetaAccess.list_users(pool)
        finally:
            await connection.close()

    subscription, payment, grants = asyncio.run(scenario())
    assert subscription["status"] == "active"
    assert subscription["gifted_by"] == 42
    assert subscription["expires_at"]
    assert (payment["status"], payment["amount_cents"]) == ("Waiting", premium.PREMIUM_PRICE_CENTS)
    assert grants == [11]
