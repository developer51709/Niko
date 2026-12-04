"""Automatic ticket transcripts.

Closing or deleting a ticket can save its transcript when the guild turns the
setting on. The transcript is stored once: a ticket that is reopened and closed
again rewrites the same row with the newer messages rather than creating a
second copy. A failing transcript must never block the close itself.
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from utils.tickets import transcripts as transcript_utils  # noqa: E402
from utils.tickets.auto import auto_capture_transcript  # noqa: E402
from utils.tickets.config import TicketConfig  # noqa: E402
from utils.tickets.utils import _config_to_doc, _row_to_config  # noqa: E402
from webapp import app  # noqa: E402
from webapp.routes import dashboard_routes  # noqa: E402


class _Author:
    id = 7

    def __str__(self) -> str:
        return "opener#0001"


class _Message:
    created_at = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    author = _Author()
    content = "hello"
    attachments = ()
    embeds = ()
    components = ()
    stickers = ()


class _Channel:
    id = 99
    name = "ticket-0099"

    def history(self, limit=2000, oldest_first=True):
        async def _iterate():
            yield _Message()

        return _iterate()


class _TranscriptDocuments:
    """The transcript collection as documents over the pool's stored rows."""

    def __init__(self, pool):
        self.pool = pool

    def _selected(self, filter_doc):
        return [
            row for row in self.pool.rows.values()
            if all(row.get(column) == value for column, value in (filter_doc or {}).items())
        ]

    async def count(self, filter_doc=None):
        return len(self._selected(filter_doc))

    async def read_one(self, filter_doc, projection=None):
        rows = self._selected(filter_doc)
        return dict(rows[0]) if rows else None

    async def read(self, filter_doc=None, *, projection=None, sort=None, limit=None, skip=None):
        rows = [dict(row) for row in self._selected(filter_doc)]
        for column, direction in reversed(list(sort or [])):
            rows.sort(key=lambda row: row.get(column) or 0, reverse=int(direction) < 0)
        if skip:
            rows = rows[int(skip):]
        return rows[: int(limit)] if limit is not None else rows

    async def write(self, document, *, key=None):
        self.pool.rows[document["transcript_id"]] = dict(document)
        return {"id": document["transcript_id"], "created": True}

    async def update(self, filter_doc, update, *, upsert=False):
        matched = 0
        for row in self._selected(filter_doc):
            row.update(update.get("$set") or {})
            matched += 1
        return {"matched_count": matched, "modified_count": matched}


class _Cxn:
    """The bits of the bot's database pool the transcript helpers touch."""

    def __init__(self, existing: str | None = None, fail: bool = False):
        self.existing = existing
        self.fail = fail
        self.rows: dict[str, dict] = {}
        if existing is not None:
            self.rows[existing] = {
                "transcript_id": existing,
                "guild_id": 111,
                "message_count": 0,
                "messages": "[]",
            }
        self.executed: list[tuple[str, tuple]] = []

    def documents(self, name):
        assert name == "transcripts", name
        if self.fail:
            raise RuntimeError("database unavailable")
        return _TranscriptDocuments(self)

    @property
    def sql(self) -> list[str]:
        return [statement for statement, _ in self.executed]


def _ticket(**overrides) -> dict:
    values = {"channel_id": 99, "opener_id": 7, "category": "Billing", "claimed_by": None}
    values.update(overrides)
    return values


def _cfg(**overrides) -> TicketConfig:
    return TicketConfig(guild_id=111, **overrides)


def test_the_setting_defaults_to_off_and_round_trips_through_storage():
    assert _cfg().auto_transcript is False
    assert _row_to_config({"guild_id": 111}).auto_transcript is False
    assert _row_to_config({"guild_id": 111, "auto_transcript": 1}).auto_transcript is True
    assert _config_to_doc(_cfg(auto_transcript=True))["auto_transcript"] is True


def test_the_config_save_writes_the_setting(monkeypatch):
    import database
    from database.documents import MongoDocuments
    from mongo_fake import Collection
    from utils.tickets import utils as ticket_utils

    class _Pool:
        db_type = "mongodb"

        def __init__(self):
            self.collection = Collection()

        def documents(self, name):
            assert name == "ticket_config"
            return MongoDocuments(name, self.collection)

    pool = _Pool()
    monkeypatch.setattr(database, "_shared_pool", pool)

    assert asyncio.run(
        ticket_utils._save_config_to_db(111, _cfg(auto_transcript=True))
    ) is True

    stored = pool.collection.documents[111]
    assert stored["guild_id"] == 111
    assert stored["auto_transcript"] is True
    assert stored["panel_categories"] == []
    assert stored["open_tickets"] == []


def test_the_first_close_stores_a_transcript_and_reports_its_id():
    cxn = _Cxn()
    ticket = _ticket()

    transcript_id = asyncio.run(
        transcript_utils.capture_ticket_transcript(
            cxn, guild_id=111, channel=_Channel(), ticket=ticket
        )
    )

    assert transcript_id
    stored = cxn.rows[transcript_id]
    assert stored["guild_id"] == 111
    assert stored["channel_id"] == 99
    assert stored["channel_name"] == "ticket-0099"
    assert stored["opener_id"] == 7
    assert stored["category"] == "Billing"
    assert stored["message_count"] == 1
    assert json.loads(stored["messages"])[0]["content"]


def test_a_reopened_ticket_updates_the_same_transcript_instead_of_copying_it():
    cxn = _Cxn(existing="abc123")
    ticket = _ticket(transcript_id="abc123")

    transcript_id = asyncio.run(
        transcript_utils.capture_ticket_transcript(
            cxn, guild_id=111, channel=_Channel(), ticket=ticket
        )
    )

    assert transcript_id == "abc123"
    assert list(cxn.rows) == ["abc123"]
    assert cxn.rows["abc123"]["message_count"] == 1


def test_a_stale_transcript_id_falls_back_to_a_new_transcript():
    cxn = _Cxn(existing=None)
    ticket = _ticket(transcript_id="deleted")

    transcript_id = asyncio.run(
        transcript_utils.capture_ticket_transcript(
            cxn, guild_id=111, channel=_Channel(), ticket=ticket
        )
    )

    assert transcript_id != "deleted"
    assert list(cxn.rows) == [transcript_id]


def test_the_auto_helper_does_nothing_when_the_setting_is_off():
    cxn = _Cxn()
    ticket = _ticket()

    asyncio.run(
        auto_capture_transcript(
            SimpleNamespace(cxn=cxn), 111, _Channel(), ticket, _cfg()
        )
    )

    assert cxn.rows == {}
    assert "transcript_id" not in ticket


def test_the_auto_helper_records_the_transcript_on_the_ticket():
    cxn = _Cxn()
    ticket = _ticket()

    asyncio.run(
        auto_capture_transcript(
            SimpleNamespace(cxn=cxn), 111, _Channel(), ticket, _cfg(auto_transcript=True)
        )
    )

    assert ticket["transcript_id"]
    assert ticket["transcript_id"] in cxn.rows


def test_a_failed_transcript_never_escapes_the_close_path():
    ticket = _ticket()

    asyncio.run(
        auto_capture_transcript(
            SimpleNamespace(cxn=_Cxn(fail=True)),
            111,
            _Channel(),
            ticket,
            _cfg(auto_transcript=True),
        )
    )

    assert "transcript_id" not in ticket


def test_the_dashboard_saves_and_returns_the_toggle():
    patches = [
        mock.patch.object(dashboard_routes, "_guild_resource_ids", lambda guild_id: ({"5"}, {"9"})),
        mock.patch.object(dashboard_routes, "_get_runtime_server_config", lambda guild_id: {}),
        mock.patch.object(
            dashboard_routes,
            "_load_blacklist_manager",
            lambda: mock.Mock(get_guild_entry=lambda guild_id: None),
        ),
        mock.patch.object(dashboard_routes, "run_on_bot_loop", _close_awaitable),
    ]
    for patch in patches:
        patch.start()
    from utils.tickets import utils as ticket_utils

    previous = dict(ticket_utils._ticket_configs)
    ticket_utils._ticket_configs.clear()
    try:
        client = app.test_client()
        with client.session_transaction() as session:
            session["user"] = {"id": "42", "username": "Tester"}
            session["access_token"] = "token"
            session["token_exp"] = time.time() + 3600
            session["csrf_token"] = "csrf"
            session["managed_guild_ids"] = ["111"]
            session["managed_guilds_at"] = time.time()

        response = client.post(
            "/api/guild/111/config/server",
            json={"tickets": {"auto_transcript": True}},
            headers={"X-CSRF-Token": "csrf"},
        )
        assert response.status_code == 200
        assert ticket_utils.get_ticket_config(111).auto_transcript is True

        read_back = client.get("/api/guild/111/tickets")
        assert read_back.status_code == 200
        assert read_back.get_json()["config"]["auto_transcript"] is True

        rejected = client.post(
            "/api/guild/111/config/server",
            json={"tickets": {"auto_transcript": "yes"}},
            headers={"X-CSRF-Token": "csrf"},
        )
        assert rejected.status_code == 400
    finally:
        ticket_utils._ticket_configs.clear()
        ticket_utils._ticket_configs.update(previous)
        for patch in patches:
            patch.stop()


def _close_awaitable(awaitable, timeout=8):
    if hasattr(awaitable, "close"):
        awaitable.close()
    return None
