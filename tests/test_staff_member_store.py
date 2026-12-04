"""The staff roster on the document API.

One document per member, keyed by ``user_id``. Role assignment is an upsert that
never touches the public profile, and the suspension/former states keep the
assigned role for a later restoration while denying access.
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

import utils.safety.data_removal as removal  # noqa: E402
from cogs.staff import records  # noqa: E402
from database import SQLitePool  # noqa: E402
from database.documents import MongoDocuments  # noqa: E402
from mongo_fake import Collection  # noqa: E402

SQLITE_SCHEMA = """
CREATE TABLE staff_members (
    user_id     INTEGER PRIMARY KEY,
    role        TEXT NOT NULL,
    assigned_by INTEGER NOT NULL,
    assigned_at REAL NOT NULL,
    public_name TEXT,
    public_bio  TEXT,
    public_avatar_url TEXT,
    public_banner_url TEXT,
    public_links TEXT,
    public_visible INTEGER NOT NULL DEFAULT 1,
    staff_status TEXT NOT NULL DEFAULT 'active',
    status_reason TEXT,
    status_changed_by INTEGER,
    status_changed_at REAL
)
"""


class FakePool:
    db_type = "mongodb"

    def __init__(self):
        self.collections = {}

    def documents(self, name):
        return MongoDocuments(name, self.collections.setdefault(name, Collection()))

    async def execute(self, sql, *args):
        return None


def _bot(pool):
    return SimpleNamespace(cxn=pool, get_guild=lambda guild_id: None)


async def _seed(pool, user_id=10, role="moderator", status="active", **fields):
    await pool.documents("staff_members").write(
        {
            "user_id": user_id,
            "role": role,
            "assigned_by": 1,
            "assigned_at": 1,
            "staff_status": status,
            **fields,
        }
    )


def test_only_an_active_known_role_grants_access():
    async def scenario():
        pool = FakePool()
        await _seed(pool, 10)
        await _seed(pool, 11, role="support", status="suspended")
        await _seed(pool, 12, role="support", status="former")
        await _seed(pool, 13, role="not_a_real_role")
        bot = _bot(pool)
        return [
            await records.get_staff_role(bot, 10),
            await records.get_staff_role(bot, 11),
            await records.get_staff_role(bot, 12),
            await records.get_staff_role(bot, 13),
            await records.get_staff_role(bot, 99),
            await records.get_staff_record(bot, 10),
            await records.get_staff_record(bot, 11),
            await records.get_staff_record(bot, 12),
        ]

    assert asyncio.run(scenario()) == [
        "moderator",
        None,
        None,
        None,
        None,
        {"role": "moderator", "staff_status": "active"},
        {"role": "support", "staff_status": "suspended"},
        {"role": "support", "staff_status": "former"},
    ]


def test_assigning_a_role_creates_then_updates_without_erasing_the_profile():
    async def scenario():
        pool = FakePool()
        store = pool.documents("staff_members")
        await records.persist_staff_role(pool, 10, "moderator", 99)
        created = await store.read_one({"user_id": 10})

        await store.update(
            {"user_id": 10},
            {"$set": {"public_name": "Kit", "public_bio": "bio", "public_visible": 1}},
        )
        await records.persist_staff_role(pool, 10, "support", 98)
        updated = await store.read_one({"user_id": 10})
        return created, updated

    created, updated = asyncio.run(scenario())
    assert created["role"] == "moderator"
    assert created["assigned_by"] == 99
    assert created["staff_status"] == "active"
    assert created["status_reason"] is None
    assert "public_name" not in created

    assert updated["role"] == "support"
    assert updated["assigned_by"] == 98
    assert updated["public_name"] == "Kit"
    assert updated["public_bio"] == "bio"
    assert updated["public_visible"] == 1


def test_a_suspended_member_keeps_the_role_and_the_hold_can_be_lifted():
    async def scenario():
        pool = FakePool()
        await _seed(pool, 10, public_name="Kit")
        bot = _bot(pool)
        suspended = await records.set_staff_suspension(bot, 10, True, 5, "investigation")
        held = await pool.documents("staff_members").read_one({"user_id": 10})
        lifted = await records.set_staff_suspension(bot, 10, False, 5)
        restored = await pool.documents("staff_members").read_one({"user_id": 10})
        return suspended, held, lifted, restored

    suspended, held, lifted, restored = asyncio.run(scenario())
    assert suspended == "suspended"
    assert held["role"] == "moderator"
    assert held["staff_status"] == "suspended"
    assert held["status_reason"] == "investigation"
    assert held["status_changed_by"] == 5
    assert held["public_name"] == "Kit"

    assert lifted == "active"
    assert restored["staff_status"] == "active"
    assert restored["status_reason"] is None
    assert restored["role"] == "moderator"


def test_reassigning_a_suspended_member_keeps_the_suspension():
    async def scenario():
        pool = FakePool()
        await _seed(pool, 10, status="suspended")
        status = await records.persist_staff_role(pool, 10, "support", 99)
        stored = await pool.documents("staff_members").read_one({"user_id": 10})
        return status, stored

    status, stored = asyncio.run(scenario())
    assert status == "suspended"
    assert stored["role"] == "support"
    assert stored["staff_status"] == "suspended"


def test_demotion_marks_the_record_former_and_keeps_the_profile():
    async def scenario():
        pool = FakePool()
        await _seed(pool, 10, public_name="Kit", public_visible=1)
        status = await records.set_staff_role(_bot(pool), 10, None, 5, "left the team")
        stored = await pool.documents("staff_members").read_one({"user_id": 10})
        return status, stored

    status, stored = asyncio.run(scenario())
    assert status == "former"
    assert stored["role"] == "moderator"
    assert stored["staff_status"] == "former"
    assert stored["status_reason"] == "left the team"
    assert stored["public_name"] == "Kit"
    assert stored["public_visible"] == 1


def test_the_lifecycle_round_trips_on_sqlite():
    async def scenario():
        connection = await aiosqlite.connect(":memory:")
        try:
            pool = SQLitePool(connection)
            await pool.execute(SQLITE_SCHEMA)
            bot = _bot(pool)
            await records.persist_staff_role(pool, 10, "moderator", 99)
            await pool.documents("staff_members").update(
                {"user_id": 10}, {"$set": {"public_name": "Kit", "public_visible": 1}}
            )
            await records.set_staff_suspension(bot, 10, True, 5, "investigation")
            suspended = await pool.fetchrow(
                "SELECT role, staff_status, status_reason, public_name FROM staff_members "
                "WHERE user_id = $1",
                10,
            )
            await records.set_staff_suspension(bot, 10, False, 5)
            await records.set_staff_role(bot, 10, None, 5, "left the team")
            former = await pool.fetchrow(
                "SELECT role, staff_status, status_reason, public_name FROM staff_members "
                "WHERE user_id = $1",
                10,
            )
            return suspended, former
        finally:
            await connection.close()

    suspended, former = asyncio.run(scenario())
    assert dict(suspended) == {
        "role": "moderator",
        "staff_status": "suspended",
        "status_reason": "investigation",
        "public_name": "Kit",
    }
    assert dict(former) == {
        "role": "moderator",
        "staff_status": "former",
        "status_reason": "left the team",
        "public_name": "Kit",
    }


def test_the_data_removal_scrub_clears_the_public_profile_but_not_the_role(monkeypatch):
    async def no_music(user_id, errors):
        return None

    monkeypatch.setattr(removal, "_delete_music_data", no_music)

    async def scenario():
        pool = FakePool()
        store = pool.documents("staff_members")
        await _seed(
            pool,
            10,
            status="suspended",
            public_name="Kit",
            public_bio="bio",
            public_avatar_url="https://cdn.test/a.png",
            public_banner_url="https://cdn.test/b.png",
            public_links="[]",
            public_visible=1,
        )
        result = await removal.execute_account_deletion(pool, 10)
        return result, await store.read_one({"user_id": 10})

    result, document = asyncio.run(scenario())
    assert "staff_members:public_profile" in result["removed"]
    assert document["role"] == "moderator"
    assert document["staff_status"] == "suspended"
    assert document["public_name"] is None
    assert document["public_bio"] is None
    assert document["public_avatar_url"] is None
    assert document["public_banner_url"] is None
    assert document["public_links"] is None
    assert document["public_visible"] == 0
