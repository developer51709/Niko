"""Personal booster roles on the document API.

One record per member per guild, keyed by the pair. A member who boosts twice
keeps the record they already have, and clearing one member never touches
another -- or another guild's copy of the same user id.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import aiosqlite

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from cogs.system.boosters import (  # noqa: E402
    forget_booster_role,
    get_booster_role,
    guild_booster_roles,
    save_booster_role,
)
from database import SQLitePool  # noqa: E402
from database.documents import MongoDocuments  # noqa: E402
from mongo_fake import Collection  # noqa: E402

GUILD = 12
OTHER_GUILD = 13
MEMBER = 500
OTHER_MEMBER = 501
ROLE = 900

SQLITE_SCHEMA = """
CREATE TABLE booster_roles (
    guild_id INTEGER NOT NULL,
    user_id  INTEGER NOT NULL,
    role_id  INTEGER NOT NULL,
    PRIMARY KEY (guild_id, user_id)
)
"""


class FakePool:
    db_type = "mongodb"

    def __init__(self, documents=None):
        self.collection = Collection(documents)

    def documents(self, name):
        assert name == "booster_roles", name
        return MongoDocuments(name, self.collection)


def test_a_granted_role_reads_back_by_the_composite_pair():
    pool = FakePool()

    asyncio.run(save_booster_role(pool, GUILD, MEMBER, ROLE))

    row = asyncio.run(get_booster_role(pool, GUILD, MEMBER))
    assert row["guild_id"] == GUILD
    assert row["user_id"] == MEMBER
    assert row["role_id"] == ROLE
    # Another member, or the same member in another guild, has no record.
    assert asyncio.run(get_booster_role(pool, GUILD, OTHER_MEMBER)) is None
    assert asyncio.run(get_booster_role(pool, OTHER_GUILD, MEMBER)) is None


def test_regranting_replaces_the_single_record():
    pool = FakePool()

    asyncio.run(save_booster_role(pool, GUILD, MEMBER, ROLE))
    asyncio.run(save_booster_role(pool, GUILD, MEMBER, ROLE + 1))

    assert len(pool.collection.documents) == 1
    assert asyncio.run(get_booster_role(pool, GUILD, MEMBER))["role_id"] == ROLE + 1


def test_the_same_member_is_one_record_per_guild():
    pool = FakePool()

    asyncio.run(save_booster_role(pool, GUILD, MEMBER, ROLE))
    asyncio.run(save_booster_role(pool, OTHER_GUILD, MEMBER, ROLE + 2))

    assert len(pool.collection.documents) == 2
    assert asyncio.run(get_booster_role(pool, GUILD, MEMBER))["role_id"] == ROLE
    assert asyncio.run(get_booster_role(pool, OTHER_GUILD, MEMBER))["role_id"] == ROLE + 2


def test_forgetting_one_member_leaves_the_others():
    pool = FakePool()
    asyncio.run(save_booster_role(pool, GUILD, MEMBER, ROLE))
    asyncio.run(save_booster_role(pool, GUILD, OTHER_MEMBER, ROLE + 3))

    asyncio.run(forget_booster_role(pool, GUILD, MEMBER))

    assert asyncio.run(get_booster_role(pool, GUILD, MEMBER)) is None
    assert asyncio.run(get_booster_role(pool, GUILD, OTHER_MEMBER))["role_id"] == ROLE + 3
    # Forgetting a record that is already gone is not an error.
    asyncio.run(forget_booster_role(pool, GUILD, MEMBER))


def test_a_guild_lists_only_its_own_boosters():
    pool = FakePool()
    asyncio.run(save_booster_role(pool, GUILD, MEMBER, ROLE))
    asyncio.run(save_booster_role(pool, GUILD, OTHER_MEMBER, ROLE + 1))
    asyncio.run(save_booster_role(pool, OTHER_GUILD, MEMBER, ROLE + 2))

    rows = asyncio.run(guild_booster_roles(pool, GUILD))

    assert {row["user_id"] for row in rows} == {MEMBER, OTHER_MEMBER}
    assert all(row["guild_id"] == GUILD for row in rows)


def test_the_records_round_trip_on_sqlite():
    async def scenario():
        connection = await aiosqlite.connect(":memory:")
        try:
            pool = SQLitePool(connection)
            await pool.execute(SQLITE_SCHEMA)
            await save_booster_role(pool, GUILD, MEMBER, ROLE)
            await save_booster_role(pool, GUILD, OTHER_MEMBER, ROLE + 1)
            await forget_booster_role(pool, GUILD, MEMBER)
            rows = await pool.fetch(
                "SELECT guild_id, user_id, role_id FROM booster_roles"
            )
            return rows, await guild_booster_roles(pool, GUILD)
        finally:
            await connection.close()

    rows, listed = asyncio.run(scenario())
    assert [(row["guild_id"], row["user_id"], row["role_id"]) for row in rows] == [
        (GUILD, OTHER_MEMBER, ROLE + 1)
    ]
    assert [row["user_id"] for row in listed] == [OTHER_MEMBER]
