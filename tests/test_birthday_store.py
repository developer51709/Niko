"""The birthday stores on the document API.

``birthday_users`` is keyed on ``user_id``, ``birthday_guilds`` on ``guild_id``
and ``birthday_state`` on ``key`` — one document each, so setting a birthday
twice updates it rather than adding a second one.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from cogs.social.birthdays import Birthdays  # noqa: E402
from database.documents import MongoDocuments  # noqa: E402
from mongo_fake import Collection  # noqa: E402


class FakePool:
    """One in-memory collection per name."""

    db_type = "mongodb"

    def __init__(self):
        self.collections = {}

    def documents(self, name):
        return MongoDocuments(name, self.collections.setdefault(name, Collection()))


def _cog(pool):
    # __init__ starts the daily loop, which needs a running bot; the store
    # helpers only need cxn.
    cog = Birthdays.__new__(Birthdays)
    cog.bot = SimpleNamespace(cxn=pool)
    return cog


def test_a_birthday_is_set_read_and_removed():
    pool = FakePool()
    cog = _cog(pool)

    asyncio.run(cog._db_set_user_birthday(7, "03-14"))

    assert asyncio.run(cog._db_get_user_birthday(7)) == "03-14"
    assert pool.collections["birthday_users"].documents[7]["birth_date"] == "03-14"

    asyncio.run(cog._db_set_user_birthday(7, "03-15"))
    assert len(pool.collections["birthday_users"].documents) == 1
    assert asyncio.run(cog._db_get_user_birthday(7)) == "03-15"

    asyncio.run(cog._db_remove_user_birthday(7))
    assert asyncio.run(cog._db_get_user_birthday(7)) is None


def test_all_birthdays_are_read_in_one_pass():
    pool = FakePool()
    cog = _cog(pool)
    asyncio.run(cog._db_set_user_birthday(7, "03-14"))
    asyncio.run(cog._db_set_user_birthday(8, "04-01"))

    rows = asyncio.run(cog._db_get_all_birthdays())

    assert {row["user_id"]: row["birth_date"] for row in rows} == {
        7: "03-14",
        8: "04-01",
    }


def test_a_partial_guild_config_keeps_the_other_setting():
    pool = FakePool()
    cog = _cog(pool)

    asyncio.run(cog._db_set_guild_config(11, channel_id=111))
    asyncio.run(cog._db_set_guild_config(11, role_id=222))

    assert asyncio.run(cog._db_get_guild_config(11)) == {
        "channel_id": 111,
        "role_id": 222,
    }
    assert len(pool.collections["birthday_guilds"].documents) == 1


def test_a_guild_without_config_returns_nothing():
    assert asyncio.run(_cog(FakePool())._db_get_guild_config(11)) == {}


def test_the_daily_run_state_is_one_document_keyed_last_run():
    pool = FakePool()
    cog = _cog(pool)

    asyncio.run(cog._db_set_last_run("2026-12-01"))
    asyncio.run(cog._db_set_last_run("2026-12-02"))

    assert asyncio.run(cog._db_get_last_run()) == "2026-12-02"
    assert list(pool.collections["birthday_state"].documents) == ["last_run"]
