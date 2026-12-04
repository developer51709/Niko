"""Staff recruitment on the document API.

Covers the two recruitment stores end to end through their routes: guild
applications (JSON question lists, status changes, cascade delete) and the
official Niko team openings (seeded once, opened by the owner, one submission
per member with the answers stored as a list).
"""

from __future__ import annotations

import asyncio
import contextlib
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import aiosqlite

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from config.ids import OWNER_IDS  # noqa: E402
from database import SQLitePool  # noqa: E402
from database.documents import MongoDocuments  # noqa: E402
from mongo_fake import Collection  # noqa: E402
from webapp import app  # noqa: E402
from webapp import auth  # noqa: E402
from webapp.routes import application_routes  # noqa: E402
from webapp.routes import team_recruitment_routes as team_routes  # noqa: E402

TABLES = (
    "staff_applications",
    "staff_application_submissions",
    "staff_team_openings",
    "staff_team_submissions",
)


class FakePool:
    db_type = "mongodb"

    def __init__(self):
        self.collections = {name: Collection() for name in TABLES}

    def documents(self, name):
        return MongoDocuments(name, self.collections[name])


class RecruitmentHarness(unittest.TestCase):
    def setUp(self):
        self.pool = FakePool()
        self.client = app.test_client()
        with self.client.session_transaction() as session:
            session["user"] = {"id": str(next(iter(OWNER_IDS))), "username": "Owner"}
            session["access_token"] = "test-token"
            session["token_exp"] = time.time() + 3600
            session["csrf_token"] = "test-csrf"

    @contextlib.contextmanager
    def environment(self):
        loop = lambda awaitable: asyncio.run(awaitable)  # noqa: E731
        with contextlib.ExitStack() as stack:
            stack.enter_context(
                patch.object(auth, "_current_user_blacklist_entry", return_value=None)
            )
            stack.enter_context(
                patch.object(auth, "managed_guild_ids", return_value={"123"})
            )
            stack.enter_context(
                patch.object(
                    auth,
                    "_load_blacklist_manager",
                    return_value=SimpleNamespace(get_guild_entry=lambda guild_id: None),
                )
            )
            for module in (application_routes, team_routes):
                stack.enter_context(patch.object(module, "_pool", return_value=self.pool))
                stack.enter_context(patch.object(module, "_discord_bot", None))
                stack.enter_context(patch.object(module, "run_on_bot_loop", side_effect=loop))
            stack.enter_context(patch.object(team_routes, "_member_exists", return_value=True))
            yield

    def post(self, path, payload=None):
        return self.client.post(
            path, json=payload or {}, headers={"X-CSRF-Token": "test-csrf"}
        )

    def store(self, name):
        return self.pool.documents(name)


APPLICATION = {
    "title": "Moderator",
    "description": "Keep the server friendly.",
    "role_id": "55",
    "questions": [
        {"id": "why", "prompt": "Why do you want this role?", "type": "paragraph", "required": True},
        {
            "id": "when",
            "prompt": "When are you available?",
            "type": "single_choice",
            "required": True,
            "options": ["Weekdays", "Weekends"],
        },
    ],
    "eligible_role_ids": ["55", "56"],
}


class GuildApplicationStoreTests(RecruitmentHarness):
    def test_questions_and_eligibility_round_trip_as_lists(self):
        with self.environment():
            created = self.post("/api/guild/123/applications", APPLICATION)
            listed = self.client.get("/api/guild/123/applications")

        self.assertEqual(created.status_code, 201)
        application_id = created.get_json()["application"]["id"]
        body = listed.get_json()
        self.assertEqual(len(body), 1)
        stored = body[0]
        self.assertEqual(stored["id"], application_id)
        self.assertEqual(stored["guild_id"], "123")
        self.assertEqual([question["id"] for question in stored["questions"]], ["why", "when"])
        self.assertEqual(stored["questions"][1]["options"], ["Weekdays", "Weekends"])
        self.assertEqual(stored["eligible_role_ids"], ["55", "56"])
        self.assertEqual(stored["submission_count"], 0)
        document = asyncio.run(self.store("staff_applications").read_one({"id": application_id}))
        self.assertIsInstance(document["questions"], list)
        self.assertIsInstance(document["eligible_role_ids"], list)

    def test_updates_and_status_changes_are_saved(self):
        with self.environment():
            application_id = self.post("/api/guild/123/applications", APPLICATION).get_json()[
                "application"
            ]["id"]
            updated = self.client.put(
                f"/api/guild/123/applications/{application_id}",
                json={**APPLICATION, "title": "Senior Moderator"},
                headers={"X-CSRF-Token": "test-csrf"},
            )
            closed = self.post(
                f"/api/guild/123/applications/{application_id}/status", {"status": "closed"}
            )
            public = self.client.get(f"/api/applications/123/{application_id}")

        self.assertEqual(updated.status_code, 200)
        self.assertEqual(updated.get_json()["application"]["title"], "Senior Moderator")
        self.assertEqual(closed.status_code, 200)
        self.assertEqual(closed.get_json()["status"], "closed")
        self.assertEqual(public.status_code, 410)
        document = asyncio.run(self.store("staff_applications").read_one({"id": application_id}))
        self.assertEqual(document["status"], "closed")
        self.assertTrue(document["updated_at"])

    def test_deleting_an_application_removes_its_responses(self):
        with self.environment():
            application_id = self.post("/api/guild/123/applications", APPLICATION).get_json()[
                "application"
            ]["id"]
            asyncio.run(self.store("staff_application_submissions").write({
                "application_id": application_id,
                "user_id": "9",
                "answers": [{"question_id": "why", "prompt": "Why?", "answer": "Because"}],
                "receipt_id": "receipt",
                "submitted_at": "2026-10-14 12:00:00",
                "review_status": "pending",
            }))
            deleted = self.client.delete(
                f"/api/guild/123/applications/{application_id}",
                headers={"X-CSRF-Token": "test-csrf"},
            )

        self.assertEqual(deleted.status_code, 200)
        self.assertEqual(asyncio.run(self.store("staff_applications").count()), 0)
        self.assertEqual(asyncio.run(self.store("staff_application_submissions").count()), 0)


class TeamOpeningStoreTests(RecruitmentHarness):
    def test_openings_are_seeded_once_and_can_be_opened_by_the_owner(self):
        with self.environment():
            team_routes._ensure_fixed_openings()
            team_routes._ensure_fixed_openings()
            documents = asyncio.run(self.store("staff_team_openings").read())
            opening_id = team_routes._application_id("moderator")
            before = team_routes._opening(opening_id)
            opened = self.post(
                f"/api/staff/team-recruitment/{opening_id}/status", {"status": "open"}
            )
            after = team_routes._opening(opening_id)

        self.assertEqual(len(documents), len(team_routes.TEAM_ROLE_APPLICATIONS))
        self.assertEqual(before["status"], "closed")
        self.assertEqual(
            [question["id"] for question in before["questions"]],
            [question["id"] for question in team_routes._opening_questions("moderator")],
        )
        self.assertEqual(opened.status_code, 200)
        self.assertEqual(after["status"], "open")

    def test_a_team_submission_is_stored_once_with_its_answers(self):
        answers = {
            "eligibility_guidelines": "yes",
            "eligibility_confidentiality": "yes",
            "niko_age": "19",
            "eligibility_availability": "yes",
        }
        for question in team_routes._role_questions("moderator"):
            answers[question["id"]] = "Answer for the role question."
        opening_id = team_routes._application_id("moderator")

        with self.environment():
            team_routes._ensure_fixed_openings()
            self.post(f"/api/staff/team-recruitment/{opening_id}/status", {"status": "open"})
            first = self.post(f"/api/team-recruitment/{opening_id}/submit", {"answers": answers})
            second = self.post(f"/api/team-recruitment/{opening_id}/submit", {"answers": answers})

        self.assertEqual(first.status_code, 201)
        self.assertEqual(second.status_code, 409)
        documents = asyncio.run(
            self.store("staff_team_submissions").read({"opening_id": opening_id})
        )
        self.assertEqual(len(documents), 1)
        stored = documents[0]
        self.assertEqual(stored["user_id"], str(next(iter(OWNER_IDS))))
        self.assertIsInstance(stored["answers"], list)
        self.assertEqual(len(stored["answers"]), 7)
        self.assertEqual(stored["review_status"], "pending")
        self.assertTrue(stored["submitted_at"])


SQLITE_SCHEMA = """
CREATE TABLE staff_applications (
    id TEXT PRIMARY KEY,
    guild_id INTEGER NOT NULL,
    role_id TEXT NOT NULL,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    questions TEXT NOT NULL DEFAULT '[]',
    eligible_role_ids TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'open',
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
)
"""


def test_questions_round_trip_on_sqlite():
    async def scenario():
        connection = await aiosqlite.connect(":memory:")
        try:
            pool = SQLitePool(connection)
            await pool.execute(SQLITE_SCHEMA)
            store = pool.documents("staff_applications")
            await store.write({
                "id": "abc",
                "guild_id": 123,
                "role_id": "55",
                "title": "Moderator",
                "description": "",
                "questions": [{"id": "why", "prompt": "Why?", "type": "paragraph"}],
                "eligible_role_ids": ["55"],
                "status": "open",
                "created_by": "1",
                "created_at": "2026-10-14 12:00:00",
                "updated_at": "2026-10-14 12:00:00",
            })
            return await store.read_one({"id": "abc"})
        finally:
            await connection.close()

    document = asyncio.run(scenario())
    assert document["questions"] == [{"id": "why", "prompt": "Why?", "type": "paragraph"}]
    assert document["eligible_role_ids"] == ["55"]
    assert document["guild_id"] == 123


if __name__ == "__main__":
    unittest.main()
