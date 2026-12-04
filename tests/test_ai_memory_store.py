"""Per-guild, per-user AI memory on the document API.

The store keeps two things for one (guild, member) pair: long-term notes trimmed
at a line boundary, and the recent conversation turns. Nothing may leak between
servers, and an account or server deletion has to clear exactly its own rows.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import aiosqlite

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from database import SQLitePool  # noqa: E402
from database.documents import MongoDocuments  # noqa: E402
from mongo_fake import Collection  # noqa: E402
from utils.ai import memory  # noqa: E402

LABELS = {"user_label": "User", "assistant_label": "Niko"}


class FakePool:
    db_type = "mongodb"

    def __init__(self):
        self.collections = {}

    async def execute(self, *_args, **_kwargs):
        return None

    def documents(self, name):
        return MongoDocuments(name, self.collections.setdefault(name, Collection()))


def _use(monkeypatch, pool):
    import database

    monkeypatch.setattr(database, "_shared_pool", pool)
    monkeypatch.setattr(memory, "_table_pool", None)
    return pool


def _turn(guild_id, user_id, user_message="hello", assistant_message="hi"):
    return asyncio.run(
        memory.record_turn(
            guild_id, user_id, user_message, assistant_message, **LABELS
        )
    )


def test_a_turn_is_stored_with_its_notes_and_history(monkeypatch):
    pool = _use(monkeypatch, FakePool())

    _turn(5, 7, "my favourite colour is teal", "noted")

    context = asyncio.run(memory.get_context(5, 7))
    assert "User: my favourite colour is teal" in context.memory
    assert "Niko: noted" in context.memory
    assert context.history.splitlines() == [
        "User: my favourite colour is teal",
        "Niko: noted",
    ]
    assert asyncio.run(memory.has_memory(5, 7)) is True
    stored = pool.collections["ai_memory"].documents[next(iter(pool.collections["ai_memory"].documents))]
    assert isinstance(stored["history"], str)
    assert json.loads(stored["history"]) == [
        {"role": "User", "content": "my favourite colour is teal"},
        {"role": "Niko", "content": "noted"},
    ]
    assert stored["updated_at"].count(":") == 2


def test_memory_never_leaks_between_servers_or_members(monkeypatch):
    _use(monkeypatch, FakePool())
    _turn(5, 7, "only for guild five", "ok")

    assert asyncio.run(memory.get_memory_text(5, 7)).strip()
    assert asyncio.run(memory.get_context(6, 7)) == memory._EMPTY
    assert asyncio.run(memory.get_context(5, 8)) == memory._EMPTY
    assert asyncio.run(memory.has_memory(6, 7)) is False


def test_notes_are_trimmed_at_a_line_boundary_and_history_is_capped(monkeypatch):
    _use(monkeypatch, FakePool())

    for index in range(14):
        _turn(5, 7, f"message {index} " + "x" * 60, f"reply {index}")

    notes = asyncio.run(memory.get_memory_text(5, 7))
    assert len(notes) <= memory.MAX_MEMORY_CHARS
    lines = notes.splitlines()
    assert lines and all(line.startswith(("User:", "Niko:")) for line in lines)
    # The oldest lines are the ones dropped.
    assert "message 0 " not in notes

    stored = asyncio.run(memory.get_context(5, 7, limit=memory.MAX_HISTORY_TURNS))
    assert len(stored.history.splitlines()) == memory.MAX_HISTORY_TURNS
    assert asyncio.run(memory.get_context(5, 7, limit=2)).history.splitlines() == [
        "User: message 13 " + "x" * 60,
        "Niko: reply 13",
    ]


def test_each_clear_removes_exactly_its_own_scope(monkeypatch):
    _use(monkeypatch, FakePool())
    _turn(5, 7)
    _turn(5, 8)
    _turn(6, 7)

    asyncio.run(memory.clear_user(5, 7))
    assert asyncio.run(memory.has_memory(5, 7)) is False
    assert asyncio.run(memory.has_memory(5, 8)) is True
    assert asyncio.run(memory.has_memory(6, 7)) is True

    asyncio.run(memory.clear_guild(5))
    assert asyncio.run(memory.has_memory(5, 8)) is False
    assert asyncio.run(memory.has_memory(6, 7)) is True

    asyncio.run(memory.clear_user_everywhere(7))
    assert asyncio.run(memory.has_memory(6, 7)) is False
    assert asyncio.run(memory.get_memory_text(5, 8)) == ""


def test_without_a_pool_every_operation_is_a_quiet_no_op(monkeypatch):
    _use(monkeypatch, None)

    _turn(5, 7)
    assert asyncio.run(memory.get_context(5, 7)) == memory._EMPTY
    assert asyncio.run(memory.has_memory(5, 7)) is False
    asyncio.run(memory.clear_user(5, 7))
    asyncio.run(memory.clear_guild(5))
    asyncio.run(memory.clear_user_everywhere(7))


def test_the_sqlite_table_keeps_the_same_text_columns(monkeypatch):
    async def scenario():
        connection = await aiosqlite.connect(":memory:")
        try:
            pool = SQLitePool(connection)
            monkeypatch.setattr(memory, "_table_pool", None)
            import database

            monkeypatch.setattr(database, "_shared_pool", pool)
            await memory.record_turn(5, 7, "remember this", "done", **LABELS)
            row = await pool.fetchrow(
                "SELECT guild_id, user_id, memory, history, updated_at "
                "FROM ai_memory WHERE guild_id = $1 AND user_id = $2",
                5,
                7,
            )
            context = await memory.get_context(5, 7)
            await memory.clear_user(5, 7)
            gone = await pool.fetchrow(
                "SELECT memory FROM ai_memory WHERE guild_id = $1 AND user_id = $2",
                5,
                7,
            )
            return row, context, gone
        finally:
            await connection.close()

    row, context, gone = asyncio.run(scenario())
    assert row["guild_id"] == 5 and row["user_id"] == 7
    assert json.loads(row["history"]) == [
        {"role": "User", "content": "remember this"},
        {"role": "Niko", "content": "done"},
    ]
    assert "remember this" in row["memory"]
    assert row["updated_at"].count(":") == 2
    assert context.history.splitlines() == ["User: remember this", "Niko: done"]
    assert gone is None
