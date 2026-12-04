"""VoiceMaster temporary channels on the document API.

One record per channel Niko created: the owner who may manage it, the guild it
belongs to, and when it was made. Ownership can move (claim, transfer) and the
record must disappear with the channel or with the guild's setup.
"""

from __future__ import annotations

import asyncio
import re
import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import aiosqlite

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from cogs.voicemaster.cog import VoiceMaster  # noqa: E402
from database import SQLitePool  # noqa: E402

SQLITE_SCHEMA = """
CREATE TABLE voicemaster_channels (
    channel_id  INTEGER PRIMARY KEY,
    owner_id    INTEGER NOT NULL,
    guild_id    INTEGER NOT NULL,
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE voicemaster_settings (
    guild_id INTEGER PRIMARY KEY, join_channel_id INTEGER, category_id INTEGER,
    default_name TEXT, default_limit INTEGER, default_bitrate INTEGER
)
"""


class FakeRole:
    """Hashable stand-in for a discord.Role (permission overwrites key on it)."""

    def __init__(self, role_id):
        self.id = role_id


class FakeChannel:
    def __init__(self, channel_id, guild, name="Lounge"):
        self.id = channel_id
        self.guild = guild
        self.name = name
        self.members = []
        self.user_limit = 0
        self.bitrate = 64000
        self.rtc_region = None
        self.permissions = {}
        self.delete = mock.AsyncMock()

    async def set_permissions(self, target, **kwargs):
        self.permissions[getattr(target, "id", target)] = kwargs

    def overwrites_for(self, _role):
        return SimpleNamespace(connect=True, view_channel=True)


class FakeGuild:
    def __init__(self, guild_id=55):
        self.id = guild_id
        self.channels = {}
        self.members = {}
        self.created = []
        self.create_voice_channel = mock.AsyncMock(side_effect=self._create)
        self.default_role = FakeRole("everyone")

    def _create(self, **kwargs):
        channel = FakeChannel(1000 + len(self.created), self, kwargs.get("name") or "Lounge")
        self.channels[channel.id] = channel
        self.created.append((channel, kwargs))
        return channel

    def get_channel(self, channel_id):
        return self.channels.get(int(channel_id))

    def get_member(self, user_id):
        return self.members.get(int(user_id))

    def add_member(self, member):
        self.members[int(member.id)] = member
        return member


class FakeMember:
    """Hashable like a real member, because permission overwrites key on it."""

    def __init__(self, guild, user_id, channel=None):
        self.id = user_id
        self.display_name = f"member-{user_id}"
        self.guild = guild
        self.voice = SimpleNamespace(channel=channel) if channel else None
        self.move_to = mock.AsyncMock()


def make_member(guild, user_id, channel=None):
    member = FakeMember(guild, user_id, channel)
    guild.add_member(member)
    return member


def _cog(pool):
    cog = VoiceMaster.__new__(VoiceMaster)
    cog.bot = SimpleNamespace(cxn=pool)
    cog._settings_cache = {}
    return cog


async def _run(scenario):
    connection = await aiosqlite.connect(":memory:")
    try:
        await connection.executescript(SQLITE_SCHEMA)
        pool = SQLitePool(connection)
        return await scenario(pool)
    finally:
        await connection.close()


def test_creating_a_channel_records_its_owner_and_guild():
    async def scenario(pool):
        guild = FakeGuild()
        member = make_member(guild, 500)
        cog = _cog(pool)
        await pool.execute(
            "INSERT INTO voicemaster_settings (guild_id, default_name) VALUES ($1, $2)",
            55, "{user}'s Channel",
        )
        channel = await cog._create_temp_channel(member)
        row = await pool.fetchrow(
            "SELECT channel_id, owner_id, guild_id, created_at FROM voicemaster_channels WHERE channel_id = $1",
            channel.id,
        )
        await cog._create_temp_channel(member)  # a second channel is its own record
        count = await pool.fetchval("SELECT COUNT(*) FROM voicemaster_channels")
        return channel, row, count

    channel, row, count = asyncio.run(_run(scenario))
    assert row["owner_id"] == 500 and row["guild_id"] == 55
    assert row["channel_id"] == channel.id
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", row["created_at"])
    assert datetime.strptime(row["created_at"], "%Y-%m-%d %H:%M:%S")
    assert count == 2


def test_is_channel_owner_reads_the_stored_owner():
    async def scenario(pool):
        await pool.execute(
            "INSERT INTO voicemaster_channels (channel_id, owner_id, guild_id) VALUES ($1, $2, $3)",
            11, 500, 55,
        )
        cog = _cog(pool)
        return (
            await cog.is_channel_owner(500, 11),
            await cog.is_channel_owner(501, 11),
            await cog.is_channel_owner(500, 12),
        )

    assert asyncio.run(_run(scenario)) == (True, False, False)


def test_a_free_channel_can_be_claimed_but_not_one_whose_owner_is_present():
    async def scenario(pool):
        guild = FakeGuild()
        channel = FakeChannel(11, guild)
        guild.channels[11] = channel
        claimer = make_member(guild, 600)
        absent_owner = FakeMember(guild, 500)
        present_owner = FakeMember(guild, 501, channel=channel)
        guild.add_member(absent_owner)
        guild.add_member(present_owner)
        cog = _cog(pool)

        await pool.execute(
            "INSERT INTO voicemaster_channels (channel_id, owner_id, guild_id) VALUES ($1, $2, $3)",
            11, 500, 55,
        )
        claimed = await cog.claim_channel(channel, claimer)
        after_first = await pool.fetchrow(
            "SELECT owner_id FROM voicemaster_channels WHERE channel_id = $1", 11
        )

        await pool.execute(
            "UPDATE voicemaster_channels SET owner_id = $1 WHERE channel_id = $2", 501, 11
        )
        refused = await cog.claim_channel(channel, claimer)
        after_second = await pool.fetchrow(
            "SELECT owner_id FROM voicemaster_channels WHERE channel_id = $1", 11
        )
        return claimed, after_first["owner_id"], refused, after_second["owner_id"], channel

    claimed, owner_after, refused, owner_kept, channel = asyncio.run(_run(scenario))
    assert claimed is True and owner_after == 600
    assert refused is False and owner_kept == 501
    assert channel.permissions[500] == {"overwrite": None} or 500 in channel.permissions


def test_cleanup_deletes_the_record_and_the_channel():
    async def scenario(pool):
        guild = FakeGuild()
        channel = FakeChannel(11, guild)
        cog = _cog(pool)
        await pool.execute(
            "INSERT INTO voicemaster_channels (channel_id, owner_id, guild_id) VALUES ($1, $2, $3)",
            11, 500, 55,
        )
        await cog._cleanup_empty_channel(channel)
        row = await pool.fetchrow(
            "SELECT channel_id FROM voicemaster_channels WHERE channel_id = $1", 11
        )
        return row, channel

    row, channel = asyncio.run(_run(scenario))
    assert row is None
    channel.delete.assert_awaited_once()


def test_cleanup_leaves_an_untracked_channel_alone():
    async def scenario(pool):
        guild = FakeGuild()
        channel = FakeChannel(11, guild)
        cog = _cog(pool)
        await cog._cleanup_empty_channel(channel)
        return channel

    channel = asyncio.run(_run(scenario))
    channel.delete.assert_not_awaited()


def test_reset_removes_only_that_guilds_channels():
    async def scenario(pool):
        guild = FakeGuild()
        other = FakeChannel(21, guild)
        mine = FakeChannel(22, guild)
        guild.channels[21] = other
        guild.channels[22] = mine
        await pool.execute(
            "INSERT INTO voicemaster_channels (channel_id, owner_id, guild_id) VALUES ($1, $2, $3)",
            21, 500, 77,
        )
        await pool.execute(
            "INSERT INTO voicemaster_channels (channel_id, owner_id, guild_id) VALUES ($1, $2, $3)",
            22, 500, 55,
        )
        cog = _cog(pool)
        ctx = SimpleNamespace(
            guild=guild,
            send=mock.AsyncMock(),
        )
        with mock.patch("cogs.voicemaster.cog.success", new=mock.AsyncMock()):
            await VoiceMaster.reset.callback(cog, ctx)
        rows = await pool.fetch("SELECT channel_id, guild_id FROM voicemaster_channels")
        return rows, other, mine

    rows, other, mine = asyncio.run(_run(scenario))
    assert [dict(row) for row in rows] == [{"channel_id": 21, "guild_id": 77}]
    mine.delete.assert_awaited_once()
    other.delete.assert_not_awaited()
