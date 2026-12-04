"""The bot owner can never be blacklisted.

Anti-abuse used to treat the owner like any other account: three strikes and
the account that runs the bot was blacklisted, which took the owner's own
dashboard and staff commands away from them. Recovering meant editing the
database by hand and restarting so the cached entry was dropped — with no way
back in while it lasted. These tests pin the exemption:

* the owner is never counted, struck or written to the blacklist,
* an entry that already targets the owner is cleared from the database and the
  cache the next time the cache loads, so no manual edit or restart is needed,
* a cache that still holds an owner entry cannot lock them out,
* everyone else is unaffected.
"""

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import database
from config.ids import OWNER_IDS, is_owner_id
from utils.moderation import abuse as abuse_detection
from utils.moderation.manager import BlacklistManager

OWNER = next(iter(OWNER_IDS))
OTHER = 424242424242424242


def _row(user_id, reason="spam"):
    return {
        "id": user_id,
        "reason": reason,
        "timestamp": 1.0,
        "added_by": None,
        "expires_at": None,
        "status": "active",
    }


class _UserDocuments:
    """The blacklist document store over the fake pool's user rows."""

    def __init__(self, pool):
        self.pool = pool

    @staticmethod
    def _matches(row, filter_doc):
        for key, value in (filter_doc or {}).items():
            if isinstance(value, dict):
                for operator, operand in value.items():
                    if operator != "$lte":
                        return False
                    actual = row.get(key)
                    if actual is None or actual > operand:
                        return False
                continue
            if row.get(key) != value:
                return False
        return True

    async def read(self, filter_doc=None, *, projection=None, sort=None, limit=None, skip=None):
        return [dict(row) for row in self.pool.user_rows if self._matches(row, filter_doc)]

    async def read_one(self, filter_doc, projection=None):
        rows = await self.read(filter_doc)
        return rows[0] if rows else None

    async def update(self, filter_doc, update, *, upsert=False):
        self.pool.writes.append(("update", dict(filter_doc), update))
        for row in self.pool.user_rows:
            if self._matches(row, filter_doc):
                row.update(update.get("$set") or {})
                return
        if upsert:
            row = dict(filter_doc)
            row.update(update.get("$set") or {})
            self.pool.user_rows.append(row)

    async def write(self, document, *, key=None):
        self.pool.writes.append(("write", dict(document)))
        self.pool.user_rows.append(dict(document))
        return {"id": document.get("id"), "created": True}

    async def delete(self, filter_doc, *, many=False):
        self.pool.writes.append(("delete", dict(filter_doc)))
        kept = [row for row in self.pool.user_rows if not self._matches(row, filter_doc)]
        removed = len(self.pool.user_rows) - len(kept)
        self.pool.user_rows = kept
        return removed


class _GuildDocuments(_UserDocuments):
    """The guild blacklist document store over the fake pool's guild rows."""

    async def read(self, filter_doc=None, *, projection=None, sort=None, limit=None, skip=None):
        return [dict(row) for row in self.pool.guild_rows if self._matches(row, filter_doc)]


class _StrikeDocuments:
    """The abuse strike document store over the fake pool's strike rows."""

    def __init__(self, pool):
        self.pool = pool

    @staticmethod
    def _matches(row, filter_doc):
        return all(row.get(key) == value for key, value in (filter_doc or {}).items())

    async def read_one(self, filter_doc, projection=None):
        for row in self.pool.strike_rows:
            if self._matches(row, filter_doc):
                return dict(row)
        return None

    async def update(self, filter_doc, update, *, upsert=False):
        self.pool.writes.append(("strike-update", dict(filter_doc), update))
        for row in self.pool.strike_rows:
            if self._matches(row, filter_doc):
                row.update(update.get("$set") or {})
                return {"matched_count": 1, "modified_count": 1, "upserted_id": None}
        if upsert:
            row = dict(filter_doc)
            row.update(update.get("$set") or {})
            self.pool.strike_rows.append(row)
            return {"matched_count": 0, "modified_count": 0, "upserted_id": "new"}
        return {"matched_count": 0, "modified_count": 0, "upserted_id": None}

    async def delete(self, filter_doc, *, many=False):
        self.pool.writes.append(("strike-delete", dict(filter_doc)))
        kept = [
            row for row in self.pool.strike_rows if not self._matches(row, filter_doc)
        ]
        removed = len(self.pool.strike_rows) - len(kept)
        self.pool.strike_rows = kept
        return removed


class _Pool:
    """Records the SQL a fake pool is asked to run."""

    def __init__(self, user_rows=(), guild_rows=(), strike_rows=()):
        self.user_rows = list(user_rows)
        self.guild_rows = list(guild_rows)
        self.strike_rows = list(strike_rows)
        self.statements = []
        self.writes = []

    def documents(self, name):
        if name == "blacklist_guilds":
            return _GuildDocuments(self)
        if name == "abuse_strikes":
            return _StrikeDocuments(self)
        assert name == "blacklist_users", name
        return _UserDocuments(self)

    async def execute(self, sql, *args):
        self.statements.append((" ".join(sql.split()), args))

    async def fetch(self, sql, *args):
        self.statements.append((" ".join(sql.split()), args))
        if "blacklist_users" in sql:
            return list(self.user_rows)
        if "blacklist_guilds" in sql:
            return list(self.guild_rows)
        return []

    async def fetchrow(self, sql, *args):
        self.statements.append((" ".join(sql.split()), args))
        return None

    def ran(self, fragment):
        return [args for sql, args in self.statements if fragment in sql]


class OwnerExemptionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._previous_pool = database._shared_pool
        self._previous_manager = BlacklistManager._instance
        BlacklistManager._instance = None
        abuse_detection._requests.clear()
        self.addCleanup(self._restore)

    def _restore(self):
        database._shared_pool = self._previous_pool
        BlacklistManager._instance = self._previous_manager
        abuse_detection._requests.clear()

    def _install(self, pool):
        database._shared_pool = pool
        BlacklistManager._instance = None
        return pool

    async def test_the_owner_is_never_counted_by_anti_abuse(self):
        pool = self._install(_Pool())

        for _ in range(20):
            result = await abuse_detection.record_request(OWNER, reason="spamming commands")

        self.assertFalse(result["abuse"])
        self.assertFalse(result["blacklisted"])
        self.assertEqual(pool.statements, [], "the owner path must not touch the database")
        self.assertNotIn(OWNER, abuse_detection._requests)

    async def test_the_owner_cannot_be_added_to_the_blacklist(self):
        pool = self._install(_Pool())
        manager = BlacklistManager()

        self.assertFalse(await manager.add_user(OWNER, reason="test", added_by=OWNER))
        self.assertEqual(
            [write for write in pool.writes if write[1].get("id") == OWNER], []
        )
        self.assertIsNone(manager.get_user_entry(OWNER))
        self.assertFalse(manager.is_user_blacklisted(OWNER))

    async def test_an_owner_strike_is_skipped(self):
        pool = self._install(_Pool())

        result = await BlacklistManager().register_abuse_strike(OWNER, reason="spamming")

        self.assertEqual(result, {"strikes": 0, "blacklisted": False,
                                  "permanent": False, "expires_at": None})
        self.assertEqual(pool.writes, [])
        self.assertEqual(
            [write for write in pool.writes if write[0].startswith("strike")], []
        )

    async def test_an_existing_owner_row_is_cleared_when_the_cache_loads(self):
        pool = self._install(_Pool(
            user_rows=[_row(OWNER, "Automated anti-abuse: spamming commands (strike 3/3)."),
                       _row(OTHER)],
        ))
        manager = BlacklistManager()

        await manager.load()

        self.assertIsNone(manager.get_user_entry(OWNER))
        self.assertIsNotNone(manager.get_user_entry(OTHER))
        self.assertIn(("delete", {"id": OWNER}), pool.writes)
        self.assertNotIn(("delete", {"id": OTHER}), pool.writes)

    async def test_existing_owner_strikes_are_cleared_too(self):
        pool = self._install(_Pool(strike_rows=[
            {"user_id": OWNER, "strikes": 3, "updated_at": 1.0},
            {"user_id": OTHER, "strikes": 1, "updated_at": 1.0},
        ]))

        await BlacklistManager().load()

        self.assertEqual([row["user_id"] for row in pool.strike_rows], [OTHER])
        self.assertIn(("strike-delete", {"user_id": OWNER}), pool.writes)

    async def test_a_cached_owner_entry_cannot_lock_them_out(self):
        self._install(_Pool())
        manager = BlacklistManager()
        manager.blacklist["users"] = [_row(OWNER, "stale")]

        self.assertIsNone(manager.get_user_entry(OWNER))
        self.assertFalse(manager.is_user_blacklisted(OWNER))

    async def test_everyone_else_still_gets_struck(self):
        self._install(_Pool())

        with patch.object(abuse_detection, "MAX_REQUESTS_PER_WINDOW", 2):
            results = [
                await abuse_detection.record_request(OTHER, reason="spamming commands")
                for _ in range(3)
            ]

        self.assertFalse(results[0]["abuse"])
        self.assertTrue(results[-1]["abuse"])
        self.assertTrue(results[-1]["blacklisted"])
        self.assertEqual(results[-1]["strikes"], 1)

    def test_the_helper_matches_the_configured_owners(self):
        self.assertTrue(is_owner_id(OWNER))
        self.assertTrue(is_owner_id(str(OWNER)))
        self.assertFalse(is_owner_id(OTHER))
        self.assertFalse(is_owner_id(None))


if __name__ == "__main__":
    unittest.main()
