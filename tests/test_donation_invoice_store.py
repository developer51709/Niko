"""The donation invoice store on the document API.

Invoices are the only record of a payment until it is confirmed, so the
behaviours pinned here are the ones billing depends on: a re-save refreshes the
payer's details without resetting the status, a paid invoice can never be
un-paid, and the totals count paid invoices only.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import aiosqlite

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from database import SQLitePool  # noqa: E402
from database.documents import MongoDocuments  # noqa: E402
from mongo_fake import Collection  # noqa: E402
from utils import donations  # noqa: E402

SQLITE_SCHEMA = (
    """
    CREATE TABLE donation_invoices (
        order_id     TEXT PRIMARY KEY,
        track_id     TEXT UNIQUE,
        user_id      INTEGER NOT NULL,
        amount       REAL NOT NULL,
        currency     TEXT NOT NULL DEFAULT 'USD',
        pay_currency TEXT,
        pay_link     TEXT,
        status       TEXT NOT NULL DEFAULT 'Waiting',
        channel_id   INTEGER,
        created_at   TEXT NOT NULL DEFAULT (datetime('now')),
        paid_at      TEXT
    )
    """,
    """
    CREATE TABLE donors (
        user_id       INTEGER PRIMARY KEY,
        total_donated REAL DEFAULT 0,
        last_donation TEXT,
        last_track_id TEXT
    )
    """,
)


class FakePool:
    db_type = "mongodb"

    def __init__(self):
        self.collections = {}

    def documents(self, name):
        return MongoDocuments(name, self.collections.setdefault(name, Collection()))


def _bot(pool):
    return SimpleNamespace(cxn=pool)


def _save(pool, **overrides):
    values = {
        "order_id": "donation_7_track-1",
        "track_id": "track-1",
        "user_id": 7,
        "amount": 5.0,
        "currency": "USD",
        "pay_currency": "USDT",
        "pay_link": "https://pay.example/1",
        "channel_id": 99,
    }
    values.update(overrides)
    return asyncio.run(donations.save_invoice(_bot(pool), **values))


def test_an_invoice_round_trips_by_order_and_track_id():
    pool = FakePool()
    _save(pool)

    by_order = asyncio.run(donations.get_invoice(_bot(pool), order_id="donation_7_track-1"))
    by_track = asyncio.run(donations.get_invoice(_bot(pool), track_id="track-1"))

    assert by_order["status"] == "Waiting"
    assert by_order["amount"] == 5.0
    assert by_order["channel_id"] == 99
    assert by_order["order_id"] == "donation_7_track-1"
    assert by_track["order_id"] == "donation_7_track-1"
    assert asyncio.run(donations.get_invoice(_bot(pool), track_id="missing")) is None
    assert asyncio.run(donations.get_invoice(_bot(pool))) is None


def test_a_resave_refreshes_details_without_resetting_the_status():
    pool = FakePool()
    _save(pool)
    asyncio.run(donations.confirm_invoice(_bot(pool), "track-1"))

    _save(pool, amount=12.5, pay_link="https://pay.example/2")

    invoice = asyncio.run(donations.get_invoice(_bot(pool), order_id="donation_7_track-1"))
    assert invoice["status"] == "Paid"
    assert invoice["amount"] == 12.5
    assert invoice["pay_link"] == "https://pay.example/2"
    # One order id stays one invoice, even after the re-save.
    assert len(pool.collections["donation_invoices"].documents) == 1


def test_an_invoice_is_paid_once_and_never_unpaid():
    pool = FakePool()
    _save(pool)
    bot = _bot(pool)

    first, first_new = asyncio.run(donations.confirm_invoice(bot, "track-1"))
    second, second_new = asyncio.run(donations.confirm_invoice(bot, "track-1"))
    asyncio.run(donations.update_invoice_status(bot, "track-1", "Expired"))
    after = asyncio.run(donations.get_invoice(bot, track_id="track-1"))

    assert (first_new, second_new) == (True, False)
    assert first["status"] == "Paid"
    assert second["status"] == "Paid"
    assert after["status"] == "Paid"
    # ``datetime('now')`` was UTC without a timezone suffix; keep that shape.
    assert len(after["paid_at"]) == len("2026-01-01 00:00:00")
    assert "T" not in after["paid_at"] and "+" not in after["paid_at"]


def test_pending_invoices_are_the_unpaid_statuses_only():
    pool = FakePool()
    _save(pool, order_id="o1", track_id="t1")
    _save(pool, order_id="o2", track_id="t2")
    _save(pool, order_id="o3", track_id="t3")
    asyncio.run(donations.update_invoice_status(_bot(pool), "t2", "Paying"))
    asyncio.run(donations.confirm_invoice(_bot(pool), "t3"))

    pending = asyncio.run(donations.get_pending_invoices(_bot(pool)))

    assert sorted(row["track_id"] for row in pending) == ["t1", "t2"]


def test_totals_count_paid_invoices_and_donors_only():
    pool = FakePool()
    _save(pool, order_id="o1", track_id="t1", amount=5.0)
    _save(pool, order_id="o2", track_id="t2", amount=10.0)
    asyncio.run(donations.confirm_invoice(_bot(pool), "t1"))
    asyncio.run(donations.add_donor(_bot(pool), 7, 5.0, "USDT", "t1"))

    totals = asyncio.run(donations.get_donation_totals(_bot(pool)))

    assert totals == {"total_cents": 500, "donation_count": 1, "donor_count": 1}


def test_the_sqlite_table_serves_the_same_operations():
    async def scenario():
        connection = await aiosqlite.connect(":memory:")
        try:
            pool = SQLitePool(connection)
            for statement in SQLITE_SCHEMA:
                await pool.execute(statement)
            bot = _bot(pool)
            await donations.save_invoice(
                bot,
                order_id="donation_7_track-1",
                track_id="track-1",
                user_id=7,
                amount=5.0,
                currency="USD",
                pay_currency="USDT",
                pay_link="",
                channel_id=None,
            )
            await donations.confirm_invoice(bot, "track-1")
            row = await pool.fetchrow(
                "SELECT order_id, status, amount, paid_at FROM donation_invoices "
                "WHERE order_id = $1",
                "donation_7_track-1",
            )
            return row, await donations.get_pending_invoices(bot)
        finally:
            await connection.close()

    row, pending = asyncio.run(scenario())
    assert row["status"] == "Paid"
    assert row["amount"] == 5.0
    assert row["paid_at"]
    assert pending == []
