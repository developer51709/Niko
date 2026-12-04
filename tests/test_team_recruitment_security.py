"""Security tests for owner-only official Niko team recruitment APIs."""

import asyncio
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
from config.ids import OWNER_IDS
from webapp import app
from webapp import server as server_routes
from webapp import auth, runtime, staff  # noqa: E402
from webapp import runtime  # noqa: E402
from webapp.routes import team_recruitment_routes as routes


class _StaffDocuments:
    """staff_members as documents for the pool fakes in this module."""

    def __init__(self, pool):
        self.pool = pool

    @staticmethod
    def _matches(row, filter_doc):
        return all(row.get(key) == value for key, value in (filter_doc or {}).items())

    async def read(self, filter_doc=None, *, projection=None, sort=None, limit=None, skip=None):
        rows = [dict(row) for row in self.pool.staff.values() if self._matches(row, filter_doc)]
        return rows[: int(limit)] if limit is not None else rows

    async def read_one(self, filter_doc, projection=None):
        for row in self.pool.staff.values():
            if self._matches(row, filter_doc):
                return dict(row)
        return None

    async def update(self, filter_doc, update, *, upsert=False):
        self.pool.staff_written(dict(filter_doc), update)
        for row in self.pool.staff.values():
            if self._matches(row, filter_doc):
                row.update(update.get("$set") or {})
                return {"matched_count": 1, "modified_count": 1}
        if upsert:
            row = dict(filter_doc)
            row.update(update.get("$set") or {})
            self.pool.staff[row.get("user_id")] = row
            return {"matched_count": 0, "upserted_id": row.get("user_id")}
        return {"matched_count": 0, "modified_count": 0}


class _RecordingDocuments:
    """One recruitment table as documents, recording every write for a test."""

    def __init__(self, pool, name):
        self.name = name
        self.pool = pool
        self.documents = MongoDocuments(name, pool.collections.setdefault(name, Collection()))

    async def read(self, *args, **kwargs):
        return await self.documents.read(*args, **kwargs)

    async def read_one(self, filter_doc, projection=None):
        return await self.documents.read_one(filter_doc, projection)

    async def count(self, filter_doc=None):
        return await self.documents.count(filter_doc)

    async def write(self, document, *, key=None):
        result = await self.documents.write(document, key=key)
        self.pool.recruitment_written(self.name, document, None)
        return result

    async def update(self, filter_doc, update, *, upsert=False):
        result = await self.documents.update(filter_doc, update, upsert=upsert)
        self.pool.recruitment_written(self.name, filter_doc, update)
        return result

    async def delete(self, filter_doc, *, many=False):
        result = await self.documents.delete(filter_doc, many=many)
        self.pool.recruitment_written(self.name, filter_doc, None)
        return result


class _StaffPool:
    """A pool fake: staff_members plus the recruitment tables as documents."""

    def __init__(self):
        self.staff = {}
        self.staff_writes = []
        self.collections = {}
        self.recruitment_writes = []

    def documents(self, name):
        if name == "staff_members":
            return _StaffDocuments(self)
        return _RecordingDocuments(self, name)

    def staff_written(self, filter_doc, update):
        self.staff_writes.append((filter_doc, update))

    def recruitment_written(self, name, filter_doc, update):
        self.recruitment_writes.append((name, filter_doc, update))

    def seed_submission(self, review_status="pending", user_id="123",
                        opening_id="team-moderator"):
        # Straight to the collection: seeding is not a write the test observes.
        store = MongoDocuments(
            "staff_team_submissions",
            self.collections.setdefault("staff_team_submissions", Collection()),
        )
        asyncio.run(store.write({
            "opening_id": opening_id,
            "user_id": user_id,
            "answers": [],
            "receipt_id": "seeded",
            "submitted_at": "2026-10-14 12:00:00",
            "review_status": review_status,
            "reviewed_by": "42" if review_status != "pending" else None,
            "reviewed_at": "2026-10-14 12:00:00" if review_status != "pending" else None,
        }))
        self.recruitment_writes.clear()

    def submission(self, user_id="123", opening_id="team-moderator"):
        return asyncio.run(self.documents("staff_team_submissions").read_one(
            {"opening_id": opening_id, "user_id": user_id},
        ))


class StaffIdentityFallbackTests(unittest.TestCase):
    def test_staff_identity_fetches_user_when_user_cache_is_empty(self):
        fetched_ids = []

        class FakeBot:
            guilds = []

            def get_user(self, user_id):
                return None

            async def fetch_user(self, user_id):
                fetched_ids.append(user_id)
                return SimpleNamespace(
                    global_name="Team Display Name",
                    name="team_handle",
                    display_avatar=SimpleNamespace(url="https://cdn.example/staff-avatar.png"),
                )

        with patch.object(runtime, "_discord_bot", FakeBot()), patch.object(
            runtime, "run_on_bot_loop", side_effect=lambda awaitable: asyncio.run(awaitable)
        ), patch.dict(staff._staff_user_identity_cache, {}, clear=True):
            first_identity = staff._staff_identity("123456789")
            second_identity = staff._staff_identity("123456789")

        self.assertEqual([123456789], fetched_ids)
        for identity in (first_identity, second_identity):
            self.assertEqual("Team Display Name", identity["name"])
            self.assertEqual("team_handle", identity["username"])
            self.assertEqual("https://cdn.example/staff-avatar.png", identity["avatar_url"])


class TeamRecruitmentAuthorizationTests(unittest.TestCase):
    def test_eligibility_questions_are_staged_and_do_not_reveal_age_threshold(self):
        questions = routes._eligibility_questions()
        age_question = next(question for question in questions if question["id"] == "niko_age")
        self.assertNotIn("16", age_question["prompt"])
        self.assertEqual(
            [question["id"] for question in questions],
            ["eligibility_guidelines", "eligibility_confidentiality", "niko_age", "eligibility_availability"],
        )
        for role_key in routes.TEAM_ROLE_APPLICATIONS:
            combined = routes._opening_questions(role_key)
            self.assertEqual(combined[:len(questions)], questions)
            self.assertEqual(routes._application_id(role_key), f"team-{role_key}")

    def test_eligibility_validator_enforces_policy_without_showing_it_in_question(self):
        answers = {
            "eligibility_guidelines": "yes",
            "eligibility_confidentiality": "yes",
            "niko_age": "16",
            "eligibility_availability": "yes",
        }
        self.assertTrue(routes._is_eligible_answer_set(answers))
        self.assertTrue(routes._valid_eligibility(answers))
        answers["niko_age"] = "15"
        self.assertFalse(routes._valid_eligibility(answers))
        answers["niko_age"] = "16"
        answers["eligibility_guidelines"] = "no"
        self.assertFalse(routes._valid_eligibility(answers))

    def test_decision_messages_are_components_v2_and_role_specific(self):
        for role_key, next_steps in routes.APPROVAL_NEXT_STEPS.items():
            with self.subTest(role=role_key):
                view = routes._review_dm_view(role_key, "approved")
                self.assertIsInstance(view, routes.discord.ui.LayoutView)
                container = view.children[0]
                self.assertIsInstance(container, routes.discord.ui.Container)
                content = container.children[0].content
                self.assertIn("Welcome to the Niko team", content)
                self.assertIn(routes._role_label(role_key), content)
                self.assertTrue(all(step in content for step in next_steps))

        denied = routes._review_dm_view("moderator", "denied")
        denied_content = denied.children[0].children[0].content
        self.assertIn("won’t be moving forward", denied_content)
        self.assertIn("Please don’t be discouraged", denied_content)

    def test_review_assigns_role_sends_dm_then_saves_the_decision(self):
        events = []
        saved_updates = []

        class FakeRole:
            id = 123
            name = "Moderator"

        class FakeMember:
            def __init__(self):
                self.roles = []

            async def add_roles(self, role, *, reason):
                self.roles.append(role)
                events.append(("role", role.name, reason))

            async def remove_roles(self, role, *, reason):
                self.roles.remove(role)
                events.append(("rollback", role.name, reason))

        member = FakeMember()
        role = FakeRole()

        class FakeGuild:
            roles = [role]

            def get_role(self, role_id):
                return role if role_id == role.id else None

            def get_member(self, user_id):
                return member

        class FakeUser:
            async def send(self, *, view):
                events.append(("dm", view))

        class FakeBot:
            def get_user(self, user_id):
                self.requested_user_id = user_id
                return FakeUser()

            def get_guild(self, guild_id):
                return FakeGuild()

        class FakePool(_StaffPool):
            def __init__(self):
                super().__init__()
                self.seed_submission()

            def recruitment_written(self, name, filter_doc, update):
                super().recruitment_written(name, filter_doc, update)
                saved_updates.append(update)
                events.append(("saved", update))

            def staff_written(self, filter_doc, update):
                super().staff_written(filter_doc, update)
                events.append(("staff-saved", update))

        client = app.test_client()
        with client.session_transaction() as session:
            session["user"] = {"id": str(next(iter(OWNER_IDS)))}
            session["access_token"] = "test-token"
            session["token_exp"] = time.time() + 3600
            session["csrf_token"] = "test-csrf"

        with patch.object(auth, "_current_user_blacklist_entry", return_value=None), patch.object(
            routes, "_pool", return_value=FakePool()
        ), patch.object(routes, "_discord_bot", FakeBot()), patch.object(
            routes, "run_on_bot_loop", side_effect=lambda awaitable: asyncio.run(awaitable)
        ):
            response = client.post(
                "/api/staff/team-recruitment/team-moderator/submissions/123/review",
                json={"status": "approved"},
                headers={"X-CSRF-Token": "test-csrf"},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["review_status"], "approved")
        self.assertTrue(response.get_json()["dm_sent"])
        self.assertEqual(len([event for event in events if event[0] == "dm"]), 1)
        self.assertEqual(len(saved_updates), 1)
        self.assertEqual(saved_updates[0]["$set"]["review_status"], "approved")
        self.assertEqual(
            saved_updates[0]["$set"]["reviewed_by"], str(next(iter(OWNER_IDS)))
        )
        staff_update = [
            event[1]
            for event in events
            if isinstance(event, tuple) and event[0] == "staff-saved"
        ][0]
        self.assertEqual(staff_update["$set"]["role"], "moderator")
        self.assertEqual(staff_update["$set"]["assigned_by"], next(iter(OWNER_IDS)))
        self.assertEqual([event[0] for event in events], ["role", "staff-saved", "saved", "dm"])
        self.assertIn(role, member.roles)

    def test_review_keeps_approval_when_decision_dm_fails(self):
        events = []

        class FakeRole:
            id = 123
            name = "Moderator"

        class FakeMember:
            def __init__(self):
                self.roles = []

            async def add_roles(self, role, *, reason):
                self.roles.append(role)
                events.append("role-added")

            async def remove_roles(self, role, *, reason):
                self.roles.remove(role)
                events.append("role-removed")

        member = FakeMember()
        role = FakeRole()

        class FakeGuild:
            roles = [role]

            def get_role(self, role_id):
                return role if role_id == role.id else None

            def get_member(self, user_id):
                return member

        class FakeUser:
            async def send(self, *, view):
                events.append("dm-failed")
                raise routes.discord.Forbidden(response=None, message="DMs disabled")

        class FakeBot:
            cxn = object()

            def get_user(self, user_id):
                return FakeUser()

            def get_guild(self, guild_id):
                return FakeGuild()

        class FakePool(_StaffPool):
            def __init__(self):
                super().__init__()
                self.seed_submission()

            def recruitment_written(self, name, filter_doc, update):
                super().recruitment_written(name, filter_doc, update)
                events.append("review-saved")

            def staff_written(self, filter_doc, update):
                events.append("staff-saved")

        client = app.test_client()
        with client.session_transaction() as session:
            session["user"] = {"id": str(next(iter(OWNER_IDS)))}
            session["access_token"] = "test-token"
            session["token_exp"] = time.time() + 3600
            session["csrf_token"] = "test-csrf"

        with patch.object(auth, "_current_user_blacklist_entry", return_value=None), patch.object(
            routes, "_pool", return_value=FakePool()
        ), patch.object(routes, "_discord_bot", FakeBot()), patch.object(
            routes, "run_on_bot_loop", side_effect=lambda awaitable: asyncio.run(awaitable)
        ):
            response = client.post(
                "/api/staff/team-recruitment/team-moderator/submissions/123/review",
                json={"status": "approved"},
                headers={"X-CSRF-Token": "test-csrf"},
            )

        self.assertEqual(response.status_code, 200)
        body = response.get_json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["review_status"], "approved")
        self.assertEqual(body["previous_status"], "pending")
        self.assertFalse(body["unchanged"])
        self.assertFalse(body["dm_sent"])
        self.assertFalse(body["role_revoked"])
        self.assertEqual(events, ["role-added", "staff-saved", "review-saved", "dm-failed"])
        self.assertIn(role, member.roles)

    def test_staff_persistence_failure_rolls_back_new_discord_role(self):
        events = []

        class FakeRole:
            id = 123
            name = "Moderator"

        class FakeMember:
            def __init__(self):
                self.roles = []

            async def add_roles(self, role, *, reason):
                self.roles.append(role)
                events.append("role-added")

            async def remove_roles(self, role, *, reason):
                self.roles.remove(role)
                events.append("role-removed")

        member = FakeMember()
        role = FakeRole()

        class FakeGuild:
            roles = [role]

            def get_role(self, role_id):
                return role if role_id == role.id else None

            def get_member(self, user_id):
                return member

        class FakeBot:
            cxn = object()

            def get_guild(self, guild_id):
                return FakeGuild()

        class FakePool(_StaffPool):
            def __init__(self):
                super().__init__()
                self.seed_submission()

            def staff_written(self, filter_doc, update):
                events.append("staff-write-failed")
                raise RuntimeError("database unavailable")

        client = app.test_client()
        with client.session_transaction() as session:
            session["user"] = {"id": str(next(iter(OWNER_IDS)))}
            session["access_token"] = "test-token"
            session["token_exp"] = time.time() + 3600
            session["csrf_token"] = "test-csrf"

        with patch.object(auth, "_current_user_blacklist_entry", return_value=None), patch.object(
            routes, "_pool", return_value=FakePool()
        ), patch.object(routes, "_discord_bot", FakeBot()), patch.object(
            routes, "run_on_bot_loop", side_effect=lambda awaitable: asyncio.run(awaitable)
        ):
            response = client.post(
                "/api/staff/team-recruitment/team-moderator/submissions/123/review",
                json={"status": "approved"},
                headers={"X-CSRF-Token": "test-csrf"},
            )

        self.assertEqual(response.status_code, 502)
        self.assertEqual(events, ["role-added", "staff-write-failed", "role-removed"])
        self.assertEqual(member.roles, [])

    def test_approval_saves_staff_role_through_shared_pool(self):
        events = []

        class FakeRole:
            id = 123
            name = "Moderator"

        class FakeMember:
            roles = []

            async def add_roles(self, role, *, reason):
                self.roles.append(role)

        member = FakeMember()
        role = FakeRole()

        class FakeGuild:
            roles = [role]

            def get_role(self, role_id):
                return role if role_id == role.id else None

            def get_member(self, user_id):
                return member

        class FakeUser:
            async def send(self, *, view):
                events.append("dm")

        class FakeBot:
            def get_guild(self, guild_id):
                return FakeGuild()

            def get_user(self, user_id):
                return FakeUser()

        class FakePool(_StaffPool):
            def __init__(self):
                super().__init__()
                self.seed_submission()

            def recruitment_written(self, name, filter_doc, update):
                super().recruitment_written(name, filter_doc, update)
                events.append(("review-saved", update))

            def staff_written(self, filter_doc, update):
                events.append(("staff-saved", update))

        client = app.test_client()
        with client.session_transaction() as session:
            session["user"] = {"id": str(next(iter(OWNER_IDS)))}
            session["access_token"] = "test-token"
            session["token_exp"] = time.time() + 3600
            session["csrf_token"] = "test-csrf"

        with patch.object(auth, "_current_user_blacklist_entry", return_value=None), patch.object(
            routes, "_pool", return_value=FakePool()
        ), patch.object(routes, "_discord_bot", FakeBot()), patch.object(
            routes, "run_on_bot_loop", side_effect=lambda awaitable: asyncio.run(awaitable)
        ):
            response = client.post(
                "/api/staff/team-recruitment/team-moderator/submissions/123/review",
                json={"status": "approved"},
                headers={"X-CSRF-Token": "test-csrf"},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [event[0] if isinstance(event, tuple) else event for event in events],
            ["staff-saved", "review-saved", "dm"],
        )
        self.assertEqual(events[0][1]["$set"]["role"], "moderator")
        self.assertEqual(events[1][1]["$set"]["review_status"], "approved")
        self.assertIn(role, member.roles)

    def test_review_rolls_back_new_role_when_decision_dm_fails(self):
        events = []

        class FakeRole:
            id = 123
            name = "Moderator"

        class FakeMember:
            roles = []

            async def add_roles(self, role, *, reason):
                self.roles.append(role)
                events.append("role-added")

            async def remove_roles(self, role, *, reason):
                self.roles.remove(role)
                events.append("role-removed")

        member = FakeMember()
        role = FakeRole()

        class FakeGuild:
            roles = [role]

            def get_role(self, role_id):
                return role if role_id == role.id else None

            def get_member(self, user_id):
                return member

        class FakeUser:
            async def send(self, *, view):
                raise routes.discord.Forbidden(response=None, message="DMs disabled")

        class FakeBot:
            def get_user(self, user_id):
                return FakeUser()

            def get_guild(self, guild_id):
                return FakeGuild()

        class FakePool(_StaffPool):
            def __init__(self):
                super().__init__()
                self.seed_submission()

            def recruitment_written(self, name, filter_doc, update):
                super().recruitment_written(name, filter_doc, update)
                events.append("saved")

            def staff_written(self, filter_doc, update):
                events.append("staff-saved")

        client = app.test_client()
        with client.session_transaction() as session:
            session["user"] = {"id": str(next(iter(OWNER_IDS)))}
            session["access_token"] = "test-token"
            session["token_exp"] = time.time() + 3600
            session["csrf_token"] = "test-csrf"

        with patch.object(auth, "_current_user_blacklist_entry", return_value=None), patch.object(
            routes, "_pool", return_value=FakePool()
        ), patch.object(routes, "_discord_bot", FakeBot()), patch.object(
            routes, "run_on_bot_loop", side_effect=lambda awaitable: asyncio.run(awaitable)
        ):
            response = client.post(
                "/api/staff/team-recruitment/team-moderator/submissions/123/review",
                json={"status": "approved"},
                headers={"X-CSRF-Token": "test-csrf"},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["review_status"], "approved")
        self.assertFalse(response.get_json()["dm_sent"])
        self.assertEqual(events[:3], ["role-added", "staff-saved", "saved"])
        self.assertNotIn("role-removed", events)
        self.assertIn(role, member.roles)

    def test_review_denial_does_not_assign_a_team_role(self):
        events = []

        class FakeUser:
            async def send(self, *, view):
                events.append("dm")

        class FakeBot:
            def get_user(self, user_id):
                return FakeUser()

            def get_guild(self, guild_id):
                raise AssertionError("Denials must not look up or assign a staff role")

        class FakePool(_StaffPool):
            def __init__(self):
                super().__init__()
                self.seed_submission()

            def recruitment_written(self, name, filter_doc, update):
                super().recruitment_written(name, filter_doc, update)
                events.append("saved")

        client = app.test_client()
        with client.session_transaction() as session:
            session["user"] = {"id": str(next(iter(OWNER_IDS)))}
            session["access_token"] = "test-token"
            session["token_exp"] = time.time() + 3600
            session["csrf_token"] = "test-csrf"

        with patch.object(auth, "_current_user_blacklist_entry", return_value=None), patch.object(
            routes, "_pool", return_value=FakePool()
        ), patch.object(routes, "_discord_bot", FakeBot()), patch.object(
            routes, "run_on_bot_loop", side_effect=lambda awaitable: asyncio.run(awaitable)
        ):
            response = client.post(
                "/api/staff/team-recruitment/team-moderator/submissions/123/review",
                json={"status": "denied"},
                headers={"X-CSRF-Token": "test-csrf"},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(events, ["saved", "dm"])

    def test_review_denial_revokes_a_previous_approval(self):
        events = []

        class FakeRole:
            id = 123
            name = "Moderator"

        role = FakeRole()

        class FakeMember:
            roles = [role]

            async def remove_roles(self, one, *, reason):
                self.roles.remove(one)
                events.append("role-removed")

        member = FakeMember()

        class FakeGuild:
            roles = [role]

            def get_role(self, role_id):
                return role if role_id == role.id else None

            def get_member(self, user_id):
                return member

        class FakeUser:
            async def send(self, *, view):
                events.append("dm")

        class FakeBot:
            def get_guild(self, guild_id):
                return FakeGuild()

            def get_user(self, user_id):
                return FakeUser()

        class FakePool(_StaffPool):
            def __init__(self):
                super().__init__()
                self.seed_submission("approved")

            def recruitment_written(self, name, filter_doc, update):
                super().recruitment_written(name, filter_doc, update)
                events.append(("review-saved", update))

            def staff_written(self, filter_doc, update):
                events.append(("staff-cleared", update))

        client = app.test_client()
        with client.session_transaction() as session:
            session["user"] = {"id": str(next(iter(OWNER_IDS)))}
            session["access_token"] = "test-token"
            session["token_exp"] = time.time() + 3600
            session["csrf_token"] = "test-csrf"

        with patch.object(auth, "_current_user_blacklist_entry", return_value=None), patch.object(
            routes, "_pool", return_value=FakePool()
        ), patch.object(routes, "_discord_bot", FakeBot()), patch.object(
            routes, "run_on_bot_loop", side_effect=lambda awaitable: asyncio.run(awaitable)
        ):
            response = client.post(
                "/api/staff/team-recruitment/team-moderator/submissions/123/review",
                json={"status": "denied"},
                headers={"X-CSRF-Token": "test-csrf"},
            )

        self.assertEqual(response.status_code, 200)
        body = response.get_json()
        self.assertEqual(body["review_status"], "denied")
        self.assertEqual(body["previous_status"], "approved")
        self.assertFalse(body["unchanged"])
        self.assertTrue(body["role_revoked"])
        self.assertNotIn(role, member.roles)
        self.assertEqual([event for event in events if isinstance(event, str)], ["role-removed", "dm"])
        statements = [event[0] for event in events if isinstance(event, tuple)]
        self.assertIn("staff-cleared", statements)
        cleared = [
            event[1]
            for event in events
            if isinstance(event, tuple) and event[0] == "staff-cleared"
        ][0]
        self.assertEqual(cleared["$set"]["staff_status"], "former")
        self.assertEqual(
            cleared["$set"]["status_reason"], "Team application approval reversed"
        )
        saved = [
            event[1]
            for event in events
            if isinstance(event, tuple) and event[0] == "review-saved"
        ][0]
        self.assertEqual(saved["$set"]["review_status"], "denied")

    def test_repeating_a_recorded_decision_changes_nothing(self):
        events = []

        class FakeBot:
            def get_guild(self, guild_id):
                raise AssertionError("A repeated decision must not touch the Discord role")

            def get_user(self, user_id):
                raise AssertionError("A repeated decision must not send another DM")

        class FakePool(_StaffPool):
            def __init__(self):
                super().__init__()
                self.seed_submission("approved")

            def recruitment_written(self, name, filter_doc, update):
                super().recruitment_written(name, filter_doc, update)
                events.append("saved")

        client = app.test_client()
        with client.session_transaction() as session:
            session["user"] = {"id": str(next(iter(OWNER_IDS)))}
            session["access_token"] = "test-token"
            session["token_exp"] = time.time() + 3600
            session["csrf_token"] = "test-csrf"

        with patch.object(auth, "_current_user_blacklist_entry", return_value=None), patch.object(
            routes, "_pool", return_value=FakePool()
        ), patch.object(routes, "_discord_bot", FakeBot()), patch.object(
            routes, "run_on_bot_loop", side_effect=lambda awaitable: asyncio.run(awaitable)
        ):
            response = client.post(
                "/api/staff/team-recruitment/team-moderator/submissions/123/review",
                json={"status": "approved"},
                headers={"X-CSRF-Token": "test-csrf"},
            )

        self.assertEqual(response.status_code, 200)
        body = response.get_json()
        self.assertTrue(body["unchanged"])
        self.assertEqual(body["previous_status"], "approved")
        self.assertIsNone(body["dm_sent"])
        self.assertFalse(body["role_revoked"])
        self.assertEqual(events, [])

    def test_guild_administrator_cannot_manage_or_review_team_recruitment(self):
        endpoints = [
            ("get", "/api/staff/team-recruitment", None),
            ("post", "/api/staff/team-recruitment/opening/status", {"status": "closed"}),
            ("get", "/api/staff/team-recruitment/opening/submissions", None),
            (
                "post",
                "/api/staff/team-recruitment/opening/submissions/123/review",
                {"status": "approved"},
            ),
        ]

        def unexpected_database_access():
            raise AssertionError("A non-owner reached official recruitment data")

        with patch.object(auth, "_current_user_blacklist_entry", return_value=None), patch.object(
            routes, "_pool", side_effect=unexpected_database_access
        ):
            client = app.test_client()
            with client.session_transaction() as session:
                # Guild administrator claims must not grant owner-only authority.
                session["user"] = {
                    "id": "999999999999999999",
                    "guild_permissions": ["ADMINISTRATOR"],
                }
                session["access_token"] = "test-token"
                session["token_exp"] = time.time() + 3600
                session["csrf_token"] = "test-csrf"

            for method, path, payload in endpoints:
                with self.subTest(method=method, path=path):
                    response = getattr(client, method)(
                        path,
                        json=payload,
                        headers={"X-CSRF-Token": "test-csrf"} if method == "post" else None,
                    )
                    self.assertEqual(response.status_code, 403)
                    self.assertIn("owner", response.get_json()["error"].lower())

def test_suspended_staff_cannot_be_reapproved_until_the_hold_is_lifted():
    """An old application must not restore a role while a suspension is active."""
    writes = []

    class FakePool(_StaffPool):
        def __init__(self):
            super().__init__()
            self.staff[123] = {
                "user_id": 123,
                "role": "moderator",
                "staff_status": "suspended",
            }
            self.seed_submission()

        def recruitment_written(self, name, filter_doc, update):
            super().recruitment_written(name, filter_doc, update)
            writes.append((name, filter_doc, update))

    class FakeBot:
        def get_guild(self, guild_id):
            raise AssertionError("A suspended applicant must not receive a role")

    client = app.test_client()
    with client.session_transaction() as session:
        session["user"] = {"id": str(next(iter(OWNER_IDS)))}
        session["access_token"] = "test-token"
        session["token_exp"] = time.time() + 3600
        session["csrf_token"] = "test-csrf"

    with patch.object(auth, "_current_user_blacklist_entry", return_value=None), patch.object(
        routes, "_pool", return_value=FakePool()
    ), patch.object(routes, "_discord_bot", FakeBot()), patch.object(
        routes, "run_on_bot_loop", side_effect=lambda awaitable: asyncio.run(awaitable)
    ):
        response = client.post(
            "/api/staff/team-recruitment/team-moderator/submissions/123/review",
            json={"status": "approved"},
            headers={"X-CSRF-Token": "test-csrf"},
        )

    assert response.status_code == 409
    assert "suspended" in response.get_json()["error"].lower()
    assert writes == []


if __name__ == "__main__":
    unittest.main()
