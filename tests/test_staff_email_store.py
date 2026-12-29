"""The staff mailbox stores on the document API, over a real SQLite pool.

These drive the production code paths end to end against the bot's SQLite
backend: a delivery is written and read back, a retry is deduplicated, a reply
joins its conversation, the address book moves an address through its
lifecycle, and a provider event rolls the delivery state forward.
"""

import asyncio
import hashlib
import hmac
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import aiosqlite
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from database import SQLitePool  # noqa: E402
from webapp import staff_email  # noqa: E402

SCHEMA = (
    """
    CREATE TABLE staff_emails (
        message_id        TEXT PRIMARY KEY,
        mailbox           TEXT NOT NULL,
        direction         TEXT NOT NULL,
        sender_address    TEXT NOT NULL,
        sender_name       TEXT,
        recipient_address TEXT NOT NULL,
        subject           TEXT NOT NULL DEFAULT '',
        body              TEXT NOT NULL DEFAULT '',
        provider_id       TEXT,
        staff_user_id     INTEGER,
        read_at           REAL,
        created_at        REAL NOT NULL,
        status            TEXT,
        delivered_at      REAL,
        opened_at         REAL,
        opened_count      INTEGER NOT NULL DEFAULT 0,
        last_event_at     REAL,
        thread_id         TEXT,
        attachments       TEXT,
        html              TEXT,
        quoted            TEXT,
        report_token      TEXT
    )
    """,
    """
    CREATE TABLE staff_email_events (
        event_id    TEXT PRIMARY KEY,
        message_id  TEXT,
        mailbox     TEXT,
        event       TEXT NOT NULL DEFAULT '',
        recipient   TEXT NOT NULL DEFAULT '',
        reason      TEXT NOT NULL DEFAULT '',
        severity    TEXT NOT NULL DEFAULT '',
        detail      TEXT,
        occurred_at REAL NOT NULL
    )
    """,
    """
    CREATE TABLE staff_email_addresses (
        local            TEXT PRIMARY KEY,
        user_id          INTEGER NOT NULL,
        address          TEXT NOT NULL,
        display_name     TEXT,
        discord_username TEXT,
        status           TEXT NOT NULL DEFAULT 'active',
        redirect_to      TEXT,
        created_at       REAL NOT NULL,
        retired_at       REAL
    )
    """,
    """
    CREATE TABLE staff_email_attachments (
        attachment_id TEXT PRIMARY KEY,
        message_id    TEXT NOT NULL,
        position      INTEGER NOT NULL DEFAULT 0,
        name          TEXT NOT NULL,
        content_type  TEXT NOT NULL DEFAULT 'application/octet-stream',
        size          INTEGER NOT NULL DEFAULT 0,
        data          TEXT NOT NULL,
        created_at    REAL NOT NULL
    )
    """,
    """
    CREATE TABLE staff_members (
        user_id      INTEGER PRIMARY KEY,
        role         TEXT,
        staff_status TEXT
    )
    """,
)

SENT_ID = "20261101.1.abcd@nikobot.cc"


class FakeResponse:
    status_code = 200
    text = ""

    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


@pytest.fixture(autouse=True)
def fixed_domain(monkeypatch):
    monkeypatch.setenv(staff_email.DOMAIN_ENV, "nikobot.cc")
    monkeypatch.setenv(staff_email.WEBHOOK_KEY_ENV, "signing-key")
    monkeypatch.setattr(staff_email, "_owner_ids", lambda: [])
    monkeypatch.delenv(staff_email.API_KEY_ENV, raising=False)
    monkeypatch.delenv(staff_email.REGION_ENV, raising=False)
    monkeypatch.setattr(staff_email, "_address_sync_at", 0.0)


@pytest.fixture
def mailbox(monkeypatch):
    """A live SQLite pool behind the module's synchronous entry points."""
    async def open_connection():
        return await aiosqlite.connect(":memory:")

    connection = asyncio.run(open_connection())
    pool = SQLitePool(connection)
    for statement in SCHEMA:
        asyncio.run(pool.execute(statement))
    monkeypatch.setattr(staff_email, "_pool", lambda: pool)
    monkeypatch.setattr(
        staff_email,
        "runtime",
        SimpleNamespace(
            run_on_bot_loop=lambda awaitable, timeout=10: asyncio.run(awaitable),
            _discord_bot=SimpleNamespace(cxn=pool),
        ),
    )
    yield pool
    asyncio.run(connection.close())


def sign(key: str, timestamp: str, token: str) -> str:
    return hmac.new(key.encode(), f"{timestamp}{token}".encode(), hashlib.sha256).hexdigest()


def delivery(**overrides) -> dict:
    timestamp = str(int(time.time()))
    token = "a" * 50
    payload = {
        "recipient": "admin@nikobot.cc",
        "from": "Partner Name <partner@example.com>",
        "subject": "Collaboration next month",
        "body-plain": "Hi Niko,\n\nWould you like to work together?\n\nThanks!",
        "timestamp": timestamp,
        "token": token,
        "signature": sign("signing-key", timestamp, token),
        "message-headers": json.dumps([
            ["Message-Id", "<CAF123@mail.example.com>"],
            ["Date", "Sat, 01 Nov 2026 09:15:00 +0000"],
            ["From", "Partner Name <partner@example.com>"],
        ]),
    }
    payload.update(overrides)
    return payload


def test_a_delivery_round_trips_through_the_store(mailbox):
    result = staff_email.receive_webhook(delivery())

    assert result["mailbox"] == "admin" and result["duplicate"] is False
    stored = asyncio.run(
        mailbox.fetchrow("SELECT * FROM staff_emails WHERE message_id = $1", result["stored"])
    )
    assert stored["mailbox"] == "admin"
    assert stored["direction"] == "inbound"
    assert stored["sender_address"] == "partner@example.com"
    assert stored["thread_id"] == result["stored"]
    assert stored["read_at"] is None

    listed = staff_email.list_messages("owner")
    assert [message["message_id"] for message in listed] == [result["stored"]]
    assert listed[0]["preview"].startswith("Hi Niko,")

    opened = staff_email.open_message("owner", result["stored"])
    assert opened["status"] == "received"
    assert asyncio.run(
        mailbox.fetchrow("SELECT read_at FROM staff_emails WHERE message_id = $1", result["stored"])
    )["read_at"] is not None
    # The address book is empty, so the admin mailbox reaches an outsider nothing.
    assert staff_email.open_message("support", result["stored"]) is None


def test_received_attachment_bytes_survive_a_real_store_round_trip(mailbox):
    result = staff_email.receive_webhook(delivery(), files={
        "attachment-1": {"filename": "brief.pdf", "content": b"%PDF-1.4", "content_type": "application/pdf"},
    })

    attachment_id = staff_email._attachment_id(result["stored"], 0)
    stored = staff_email.read_attachment("owner", attachment_id)
    assert stored["name"] == "brief.pdf"
    assert stored["content"] == b"%PDF-1.4"
    assert stored["content_type"] == "application/pdf"
    assert asyncio.run(
        mailbox.fetchval("SELECT COUNT(*) FROM staff_email_attachments WHERE message_id = $1", result["stored"])
    ) == 1
    assert staff_email.read_attachment("support", attachment_id) is None


def test_a_retried_delivery_is_stored_once(mailbox):
    first = staff_email.receive_webhook(delivery())
    second = staff_email.receive_webhook(delivery())

    assert first["duplicate"] is False and second["duplicate"] is True
    assert asyncio.run(mailbox.fetchval("SELECT COUNT(*) FROM staff_emails")) == 1


def test_a_reply_joins_its_conversation(mailbox):
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setenv(staff_email.API_KEY_ENV, "key-123")
    monkeypatch.setattr(
        staff_email.req, "post", lambda url, **kwargs: FakeResponse({"id": f"<{SENT_ID}>"})
    )
    try:
        sent = staff_email.send_message(
            role="owner", mailbox="admin", recipient="partner@example.com",
            subject="Hello", body="Body",
        )
        reply = staff_email.receive_webhook(delivery(
            subject="Re: Hello",
            **{"message-headers": json.dumps([
                ["Message-Id", "<reply-1@mail.example.com>"],
                ["In-Reply-To", f"<{SENT_ID}>"],
                ["From", "Partner Name <partner@example.com>"],
            ])},
        ))
    finally:
        monkeypatch.undo()

    row = asyncio.run(
        mailbox.fetchrow("SELECT thread_id FROM staff_emails WHERE message_id = $1", reply["stored"])
    )
    assert row["thread_id"] == sent["thread_id"]
    opened = staff_email.open_message("owner", sent["message_id"])
    assert sorted(entry["message_id"] for entry in opened["thread"]) == sorted([
        sent["message_id"], reply["stored"],
    ])


def test_a_privated_address_follows_its_staff_record(mailbox):
    async def add_staff(status="active"):
        await mailbox.execute(
            "INSERT OR REPLACE INTO staff_members (user_id, role, staff_status) VALUES ($1, $2, $3)",
            42, "support", status,
        )

    asyncio.run(add_staff())
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(
        staff_email, "_staff_identity",
        lambda user_id: {"username": "Ava.Support", "name": "Ava Bell"},
    )
    try:
        staff_email.sync_addresses(force=True)
        row = asyncio.run(
            mailbox.fetchrow("SELECT * FROM staff_email_addresses WHERE local = $1", "ava.support")
        )
        assert (row["user_id"], row["status"], row["display_name"]) == (42, "active", "Ava Bell")
        assert "ava.support" in staff_email.mailbox_locals("support", "42")

        asyncio.run(add_staff("suspended"))
        staff_email.sync_addresses(force=True)
        suspended = asyncio.run(
            mailbox.fetchrow("SELECT status FROM staff_email_addresses WHERE local = $1", "ava.support")
        )
        assert suspended["status"] == "suspended"

        monkeypatch.setattr(
            staff_email, "_staff_identity",
            lambda user_id: {"username": "ava.bell", "name": "Ava Bell"},
        )
        staff_email.sync_addresses(force=True)
    finally:
        monkeypatch.undo()

    retired = asyncio.run(
        mailbox.fetchrow("SELECT status, redirect_to FROM staff_email_addresses WHERE local = $1",
                         "ava.support")
    )
    assert retired["status"] == "redirect"
    assert retired["redirect_to"] == "ava.bell@nikobot.cc"


def test_provider_events_move_the_delivery_state(mailbox):
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setenv(staff_email.API_KEY_ENV, "key-123")
    monkeypatch.setattr(
        staff_email.req, "post", lambda url, **kwargs: FakeResponse({"id": f"<{SENT_ID}>"})
    )
    try:
        message = staff_email.send_message(
            role="owner", mailbox="admin", recipient="partner@example.com",
            subject="Hello", body="Body",
        )

        def event(kind, event_id):
            timestamp = str(int(time.time()))
            token = "c" * 50
            return {
                "signature": {
                    "timestamp": timestamp,
                    "token": token,
                    "signature": sign("signing-key", timestamp, token),
                },
                "event-data": {
                    "id": event_id,
                    "event": kind,
                    "timestamp": time.time(),
                    "recipient": "partner@example.com",
                    "message": {"headers": {"message-id": f"<{SENT_ID}>"}},
                },
            }

        assert staff_email.record_events(event("delivered", "evt-1"))["linked"] == 1
        assert staff_email.record_events(event("opened", "evt-2"))["linked"] == 1
    finally:
        monkeypatch.undo()

    row = asyncio.run(
        mailbox.fetchrow(
            "SELECT status, delivered_at, opened_at, opened_count FROM staff_emails "
            "WHERE message_id = $1",
            message["message_id"],
        )
    )
    assert row["status"] == "opened"
    assert row["delivered_at"] and row["opened_at"]
    assert row["opened_count"] == 1
