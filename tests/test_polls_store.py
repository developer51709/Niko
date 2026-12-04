"""Polls and their votes on the document API.

One document per poll (its options a JSON list) and one per (poll, member), so a
member's click adds, moves or removes exactly one vote. The card is rebuilt from
those documents on every click, which is why the tally has to be exact.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import aiosqlite

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from cogs.social import polls  # noqa: E402
from database import SQLitePool  # noqa: E402
from database.documents import MongoDocuments  # noqa: E402
from mongo_fake import Collection  # noqa: E402

GUILD = 4242
POLL_ID = 1001
OTHER_POLL = 1002

SQLITE_SCHEMA = (
    """
    CREATE TABLE polls (
        message_id INTEGER PRIMARY KEY,
        guild_id   INTEGER,
        channel_id INTEGER,
        author_id  INTEGER,
        question   TEXT,
        options    TEXT,
        closed     INTEGER DEFAULT 0,
        created_at TEXT,
        locked     INTEGER DEFAULT 0
    )
    """,
    """
    CREATE TABLE poll_votes (
        message_id INTEGER,
        user_id    INTEGER,
        option_idx INTEGER,
        PRIMARY KEY (message_id, user_id)
    )
    """,
)


class FakePool:
    db_type = "mongodb"

    def __init__(self):
        self.collections = {}

    def documents(self, name):
        return MongoDocuments(name, self.collections.setdefault(name, Collection()))


class FakeResponse:
    def __init__(self):
        self.messages = []

    async def send_message(self, content=None, **kwargs):
        self.messages.append(content)

    async def send(self, content=None, **kwargs):
        self.messages.append(content)

    async def edit_message(self, **kwargs):
        return None

    def is_done(self):
        return False

    async def defer(self, **kwargs):
        return None


class FakeGuild:
    def __init__(self, guild_id=GUILD):
        self.id = guild_id
        self.preferred_locale = "en"

    def get_member(self, user_id):
        return None


class FakeInteraction:
    def __init__(self, user_id=99, poll_id=POLL_ID, guild_id=GUILD):
        self.guild_id = guild_id
        self.user = SimpleNamespace(id=user_id, bot=False)
        self.guild = FakeGuild(guild_id)
        self.message = SimpleNamespace(id=poll_id)
        self.sent = []
        self.response = FakeResponse()
        self.followup = FakeResponse()


def _bot(pool):
    return SimpleNamespace(cxn=pool, get_guild=lambda gid: None)


def _seed_poll(pool, *, message_id=POLL_ID, options=("Tea", "Coffee"), closed=0):
    asyncio.run(pool.documents("polls").write({
        "message_id": message_id,
        "guild_id": GUILD,
        "channel_id": 500,
        "author_id": 1,
        "question": "Tea or coffee?",
        "options": list(options),
        "closed": closed,
        "created_at": "2026-01-01T00:00:00+00:00",
    }))


def _vote(monkeypatch, pool, user_id=99, idx=0, poll_id=POLL_ID):
    monkeypatch.setattr(
        polls, "BlacklistManager",
        lambda: SimpleNamespace(is_guild_blacklisted=lambda gid: False),
    )
    interaction = FakeInteraction(user_id=user_id, poll_id=poll_id)
    interaction.client = _bot(pool)
    asyncio.run(polls.cast_vote(interaction, poll_id, idx))
    return interaction


def _counts(pool, poll_id=POLL_ID):
    _poll, counts, _votes = asyncio.run(polls._fetch_poll_counts(_bot(pool), poll_id))
    return counts


def test_a_click_adds_one_vote_and_a_second_click_removes_it(monkeypatch):
    pool = FakePool()
    _seed_poll(pool)

    _vote(monkeypatch, pool)
    assert _counts(pool) == [1, 0]
    assert len(pool.collections["poll_votes"].documents) == 1

    _vote(monkeypatch, pool)
    assert _counts(pool) == [0, 0]
    assert pool.collections["poll_votes"].documents == {}


def test_choosing_another_option_moves_the_same_vote(monkeypatch):
    pool = FakePool()
    _seed_poll(pool)

    _vote(monkeypatch, pool, idx=0)
    _vote(monkeypatch, pool, idx=1)

    assert _counts(pool) == [0, 1]
    stored = list(pool.collections["poll_votes"].documents.values())
    assert len(stored) == 1
    assert stored[0]["option_idx"] == 1


def test_two_members_are_counted_separately(monkeypatch):
    pool = FakePool()
    _seed_poll(pool)

    _vote(monkeypatch, pool, user_id=11, idx=0)
    _vote(monkeypatch, pool, user_id=12, idx=0)
    _vote(monkeypatch, pool, user_id=13, idx=1)

    assert _counts(pool) == [2, 1]


def test_a_closed_poll_records_no_vote(monkeypatch):
    pool = FakePool()
    _seed_poll(pool, closed=1)

    interaction = _vote(monkeypatch, pool, idx=0)

    assert _counts(pool) == [0, 0]
    assert pool.collections["poll_votes"].documents == {}
    assert interaction.response.messages  # "this poll has ended"


def test_an_unknown_option_is_refused(monkeypatch):
    pool = FakePool()
    _seed_poll(pool)

    interaction = _vote(monkeypatch, pool, idx=9)

    assert _counts(pool) == [0, 0]
    assert interaction.response.messages


def test_votes_for_another_poll_or_a_bad_index_are_not_counted():
    pool = FakePool()
    _seed_poll(pool)
    _seed_poll(pool, message_id=OTHER_POLL)
    votes = pool.documents("poll_votes")
    asyncio.run(votes.write({"message_id": POLL_ID, "user_id": 5, "option_idx": 99}))
    asyncio.run(votes.write({"message_id": OTHER_POLL, "user_id": 5, "option_idx": 0}))

    assert _counts(pool) == [0, 0]


def test_options_are_read_from_a_list_or_from_legacy_text():
    assert polls._options_from_row({"options": ["Yes", "No"]}) == ["Yes", "No"]
    assert polls._options_from_row({"options": '["Yes", "No"]'}) == ["Yes", "No"]
    assert polls._options_from_row({"options": None}) == []


def test_the_legacy_json_file_migrates_once(monkeypatch, tmp_path):
    pool = FakePool()
    monkeypatch.chdir(tmp_path)
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "polls.json").write_text(json.dumps({
        str(POLL_ID): {
            "question": "Tea or coffee?",
            "options": ["Tea", "Coffee"],
            "votes": [[11, 12], [13]],
            "closed": False,
            "author_id": 1,
            "guild_id": GUILD,
            "channel_id": 500,
        },
    }), encoding="utf-8")

    cog = polls.Polls(_bot(pool))
    asyncio.run(cog._migrate_json())

    assert not (tmp_path / "data" / "polls.json").exists()
    assert (tmp_path / "data" / "polls.json.migrated").exists()
    assert _counts(pool) == [2, 1]
    assert asyncio.run(pool.documents("polls").read_one({"message_id": POLL_ID}))["closed"] == 0

    # Running again is a no-op: the file is gone and nothing is duplicated.
    asyncio.run(cog._migrate_json())
    assert _counts(pool) == [2, 1]


def test_the_sqlite_tables_serve_the_same_votes(monkeypatch):
    async def scenario():
        connection = await aiosqlite.connect(":memory:")
        pool = SQLitePool(connection)
        for statement in SQLITE_SCHEMA:
            await pool.execute(statement)
        await pool.documents("polls").write({
            "message_id": POLL_ID,
            "guild_id": GUILD,
            "channel_id": 500,
            "author_id": 1,
            "question": "Tea or coffee?",
            "options": ["Tea", "Coffee"],
            "closed": 0,
            "created_at": "2026-01-01T00:00:00+00:00",
        })
        return connection, pool

    monkeypatch.setattr(
        polls, "BlacklistManager",
        lambda: SimpleNamespace(is_guild_blacklisted=lambda gid: False),
    )
    connection, pool = asyncio.run(scenario())
    try:
        interaction = FakeInteraction()
        interaction.client = _bot(pool)
        asyncio.run(polls.cast_vote(interaction, POLL_ID, 1))

        row = asyncio.run(pool.fetchrow(
            "SELECT options FROM polls WHERE message_id = $1", POLL_ID
        ))
        vote = asyncio.run(pool.fetchrow(
            "SELECT option_idx FROM poll_votes WHERE message_id = $1 AND user_id = $2",
            POLL_ID, 99,
        ))
        assert json.loads(row["options"]) == ["Tea", "Coffee"]
        assert vote["option_idx"] == 1
        assert _counts(pool, POLL_ID) == [0, 1]
    finally:
        asyncio.run(connection.close())
