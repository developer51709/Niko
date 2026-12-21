"""Server backups: snapshots, premium gating, and free restoration.

Creating and updating a backup requires active premium for that server.
Restoring must never require premium: recovery after a deletion, nuke, or
compromised account cannot depend on buying a new subscription.
"""

from __future__ import annotations

import asyncio
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from database import _convert_query, _make_row, _serialize_args  # noqa: E402
from utils import server_backups as backups  # noqa: E402

GUILD = 700
OWNER = 99
TARGET = 800

SCHEMA = (
    "CREATE TABLE guild_backups ("
    "backup_id TEXT PRIMARY KEY, guild_id INTEGER NOT NULL, owner_id INTEGER NOT NULL, "
    "guild_name TEXT NOT NULL DEFAULT '', label TEXT NOT NULL DEFAULT '', "
    "summary TEXT NOT NULL DEFAULT '{}', snapshot TEXT NOT NULL DEFAULT '{}', "
    "created_at TEXT NOT NULL DEFAULT (datetime('now')), "
    "updated_at TEXT NOT NULL DEFAULT (datetime('now')))",
    "CREATE TABLE guild_profiles ("
    "guild_id INTEGER PRIMARY KEY, display_name TEXT, bio TEXT)",
    "CREATE TABLE warns ("
    "id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id INTEGER NOT NULL, "
    "user_id INTEGER, reason TEXT)",
    "CREATE TABLE premium_subscriptions ("
    "guild_id INTEGER PRIMARY KEY, status TEXT NOT NULL DEFAULT 'active', "
    "expires_at TEXT NOT NULL)",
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


# ── Fakes for capture ───────────────────────────────────────────────────────

class FakeAsset:
    def __init__(self, raw: bytes):
        self.raw = raw

    async def read(self):
        return self.raw


class FakeRole:
    def __init__(self, role_id, name, *, position=1, default=False, managed=False):
        self.id = role_id
        self.name = name
        self.position = position
        self.colour = SimpleNamespace(value=0x123456)
        self.permissions = SimpleNamespace(value=1024)
        self.hoist = True
        self.mentionable = False
        self.managed = managed
        self._default = default

    def is_default(self):
        return self._default


class FakeOverwrite:
    def pair(self):
        return SimpleNamespace(value=2048), SimpleNamespace(value=4)


class _RoleTarget:
    """Hashable stand-in for a role used as a permission-overwrite key."""

    def __init__(self, role_id, name):
        self.id = role_id
        self.name = name


class FakeChannel:
    def __init__(self, channel_id, name, kind, *, category=None, overwrites=None):
        self.id = channel_id
        self.name = name
        self.type = SimpleNamespace(name=kind)
        self.category = category
        self.position = 2
        self.topic = "hello"
        self.nsfw = False
        self.slowmode_delay = 0
        self.overwrites = overwrites or {}


class FakeGuild:
    def __init__(self):
        self.id = GUILD
        self.name = "Old Server"
        self.description = None
        self.icon = FakeAsset(b"icon-bytes")
        self.roles = [
            FakeRole(1, "@everyone", default=True, position=0),
            FakeRole(2, "Members", position=1),
            FakeRole(3, "Niko", managed=True, position=2),
        ]
        category = FakeChannel(10, "General", "category")
        role_target = _RoleTarget(2, "Members")
        text = FakeChannel(11, "chat", "text", category=category, overwrites={role_target: FakeOverwrite()})
        self.channels = [category, text]
        self.emojis = [SimpleNamespace(name="party", animated=False, read=lambda: _bytes(b"emoji-bytes"))]
        self.stickers = [SimpleNamespace(name="wave", description="hi", tags="👋", read=lambda: _bytes(b"sticker-bytes"))]
        self.saved = []


async def _bytes(raw: bytes) -> bytes:
    return raw


# ── Fakes for restore ───────────────────────────────────────────────────────

class _CreatedRole:
    """Hashable stand-in for a role Discord created (real roles are hashable)."""

    def __init__(self, role_id, attributes):
        self.id = role_id
        self.__dict__.update(attributes)


class TargetGuild:
    def __init__(self):
        self.id = TARGET
        self.name = "New Server"
        # A fresh server normally has the bot role just above @everyone.
        self.me = SimpleNamespace(top_role=SimpleNamespace(position=1))
        self.roles = []
        self.channels = []
        self.created_roles = []
        self.created_channels = []
        self.created_categories = []
        self.created_emojis = []
        self.created_stickers = []
        self.icon_set = None
        self._next_id = 100

    def _id(self):
        self._next_id += 1
        return self._next_id

    async def create_role(self, **kwargs):
        role = _CreatedRole(self._id(), kwargs)
        self.created_roles.append(role)
        self.roles.append(role)
        return role

    async def edit_role_positions(self, positions, reason=None):
        self.positions = positions

    async def create_category(self, **kwargs):
        channel = SimpleNamespace(
            id=self._id(), type=SimpleNamespace(name="category"), **kwargs
        )
        self.created_categories.append(channel)
        self.channels.append(channel)
        return channel

    async def create_text_channel(self, **kwargs):
        channel = SimpleNamespace(id=self._id(), type=SimpleNamespace(name="text"), **kwargs)
        self.created_channels.append(channel)
        self.channels.append(channel)
        return channel

    async def create_voice_channel(self, **kwargs):
        channel = SimpleNamespace(id=self._id(), type=SimpleNamespace(name="voice"), **kwargs)
        self.created_channels.append(channel)
        self.channels.append(channel)
        return channel

    async def create_custom_emoji(self, **kwargs):
        self.created_emojis.append(kwargs)
        return SimpleNamespace(**kwargs)

    async def create_sticker(self, **kwargs):
        self.created_stickers.append(kwargs)
        return SimpleNamespace(**kwargs)

    async def edit(self, **kwargs):
        self.icon_set = kwargs


def _snapshot():
    return {
        "version": 1,
        "captured_at": "2026-12-21 00:00:00",
        "guild": {"id": str(GUILD), "name": "Old Server"},
        "icon": None,
        "roles": [
            backups.role_record(FakeRole(2, "Members", position=1)),
            backups.role_record(FakeRole(5, "Above Bot", position=99)),
        ],
        "channels": [
            backups.channel_record(FakeChannel(10, "General", "category")),
            backups.channel_record(FakeChannel(
                11, "chat", "text",
                category=FakeChannel(10, "General", "category"),
                overwrites={_RoleTarget(2, "Members"): FakeOverwrite()},
            )),
            backups.channel_record(FakeChannel(12, "voice", "voice")),
        ],
        "emojis": [{"name": "party", "animated": False,
                    "data": backups._b64(b"emoji-bytes")}],
        "stickers": [{"name": "wave", "description": "hi", "tags": "👋",
                      "data": backups._b64(b"sticker-bytes")}],
        "skipped": [],
        "documents": {
            "guild_profiles": [{"guild_id": GUILD, "display_name": "Niko", "bio": "hi"}],
            "warns": [{"id": 5, "guild_id": GUILD, "user_id": 7, "reason": "spam"}],
        },
    }


def test_capture_records_structure_and_skips_everyone_and_managed_roles():
    pool = FakePool()
    guild = FakeGuild()
    bot = SimpleNamespace(cxn=pool)
    snapshot = asyncio.run(backups.capture_snapshot(bot, guild))

    names = [role["name"] for role in snapshot["roles"]]
    assert names == ["Members"]
    kinds = {channel["name"]: channel["kind"] for channel in snapshot["channels"]}
    assert kinds == {"General": "category", "chat": "text"}
    text = next(channel for channel in snapshot["channels"] if channel["name"] == "chat")
    assert text["category"] == "General"
    assert text["overwrites"][0]["role_name"] == "Members"
    assert snapshot["emojis"][0]["name"] == "party"
    assert snapshot["stickers"][0]["name"] == "wave"
    summary = backups.snapshot_summary(snapshot)
    assert summary["roles"] == 1
    assert summary["channels"] == 2
    assert summary["emojis"] == 1
    assert summary["stickers"] == 1


def test_creating_and_updating_a_backup_requires_premium():
    pool = FakePool()
    guild = FakeGuild()
    bot = SimpleNamespace(cxn=pool)

    pool.set_premium(GUILD, active=False)
    try:
        asyncio.run(backups.create_backup(pool, bot, guild, owner_id=OWNER, label="before"))
    except backups.PremiumRequiredError:
        pass
    else:
        raise AssertionError("creating a backup must require premium")

    pool.set_premium(GUILD, active=True)
    created = asyncio.run(backups.create_backup(pool, bot, guild, owner_id=OWNER, label="before"))
    assert created["guild_id"] == str(GUILD)
    assert created["owner_id"] == str(OWNER)
    assert created["label"] == "before"
    assert created["summary"]["roles"] == 1

    stored = asyncio.run(backups.get_backup(pool, created["backup_id"]))
    assert stored["snapshot"]["guild"]["name"] == "Old Server"

    # Update is premium-gated too.
    pool.set_premium(GUILD, active=False)
    try:
        asyncio.run(backups.update_backup(pool, bot, stored, guild, label="after"))
    except backups.PremiumRequiredError:
        pass
    else:
        raise AssertionError("updating a backup must require premium")

    pool.set_premium(GUILD, active=True)
    updated = asyncio.run(backups.update_backup(pool, bot, stored, guild, label="after"))
    assert updated["backup_id"] == created["backup_id"]
    assert updated["label"] == "after"


def test_restore_works_without_premium_and_rebuilds_the_server():
    pool = FakePool()
    guild = FakeGuild()
    bot = SimpleNamespace(cxn=pool)

    # Has an active backup, then the subscription lapses before the disaster.
    pool.set_premium(GUILD, active=False)
    backup = asyncio.run(backups.save_backup(
        pool,
        backup_id="backup1",
        guild_id=GUILD,
        owner_id=OWNER,
        guild_name="Old Server",
        label="before nuke",
        snapshot=_snapshot(),
    ))
    stored = asyncio.run(backups.get_backup(pool, backup["backup_id"]))
    target = TargetGuild()

    report = asyncio.run(backups.restore_backup(pool, bot, stored, target))

    # No premium check blocked the restore. Roles are created below the bot's
    # role and ordered relative to each other, not by the old server's numbers.
    assert report["roles_created"] == 2
    assert [role.name for role in target.created_roles] == ["Members", "Above Bot"]
    assert not [item for item in report["skipped"] if item["kind"] == "role"]
    assert target.created_categories[0].name == "General"
    assert {channel.name for channel in target.created_channels} == {"chat", "voice"}
    chat = next(channel for channel in target.created_channels if channel.name == "chat")
    assert chat.category is target.created_categories[0]
    assert chat.overwrites, "role overwrite should map onto the recreated role"
    assert target.created_emojis[0]["name"] == "party"
    assert target.created_emojis[0]["image"] == b"emoji-bytes"
    assert target.created_stickers[0]["name"] == "wave"
    assert report["records_restored"] == 2

    # Niko's records moved to the new server id; the moderation record got a fresh id.
    profile = asyncio.run(pool.documents("guild_profiles").read_one({"guild_id": TARGET}))
    assert profile["display_name"] == "Niko"
    warn = asyncio.run(pool.documents("warns").read_one({"guild_id": TARGET}))
    assert warn["reason"] == "spam"
    assert warn["id"] != 5

    # Restoring the same backup again does not duplicate the warning.
    again = asyncio.run(backups.restore_backup(pool, bot, stored, target))
    assert again["records_restored"] == 1  # only the profile is rewritten
    assert len(asyncio.run(pool.documents("warns").read({"guild_id": TARGET}))) == 1


def test_backups_are_stored_per_owner_and_server():
    pool = FakePool()
    asyncio.run(backups.save_backup(
        pool, backup_id="one", guild_id=GUILD, owner_id=OWNER,
        guild_name="Old Server", label="", snapshot=_snapshot(),
    ))
    asyncio.run(backups.save_backup(
        pool, backup_id="two", guild_id=GUILD + 1, owner_id=OWNER + 1,
        guild_name="Someone Else", label="", snapshot=_snapshot(),
    ))
    mine = asyncio.run(backups.list_backups(pool, owner_id=OWNER))
    assert [row["backup_id"] for row in mine] == ["one"]
    assert "snapshot" not in mine[0]
    assert asyncio.run(backups.delete_backup(pool, "one")) is True
    assert asyncio.run(backups.list_backups(pool, owner_id=OWNER)) == []
