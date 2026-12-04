"""Custom triggers on the document API.

Triggers belong to one guild, are numbered by the store (the old table used an
AUTOINCREMENT id), and only enabled ones answer a message. Edits and deletes are
scoped to the guild that owns the trigger, which is what keeps a guild from
changing another guild's row by guessing an id.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import aiosqlite

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from cogs.admin import triggers  # noqa: E402
from database import SQLitePool  # noqa: E402
from database.documents import MongoDocuments  # noqa: E402
from mongo_fake import Collection  # noqa: E402

SQLITE_SCHEMA = """
CREATE TABLE triggers (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id   INTEGER NOT NULL,
    trigger    TEXT    NOT NULL,
    response   TEXT    NOT NULL,
    match_type TEXT    NOT NULL DEFAULT 'contains',
    enabled    INTEGER NOT NULL DEFAULT 1,
    created_at TEXT    NOT NULL DEFAULT (datetime('now'))
)
"""


class FakePool:
    db_type = "mongodb"

    def __init__(self):
        self.collections = {}

    def documents(self, name):
        return MongoDocuments(name, self.collections.setdefault(name, Collection()))


class FakeBot:
    def __init__(self, pool):
        self.cxn = pool


class FakeMessage:
    def __init__(self, guild_id, content, *, author_bot=False):
        self.content = content
        self.author = SimpleNamespace(bot=author_bot)
        self.guild = SimpleNamespace(id=guild_id)
        self.channel = SimpleNamespace(send=mock.AsyncMock(return_value=None))


def _bot(monkeypatch):
    monkeypatch.setattr(triggers, "dynamic_prefix", mock.AsyncMock(return_value=["!"]))
    return FakeBot(FakePool())


def test_creating_triggers_numbers_them_and_lists_oldest_first(monkeypatch):
    bot = _bot(monkeypatch)

    first = asyncio.run(triggers.add_trigger(bot, 1, "hello", "Hi there"))
    second = asyncio.run(
        triggers.add_trigger(bot, 1, "bye", "See you", match_type="exact")
    )
    asyncio.run(triggers.add_trigger(bot, 2, "other", "Other guild"))

    listed = asyncio.run(triggers.list_triggers(bot, 1))
    assert (first, second) == (1, 2)
    assert [row["id"] for row in listed] == [1, 2]
    assert listed[0]["match_type"] == "contains"
    assert listed[0]["enabled"] == 1
    assert listed[1]["match_type"] == "exact"
    assert listed[1]["guild_id"] == 1
    assert [row["trigger"] for row in asyncio.run(triggers.list_triggers(bot, 2))] == ["other"]


def test_edits_toggles_and_deletes_are_scoped_to_the_owning_guild(monkeypatch):
    bot = _bot(monkeypatch)
    trigger_id = asyncio.run(triggers.add_trigger(bot, 1, "hello", "Hi"))

    asyncio.run(triggers.edit_trigger(
        bot, 2, trigger_id, trigger="stolen", response="nope", match_type="exact"
    ))
    asyncio.run(triggers.set_trigger_enabled(bot, 2, trigger_id, False))
    assert asyncio.run(triggers.delete_trigger(bot, 2, trigger_id)) is False
    unchanged = asyncio.run(triggers.list_triggers(bot, 1))[0]
    assert (unchanged["trigger"], unchanged["enabled"]) == ("hello", 1)

    asyncio.run(triggers.edit_trigger(
        bot, 1, trigger_id, trigger="hey", response="Hey!", match_type="startswith"
    ))
    asyncio.run(triggers.set_trigger_enabled(bot, 1, trigger_id, False))
    edited = asyncio.run(triggers.list_triggers(bot, 1))[0]
    assert (edited["trigger"], edited["response"]) == ("hey", "Hey!")
    assert (edited["match_type"], edited["enabled"]) == ("startswith", 0)
    assert asyncio.run(triggers.enabled_triggers(bot, 1)) == []

    assert asyncio.run(triggers.delete_trigger(bot, 1, trigger_id)) is True
    assert asyncio.run(triggers.delete_trigger(bot, 1, trigger_id)) is False
    assert asyncio.run(triggers.list_triggers(bot, 1)) == []


def _listen(bot, message):
    return asyncio.run(triggers.TriggersCog(bot).on_message(message))


def test_the_listener_honours_every_match_type(monkeypatch):
    bot = FakeBot(FakePool())
    monkeypatch.setattr(triggers, "dynamic_prefix", mock.AsyncMock(return_value=["!"]))
    for trigger, response, match_type in (
        ("hello", "contains", "contains"),
        ("exact words", "exact", "exact"),
        ("start", "startswith", "startswith"),
        ("finish", "endswith", "endswith"),
    ):
        asyncio.run(triggers.add_trigger(bot, 1, trigger, response, match_type))

    cases = {
        "well hello there": "contains",
        "exact words": "exact",
        "start of a sentence": "startswith",
        "a sentence finish": "endswith",
        "start of a sentence finish": "startswith",
        "exact words plus": None,
        "nothing matches": None,
    }
    for content, expected in cases.items():
        message = FakeMessage(1, content)
        _listen(bot, message)
        if expected is None:
            message.channel.send.assert_not_awaited()
            continue
        assert message.channel.send.await_count == 1, content
        assert message.channel.send.await_args.args[0] == expected, content


def test_the_listener_ignores_disabled_other_guild_and_bot_messages(monkeypatch):
    bot = FakeBot(FakePool())
    monkeypatch.setattr(triggers, "dynamic_prefix", mock.AsyncMock(return_value=["!"]))
    disabled = asyncio.run(triggers.add_trigger(bot, 1, "quiet", "should not fire"))
    asyncio.run(triggers.set_trigger_enabled(bot, 1, disabled, False))
    asyncio.run(triggers.add_trigger(bot, 2, "elsewhere", "other guild"))

    for message in (
        FakeMessage(1, "quiet"),
        FakeMessage(1, "elsewhere"),
        FakeMessage(1, "!quiet", author_bot=False),
        FakeMessage(1, "quiet", author_bot=True),
    ):
        _listen(bot, message)
        message.channel.send.assert_not_awaited()


def test_a_message_gets_only_the_first_matching_trigger(monkeypatch):
    bot = FakeBot(FakePool())
    monkeypatch.setattr(triggers, "dynamic_prefix", mock.AsyncMock(return_value=["!"]))
    asyncio.run(triggers.add_trigger(bot, 1, "hi", "first"))
    asyncio.run(triggers.add_trigger(bot, 1, "hi", "second"))

    message = FakeMessage(1, "hi")
    _listen(bot, message)

    assert message.channel.send.await_count == 1
    assert message.channel.send.await_args.args[0] == "first"


def test_the_sqlite_table_serves_the_same_store():
    async def scenario():
        connection = await aiosqlite.connect(":memory:")
        try:
            pool = SQLitePool(connection)
            await pool.execute(SQLITE_SCHEMA)
            bot = FakeBot(pool)
            first = await triggers.add_trigger(bot, 1, "hello", "Hi")
            second = await triggers.add_trigger(bot, 1, "bye", "Bye", "exact")
            await triggers.edit_trigger(
                bot, 1, first, trigger="hey", response="Hey", match_type="contains"
            )
            await triggers.set_trigger_enabled(bot, 1, second, False)
            listed = await triggers.list_triggers(bot, 1)
            enabled = await triggers.enabled_triggers(bot, 1)
            deleted = await triggers.delete_trigger(bot, 1, second)
            return first, second, listed, enabled, deleted
        finally:
            await connection.close()

    first, second, listed, enabled, deleted = asyncio.run(scenario())
    assert (first, second) == (1, 2)
    assert [(row["id"], row["trigger"]) for row in listed] == [(1, "hey"), (2, "bye")]
    assert [row["id"] for row in enabled] == [1]
    assert deleted is True


def test_a_failed_read_does_not_raise_out_of_the_listener(monkeypatch):
    class BrokenPool(FakePool):
        def documents(self, name):
            raise RuntimeError("database down")

    bot = FakeBot(BrokenPool())
    monkeypatch.setattr(triggers, "dynamic_prefix", mock.AsyncMock(return_value=["!"]))
    message = FakeMessage(1, "hello")

    _listen(bot, message)

    message.channel.send.assert_not_awaited()


def test_the_store_is_reached_through_the_cxn_documents_api():
    store = mock.Mock()
    triggers._store(FakeBot(SimpleNamespace(documents=store)))
    store.assert_called_once_with("triggers")
