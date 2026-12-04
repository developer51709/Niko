"""Review-flow tests for server-managed staff applications.

The review endpoints read and write the application and response documents, so
these tests run them against an in-memory collection and check the stored
document rather than the SQL that used to write it.
"""

import asyncio
import contextlib
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from database.documents import MongoDocuments  # noqa: E402
from mongo_fake import Collection  # noqa: E402
from webapp import app  # noqa: E402
from webapp.routes import application_routes as routes  # noqa: E402
from webapp import server as server_routes  # noqa: E402
from webapp import auth  # noqa: E402

REVIEW_URL = "/api/guild/123/applications/abc/submissions/123/review"
SUBMISSIONS_URL = "/api/guild/123/applications/abc/submissions"


class RecordedDocuments:
    """One table as documents, recording every write for the assertion."""

    def __init__(self, pool, name):
        self.name = name
        self.pool = pool
        self.store = MongoDocuments(name, pool.collections.setdefault(name, Collection()))

    async def read(self, *args, **kwargs):
        return await self.store.read(*args, **kwargs)

    async def read_one(self, filter_doc, projection=None):
        return await self.store.read_one(filter_doc, projection)

    async def count(self, filter_doc=None):
        return await self.store.count(filter_doc)

    async def write(self, document, *, key=None):
        result = await self.store.write(document, key=key)
        self.pool.writes.append((self.name, "write", document))
        return result

    async def update(self, filter_doc, update, *, upsert=False):
        result = await self.store.update(filter_doc, update, upsert=upsert)
        self.pool.writes.append((self.name, "update", dict(filter_doc)))
        return result

    async def delete(self, filter_doc, *, many=False):
        result = await self.store.delete(filter_doc, many=many)
        self.pool.writes.append((self.name, "delete", dict(filter_doc)))
        return result


class FakePool:
    """The application and its responses as documents."""

    def __init__(self, stored_status="pending"):
        self.collections = {}
        self.writes = []
        self.seed_application()
        self.seed_submission(stored_status=stored_status)

    def documents(self, name):
        return RecordedDocuments(self, name)

    def _store(self, name):
        return MongoDocuments(name, self.collections.setdefault(name, Collection()))

    def seed_application(self, application_id="abc", guild_id=123):
        asyncio.run(self._store("staff_applications").write({
            "id": application_id,
            "guild_id": guild_id,
            "role_id": "55",
            "title": "Moderator",
            "description": "Help us keep the server safe.",
            "questions": [],
            "eligible_role_ids": [],
            "status": "open",
            "created_by": "1",
            "created_at": "2026-10-14 12:00:00",
            "updated_at": "2026-10-14 12:00:00",
        }))

    def seed_submission(self, application_id="abc", user_id="123",
                        stored_status="pending", submitted_at="2026-10-14 12:00:00"):
        decided = stored_status != "pending"
        asyncio.run(self._store("staff_application_submissions").write({
            "application_id": application_id,
            "user_id": user_id,
            "answers": [],
            "receipt_id": f"receipt-{user_id}",
            "submitted_at": submitted_at,
            "review_status": stored_status,
            "reviewed_by": "42" if decided else None,
            "reviewed_at": "2026-10-14 12:00:00" if decided else None,
        }))
        self.writes.clear()

    def submission(self, application_id="abc", user_id="123"):
        return asyncio.run(self._store("staff_application_submissions").read_one(
            {"application_id": application_id, "user_id": user_id},
        ))


class StaffApplicationReviewTests(unittest.TestCase):
    def signed_in_client(self, guild_ids=("123",)):
        client = app.test_client()
        with client.session_transaction() as session:
            session["user"] = {"id": "4242"}
            session["access_token"] = "test-token"
            session["token_exp"] = time.time() + 3600
            session["csrf_token"] = "test-csrf"
        self.guild_ids = set(guild_ids)
        return client

    @contextlib.contextmanager
    def environment(self, pool):
        with contextlib.ExitStack() as stack:
            stack.enter_context(patch.object(auth, "_current_user_blacklist_entry", return_value=None))
            stack.enter_context(
                patch.object(auth, "managed_guild_ids", side_effect=lambda: self.guild_ids)
            )
            stack.enter_context(
                patch.object(
                    auth,
                    "_load_blacklist_manager",
                    return_value=SimpleNamespace(get_guild_entry=lambda guild_id: None),
                )
            )
            stack.enter_context(patch.object(routes, "_pool", return_value=pool))
            stack.enter_context(patch.object(routes, "_discord_bot", None))
            stack.enter_context(
                patch.object(routes, "run_on_bot_loop", side_effect=lambda awaitable: asyncio.run(awaitable))
            )
            yield

    def review(self, pool, status, guild_ids=("123",)):
        client = self.signed_in_client(guild_ids)
        with self.environment(pool):
            return client.post(
                REVIEW_URL,
                json={"status": status},
                headers={"X-CSRF-Token": "test-csrf"},
            )

    def test_approval_records_the_decision_with_the_previous_status(self):
        pool = FakePool(stored_status="pending")
        response = self.review(pool, "approved")

        self.assertEqual(response.status_code, 200)
        body = response.get_json()

        self.assertTrue(body["ok"])
        self.assertEqual(body["review_status"], "approved")
        self.assertEqual(body["previous_status"], "pending")
        self.assertFalse(body["unchanged"])
        self.assertEqual(body["reviewed_by"], "4242")
        stored = pool.submission()
        self.assertEqual(stored["review_status"], "approved")
        self.assertEqual(stored["reviewed_by"], "4242")
        self.assertTrue(stored["reviewed_at"])
        self.assertEqual([write[1] for write in pool.writes], ["update"])

    def test_denial_records_the_decision_without_touching_discord(self):
        pool = FakePool(stored_status="pending")
        response = self.review(pool, "denied")

        self.assertEqual(response.status_code, 200)
        body = response.get_json()
        self.assertEqual(body["review_status"], "denied")
        self.assertEqual(body["previous_status"], "pending")
        self.assertFalse(body["unchanged"])
        self.assertEqual(pool.submission()["review_status"], "denied")
        self.assertEqual([write[1] for write in pool.writes], ["update"])

    def test_a_revised_decision_overwrites_the_recorded_one(self):
        pool = FakePool(stored_status="approved")
        response = self.review(pool, "denied")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["previous_status"], "approved")
        self.assertFalse(response.get_json()["unchanged"])
        self.assertEqual(pool.submission()["review_status"], "denied")
        self.assertEqual(pool.submission()["reviewed_by"], "4242")

    def test_repeating_a_recorded_decision_writes_nothing(self):
        pool = FakePool(stored_status="approved")
        response = self.review(pool, "approved")

        self.assertEqual(response.status_code, 200)
        body = response.get_json()
        self.assertTrue(body["unchanged"])
        self.assertEqual(body["previous_status"], "approved")
        self.assertEqual(body["reviewed_by"], "42")
        self.assertEqual(body["reviewed_at"], "2026-10-14 12:00:00")
        self.assertEqual(pool.writes, [])
        self.assertEqual(pool.submission()["reviewed_at"], "2026-10-14 12:00:00")

    def test_unsupported_status_is_rejected(self):
        pool = FakePool(stored_status="pending")
        response = self.review(pool, "maybe")

        self.assertEqual(response.status_code, 400)
        self.assertEqual(pool.writes, [])

    def test_a_manager_without_guild_access_cannot_review(self):
        pool = FakePool(stored_status="pending")
        response = self.review(pool, "approved", guild_ids=())

        self.assertEqual(response.status_code, 403)
        self.assertEqual(pool.writes, [])

    def test_response_queue_keeps_pending_responses_first(self):
        pool = FakePool(stored_status="pending")
        pool.seed_submission(user_id="1", stored_status="approved",
                             submitted_at="2026-10-14 13:00:00")
        pool.seed_submission(user_id="2", stored_status="pending",
                             submitted_at="2026-10-14 11:00:00")
        client = self.signed_in_client()
        with self.environment(pool):
            response = client.get(SUBMISSIONS_URL)

        self.assertEqual(response.status_code, 200)
        queue = [
            (entry["user_id"], entry["review_status"])
            for entry in response.get_json()["submissions"]
        ]
        # Undecided responses lead the queue, newest first in each group.
        self.assertEqual(queue, [("123", "pending"), ("2", "pending"), ("1", "approved")])


if __name__ == "__main__":
    unittest.main()
