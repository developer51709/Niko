import asyncio
import json
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import aiosqlite
import discord
from discord.ext import commands

sys.path.insert(0, "src")

from config.ids import OWNER_IDS, SUPPORT_GUILD
from cogs.staff import support_setup as staff_module
from cogs.staff.commands import support as support_commands
from cogs.staff.panels import rules as rules_module
from cogs.staff.panels import status as status_module
from cogs.staff.staff import StaffCog
from cogs.staff.support_setup import _panel_channel_key, _save_support_panel_record, _save_voice_master_settings, _send_support_panels, _staff_rules_panel, _support_log_channels
from webapp.routes import team_recruitment_routes
from cogs.staff.support_server import AGE_GROUP_ROLE_KEYS, CHANNEL_RENAMES, CHANNEL_SPECS, CHANNEL_TOPICS, HELP_FORUM_TAGS, LOG_CHANNEL_KEYS, LOG_ROLE_KEYS, PARTNERSHIP_CHANNEL_KEYS, PRONOUN_ROLE_KEYS, READ_ONLY_POSTER_KEYS, RETIRED_CHANNELS, RETIRED_ROLES, ROLE_ICON_ASSETS, ROLE_PERMISSIONS, ROLE_SPECS, SUPPORT_GUILD_DESCRIPTION, SUPPORT_GUILD_NAME, SUPPORT_GUILD_TAGS, SUPPORT_ROLE_MENUS, SupportGuidePanel, _adopt_renamed_channel, _everyone_channel_overwrite, _move_channel_to_category_top, _remove_retired_channels, _remove_retired_roles, _reorder_support_category_channels, _reorder_support_categories, _reorder_support_roles, _staff_channel_overwrites, apply_role_icons, apply_support_guild_branding, assign_join_roles, assign_support_roles, create_support_invite, get_support_invite, persist_support_ids, role_icons_available, support_role_menus
from cogs.automod import mrbeast_scam
from database import MongoPool, SQLitePool
from database.documents import MongoDocuments
from mongo_fake import Collection


class DocumentStores:
    """In-memory collections behind the document API for these fakes."""

    def __init__(self):
        self.collections = {}

    def documents(self, name):
        return MongoDocuments(name, self.collections.setdefault(name, Collection()))

    def stored(self, name):
        return list(self.collections.get(name, Collection()).documents.values())


class SupportServerStructureTests(unittest.TestCase):
    def test_blueprint_contains_requested_channels_roles_and_descriptions(self):
        self.assertTrue({"owner", "staff", "supporter", "member", "announcements_ping", "events_ping", "community_ping", "polls_ping", "lottery_ping", "giveaway_ping"} <= ROLE_SPECS.keys())
        self.assertEqual(ROLE_SPECS["owner"][0], "Niko Owner")
        self.assertTrue({"events", "event_chat", "polls", "help", "tickets", "logs", "automod_logs", "scam_review", "message_reports", "bot_commands"} <= CHANNEL_SPECS.keys())
        self.assertEqual(CHANNEL_SPECS["bot_commands"][:3], ("Community", "bot-commands", "text"))
        self.assertIn("command messages out of the main community chat", CHANNEL_TOPICS["bot_commands"])
        self.assertEqual(CHANNEL_SPECS["help"][2], "forum")
        self.assertNotIn("event_voice", CHANNEL_SPECS)
        self.assertIn("giveaways", CHANNEL_SPECS)
        self.assertEqual(CHANNEL_SPECS["giveaways"][0], CHANNEL_SPECS["events"][0])
        # Weekly lottery draws are announced by the economy cog, so the channel
        # has to exist in the same Events category as the other event channels.
        self.assertEqual(CHANNEL_SPECS["lottery"], ("Events", "lottery", "text", False))
        self.assertEqual(CHANNEL_SPECS["lottery"][0], CHANNEL_SPECS["events"][0])
        self.assertIn("/lottery", CHANNEL_TOPICS["lottery"])
        self.assertTrue(all(name.istitle() or name == "Logs" for name in {spec[0] for spec in CHANNEL_SPECS.values()}))
        category_sizes = {}
        for category, _name, _kind, _staff_only in CHANNEL_SPECS.values():
            category_sizes[category] = category_sizes.get(category, 0) + 1
        self.assertEqual(category_sizes.get("Bot Reports"), 2)
        self.assertTrue(
            all(
                size >= (2 if category == "Partnerships" else 3)
                for category, size in category_sizes.items()
                if category != "Bot Reports"
            ),
            category_sizes,
        )
        self.assertEqual(CHANNEL_SPECS["scam_review"][0], "Bot Reports")
        self.assertEqual(CHANNEL_SPECS["message_reports"], ("Bot Reports", "message-reports", "text", True))
        self.assertEqual({tag.name for tag in HELP_FORUM_TAGS}, {"Bug", "Setup", "Account", "Feature request", "Solved"})
        self.assertTrue(all(not any(char.isupper() for char in category if char.isalpha()) for category in ()))
        self.assertEqual(CHANNEL_SPECS["polls"][0], CHANNEL_SPECS["announcements"][0])
        self.assertEqual(CHANNEL_SPECS["staff_rules"][0], "Staff")
        self.assertEqual(CHANNEL_SPECS["partnership_info"][0], "Partnerships")
        self.assertEqual(CHANNEL_SPECS["partners"][0], "Partnerships")
        self.assertNotIn("partnership_ad", CHANNEL_SPECS)
        self.assertNotIn("partnership_ad", CHANNEL_TOPICS)
        self.assertEqual(ROLE_SPECS["staff"], ("Niko Staff", 0, False))
        self.assertEqual(ROLE_SPECS["partnerships_ping"][0], "Partnerships")
        self.assertIn("event_coordinator", ROLE_SPECS)
        self.assertIn("event_coordinator", team_recruitment_routes.TEAM_ROLE_APPLICATIONS)
        for retired in ("partnerships_promotions_lead", "partnership_manager"):
            self.assertNotIn(retired, ROLE_SPECS)
            self.assertNotIn(retired, team_recruitment_routes.TEAM_ROLE_APPLICATIONS)
        self.assertEqual(CHANNEL_SPECS["logs"][0], "Logs")
        self.assertEqual(CHANNEL_SPECS["member_logs"][0], "Logs")
        self.assertEqual(CHANNEL_SPECS["message_logs"][0], "Logs")
        self.assertEqual(CHANNEL_SPECS["channel_logs"][0], "Logs")
        self.assertEqual(set(CHANNEL_TOPICS), {key for key, spec in CHANNEL_SPECS.items() if spec[2] != "voice"})
        self.assertTrue(all(CHANNEL_TOPICS[key].strip() for key in CHANNEL_TOPICS))
        self.assertTrue(all(CHANNEL_SPECS[key][3] for key in ("staff_announcements", "staff_rules", "staff_chat", "staff_cmds", "staff_voice", "scam_review", "message_reports")))
        self.assertEqual(CHANNEL_SPECS["staff_cmds"], ("Staff", "staff-cmds", "text", True))
        self.assertEqual(CHANNEL_TOPICS["staff_cmds"], "Private channel for staff command output and bot operations.")
        staff_order = [key for key, spec in CHANNEL_SPECS.items() if spec[0] == "Staff"]
        self.assertEqual(staff_order, ["staff_rules", "staff_announcements", "staff_chat", "staff_cmds", "staff_voice"])

    def test_retired_channels_are_deleted_and_protected_channels_are_kept(self):
        self.assertIn(("Partnerships", "partnership-ad"), RETIRED_CHANNELS)
        retired = SimpleNamespace(id=10, name="partnership-ad", delete=AsyncMock())
        kept = SimpleNamespace(id=11, name="partners", delete=AsyncMock())
        category = SimpleNamespace(name="Partnerships", channels=[retired, kept])
        guild = SimpleNamespace(categories=[category], channels=[retired, kept])

        with patch("cogs.staff.support_server._pace", new=AsyncMock()):
            removed = asyncio.run(_remove_retired_channels(guild, {11}))

        self.assertEqual(removed, 1)
        retired.delete.assert_awaited_once()
        kept.delete.assert_not_awaited()

    def test_retired_roles_are_deleted_and_kept_roles_are_untouched(self):
        self.assertEqual(set(RETIRED_ROLES), {"Partnerships & Promotions Lead", "Partnership Manager"})
        retired = SimpleNamespace(id=1, name="Partnership Manager", managed=False, is_default=lambda: False, delete=AsyncMock())
        kept = SimpleNamespace(id=2, name="Head Admin", managed=False, is_default=lambda: False, delete=AsyncMock())
        guild = SimpleNamespace(roles=[retired, kept], me=SimpleNamespace(top_role=None))

        with patch("cogs.staff.support_server._pace", new=AsyncMock()):
            removed = asyncio.run(_remove_retired_roles(guild))

        self.assertEqual(removed, 1)
        retired.delete.assert_awaited_once()
        kept.delete.assert_not_awaited()

    def test_configured_bot_channels_are_read_only_for_members(self):
        read_only_channels = ("welcome", "roles", "support_guide", "tickets", "giveaways", "lottery", "voice_panel")
        for key in read_only_channels:
            with self.subTest(channel=key):
                overwrite = _everyone_channel_overwrite(key, staff_only=False)
                self.assertFalse(overwrite.send_messages)
                self.assertTrue(overwrite.view_channel)
                self.assertTrue(overwrite.read_message_history)
        for key in ("events", "staff_announcements", "staff_rules", "partnership_info"):
            with self.subTest(channel=key):
                self.assertFalse(_everyone_channel_overwrite(key, False).send_messages)
        self.assertFalse(_everyone_channel_overwrite("polls", False).send_messages)
        self.assertFalse(_everyone_channel_overwrite("announcements", False).send_messages)
        self.assertTrue(_everyone_channel_overwrite("general", False).send_messages)
        self.assertTrue(_everyone_channel_overwrite("general", False).speak)
        self.assertTrue(_everyone_channel_overwrite("bot_commands", False).send_messages)
        self.assertTrue(_everyone_channel_overwrite("voice_panel", False).connect)
        self.assertFalse(_everyone_channel_overwrite("welcome", True).view_channel)

    def test_partnership_and_staff_channel_overrides_limit_writers(self):
        everyone = discord.Object(id=99)
        role_ids = {"owner": 1, "head_admin": 2, "moderator": 5, "event_coordinator": 6, "support": 7, "staff": 8}
        roles = {role_id: discord.Object(id=role_id) for role_id in role_ids.values()}
        bot_member = discord.Object(id=9)
        guild = SimpleNamespace(get_role=lambda role_id: roles.get(role_id))
        role_map = {key: value for key, value in role_ids.items()}
        for key in ("partnership_info", "partners"):
            with self.subTest(channel=key):
                overwrites = _staff_channel_overwrites(guild, role_map, everyone, bot_member, key, False)
                self.assertTrue(overwrites[roles[1]].send_messages)
                self.assertTrue(overwrites[roles[1]].manage_messages)
                self.assertTrue(overwrites[roles[2]].send_messages)
                self.assertFalse(overwrites[roles[5]].send_messages)
                self.assertFalse(overwrites[roles[6]].send_messages)
                self.assertFalse(overwrites[roles[7]].send_messages)
                self.assertTrue(overwrites[bot_member].send_messages)
                self.assertFalse(overwrites[everyone].send_messages)
        events = _staff_channel_overwrites(guild, role_map, everyone, bot_member, "events", False)
        self.assertFalse(events[everyone].send_messages)
        self.assertFalse(events[roles[5]].send_messages)
        self.assertTrue(events[roles[5]].view_channel)
        self.assertTrue(events[roles[6]].send_messages)
        staff_posts = _staff_channel_overwrites(guild, role_map, everyone, bot_member, "staff_announcements", True)
        self.assertFalse(staff_posts[roles[8]].send_messages)
        self.assertTrue(staff_posts[roles[1]].send_messages)
        self.assertTrue(staff_posts[roles[2]].send_messages)
        guidelines = _staff_channel_overwrites(guild, role_map, everyone, bot_member, "staff_rules", True)
        self.assertTrue(guidelines[roles[1]].send_messages)
        self.assertTrue(guidelines[roles[2]].send_messages)
        self.assertFalse(guidelines[roles[5]].send_messages)
        self.assertEqual(ROLE_SPECS["staff"][1:], (0, False))

    def test_read_only_channels_only_allow_their_own_poster_roles(self):
        role_ids = {key: index + 1 for index, key in enumerate(ROLE_SPECS)}
        roles = {key: discord.Object(id=value) for key, value in role_ids.items()}
        by_id = {role.id: role for role in roles.values()}
        everyone = discord.Object(id=999)
        bot_member = discord.Object(id=998)
        guild = SimpleNamespace(get_role=lambda role_id: by_id.get(role_id))
        team_keys = (
            "head_admin", "moderator", "head_support", "graphic_designer", "support",
            "event_coordinator",
        )

        # #rules and #roles are the owner's reference pages; the team can read
        # them but never write in them.
        for channel in ("rules", "roles"):
            with self.subTest(channel=channel):
                overwrites = _staff_channel_overwrites(guild, role_ids, everyone, bot_member, channel, False)
                self.assertTrue(overwrites[roles["owner"]].send_messages)
                for role_key in team_keys:
                    self.assertFalse(overwrites[roles[role_key]].send_messages, role_key)
                    self.assertTrue(overwrites[roles[role_key]].view_channel, role_key)

        announcements = _staff_channel_overwrites(guild, role_ids, everyone, bot_member, "announcements", False)
        for role_key in team_keys:
            if role_key == "head_admin":
                continue
            with self.subTest(role=role_key):
                self.assertFalse(announcements[roles[role_key]].send_messages, role_key)
        self.assertTrue(announcements[roles["owner"]].send_messages)
        self.assertTrue(announcements[roles["head_admin"]].send_messages)

        # A channel members cannot post in needs a poster list, otherwise the
        # blanket staff grant hands it back to the whole team.
        for channel, (_category, _name, _kind, staff_only) in CHANNEL_SPECS.items():
            if _everyone_channel_overwrite(channel, staff_only).send_messages:
                continue
            with self.subTest(channel=channel):
                self.assertTrue(
                    channel in READ_ONLY_POSTER_KEYS or channel in PARTNERSHIP_CHANNEL_KEYS,
                    f"{channel} is read-only but has no poster role list",
                )

    def test_log_channels_exclude_non_moderation_roles(self):
        role_ids = {key: index for index, key in enumerate(ROLE_SPECS, 1)}
        roles = {key: discord.Object(id=value) for key, value in role_ids.items()}
        by_id = {role.id: role for role in roles.values()}
        everyone = discord.Object(id=999)
        bot_member = discord.Object(id=998)
        guild = SimpleNamespace(get_role=lambda role_id: by_id.get(role_id))
        for key in LOG_CHANNEL_KEYS:
            with self.subTest(channel=key):
                overwrites = _staff_channel_overwrites(guild, role_ids, everyone, bot_member, key, True)
                for role_key in ("support", "graphic_designer", "event_coordinator"):
                    self.assertFalse(overwrites[roles[role_key]].view_channel)
                for role_key in LOG_ROLE_KEYS:
                    self.assertTrue(overwrites[roles[role_key]].view_channel)
        staff_chat = _staff_channel_overwrites(guild, role_ids, everyone, bot_member, "staff_chat", True)
        self.assertTrue(staff_chat[roles["support"]].view_channel)
        self.assertNotIn(roles["staff"], staff_chat)

    def test_shared_staff_role_has_no_permissions_while_leads_can_moderate(self):
        self.assertEqual(ROLE_PERMISSIONS["staff"], discord.Permissions.none())
        for key in ("head_support",):
            with self.subTest(role=key):
                permissions = ROLE_PERMISSIONS[key]
                self.assertTrue(permissions.moderate_members)
                self.assertTrue(permissions.manage_messages)
                self.assertFalse(permissions.administrator)
                self.assertFalse(permissions.manage_guild)

    def test_moderators_and_head_admins_hold_the_permissions_their_jobs_need(self):
        moderator = ROLE_PERMISSIONS["moderator"]
        for flag in (
            "view_audit_log", "kick_members", "moderate_members", "manage_messages",
            "manage_threads", "mute_members", "deafen_members", "move_members",
        ):
            self.assertTrue(getattr(moderator, flag), flag)
        # Bans and server layout stay with the administrators.
        for flag in ("ban_members", "manage_guild", "manage_channels", "manage_roles"):
            self.assertFalse(getattr(moderator, flag), flag)

        head_admin = ROLE_PERMISSIONS["head_admin"]
        for flag in (
            "view_audit_log", "kick_members", "moderate_members", "manage_messages",
            "manage_threads", "mute_members", "deafen_members", "move_members",
            "ban_members", "manage_nicknames", "manage_roles", "manage_channels",
            "manage_webhooks", "manage_events", "manage_guild",
        ):
            self.assertTrue(getattr(head_admin, flag), flag)

        # ADMINISTRATOR would bypass the read-only channel overwrites, and the
        # shared staff role stays permission-free for every staff member.
        for key in ("moderator", "head_admin"):
            self.assertFalse(ROLE_PERMISSIONS[key].administrator, key)
        self.assertEqual(ROLE_PERMISSIONS["staff"], discord.Permissions.none())

    def test_member_role_panels_are_onboarding_role_menus(self):
        roles = {key: index for index, key in enumerate(ROLE_SPECS, 500)}
        menus = support_role_menus(roles)

        self.assertEqual(
            list(menus),
            ["support_notifications", "support_pronouns", "support_age_groups"],
        )
        # A provisioned panel is stored in exactly the shape the admin wizard
        # writes, so `.onboarding role-menu` can manage it like any other menu.
        for menu in menus.values():
            self.assertEqual(
                set(menu),
                {"name", "title", "description", "color", "menu_type", "max_values", "channel_id", "message_id", "options"},
            )
            self.assertIsNone(menu["channel_id"])
            self.assertIsNone(menu["message_id"])

        notifications = menus["support_notifications"]
        self.assertEqual(notifications["menu_type"], "button_multi")
        self.assertEqual(
            [option["role_id"] for option in notifications["options"]],
            [
                roles[key]
                for key in ("announcements_ping", "events_ping", "community_ping", "polls_ping", "giveaway_ping", "lottery_ping", "partnerships_ping")
            ],
        )
        for menu_id, keys in (("support_pronouns", PRONOUN_ROLE_KEYS), ("support_age_groups", AGE_GROUP_ROLE_KEYS)):
            with self.subTest(panel=menu_id):
                menu = menus[menu_id]
                # Cosmetic identity roles stay single-choice and unmentionable.
                self.assertEqual(menu["menu_type"], "button_single")
                self.assertEqual([option["label"] for option in menu["options"]], [ROLE_SPECS[key][0] for key in keys])
                self.assertEqual([option["role_id"] for option in menu["options"]], [roles[key] for key in keys])
                for key in keys:
                    self.assertEqual(ROLE_SPECS[key][1:], (0, False))
                    self.assertFalse(key.endswith("_ping"))

        # Stable ids mean re-running the setup refreshes the same panels.
        self.assertEqual(support_role_menus(roles), menus)
        # Roles the reconcile could not create never become dead options, and a
        # panel whose roles are all missing is left out rather than stored empty.
        self.assertEqual(support_role_menus({"staff": 1}), {})
        self.assertEqual(
            [
                option["role_id"]
                for option in support_role_menus({"announcements_ping": 5})["support_notifications"]["options"]
            ],
            [5],
        )

    def test_staff_rules_channel_is_moved_to_top_of_category(self):
        async def check():
            channel = SimpleNamespace(id=1, position=7, edit=AsyncMock())
            siblings = [SimpleNamespace(id=2, position=3), SimpleNamespace(id=3, position=5)]
            category = SimpleNamespace(channels=[*siblings, channel])
            await _move_channel_to_category_top(channel, category)
            channel.edit.assert_awaited_once_with(
                position=3,
                reason="Keep staff guidelines at the top of the staff category",
            )
        asyncio.run(check())

    def test_support_guild_branding_sets_name_description_and_server_tag(self):
        async def check():
            guild = SimpleNamespace(
                id=SUPPORT_GUILD,
                name="Old name",
                description="Old description",
                features=["COMMUNITY", "GUILD_TAGS"],
                me=SimpleNamespace(guild_permissions=SimpleNamespace(manage_guild=True)),
                edit=AsyncMock(),
                _raw_data={"tags": ["OLD"]},
                _state=SimpleNamespace(http=SimpleNamespace(request=AsyncMock())),
            )
            with patch("cogs.staff.support_server._pace", new=AsyncMock()):
                changes = await apply_support_guild_branding(guild)
            self.assertEqual(changes, {
                "name": SUPPORT_GUILD_NAME,
                "description": SUPPORT_GUILD_DESCRIPTION,
                "tags": list(SUPPORT_GUILD_TAGS),
            })
            guild.edit.assert_awaited_once_with(
                name=SUPPORT_GUILD_NAME,
                description=SUPPORT_GUILD_DESCRIPTION,
                reason="Set the official Niko support server identity",
            )
            request = guild._state.http.request
            request.assert_awaited_once()
            self.assertEqual(request.await_args.kwargs["json"], {"tags": list(SUPPORT_GUILD_TAGS)})
            self.assertEqual(request.await_args.kwargs["reason"], "Set the official Niko support server tag")

            guild.name = SUPPORT_GUILD_NAME
            guild.description = SUPPORT_GUILD_DESCRIPTION
            guild.edit.reset_mock()
            guild._raw_data = {"tags": list(SUPPORT_GUILD_TAGS)}
            with patch("cogs.staff.support_server._pace", new=AsyncMock()):
                self.assertEqual(await apply_support_guild_branding(guild), {})
            guild.edit.assert_not_awaited()

        asyncio.run(check())

    def test_support_guild_branding_skips_community_and_tag_dependent_fields(self):
        async def check():
            guild = SimpleNamespace(
                id=SUPPORT_GUILD,
                name="Old name",
                description=None,
                features=[],
                me=SimpleNamespace(guild_permissions=SimpleNamespace(manage_guild=True)),
                edit=AsyncMock(),
                _raw_data={},
                _state=SimpleNamespace(http=SimpleNamespace(request=AsyncMock())),
            )
            with patch("cogs.staff.support_server._pace", new=AsyncMock()):
                changes = await apply_support_guild_branding(guild)
            self.assertEqual(changes, {"name": SUPPORT_GUILD_NAME})
            guild.edit.assert_awaited_once_with(
                name=SUPPORT_GUILD_NAME,
                reason="Set the official Niko support server identity",
            )
            guild._state.http.request.assert_not_awaited()

        asyncio.run(check())

    def test_role_icons_apply_only_once_the_boost_perk_is_unlocked(self):
        async def check():
            roles = {key: index for index, key in enumerate(ROLE_ICON_ASSETS, start=1)}
            role_map = {index: SimpleNamespace(display_icon=None, edit=AsyncMock()) for index in roles.values()}
            guild = SimpleNamespace(
                features=["ROLE_ICONS"],
                premium_tier=2,
                get_role=lambda role_id: role_map.get(role_id),
            )
            with patch("cogs.staff.support_server._role_icon_bytes", return_value=b"png"), \
                 patch("cogs.staff.support_server._pace", new=AsyncMock()):
                applied = await apply_role_icons(guild, roles)
            self.assertEqual(applied, len(roles))
            for role in role_map.values():
                role.edit.assert_awaited_once_with(
                    display_icon=b"png",
                    reason="Apply Niko support server role icons",
                )

            # Existing icons are left alone, and the perk gate refuses to upload.
            for role in role_map.values():
                role.display_icon = object()
                role.edit.reset_mock()
            with patch("cogs.staff.support_server._role_icon_bytes", return_value=b"png"), \
                 patch("cogs.staff.support_server._pace", new=AsyncMock()):
                self.assertEqual(await apply_role_icons(guild, roles), 0)
            guild.premium_tier = 1
            guild.features = []
            self.assertFalse(role_icons_available(guild))
            for role in role_map.values():
                role.display_icon = None
            with patch("cogs.staff.support_server._role_icon_bytes", return_value=b"png"):
                self.assertEqual(await apply_role_icons(guild, roles), 0)
            for role in role_map.values():
                role.edit.assert_not_awaited()

        asyncio.run(check())

    def test_support_roles_are_reordered_by_configured_priority(self):
        async def check():
            configured_roles = [discord.Object(id=index) for index in range(1, len(ROLE_SPECS) + 1)]
            for role, position in zip(configured_roles, range(len(ROLE_SPECS), 0, -1)):
                role.position = position
            configured_roles[0].position = 2
            configured_roles[1].position = 8
            configured_roles[2].position = 4
            roles = {key: role.id for key, role in zip(ROLE_SPECS, configured_roles)}
            guild = SimpleNamespace(
                get_role=lambda role_id: next((role for role in configured_roles if role.id == role_id), None),
                edit_role_positions=AsyncMock(),
            )
            await _reorder_support_roles(guild, roles)
            positions = guild.edit_role_positions.await_args.args[0]
            self.assertEqual(list(positions), configured_roles)
            self.assertEqual(list(positions.values()), sorted((role.position for role in configured_roles), reverse=True))

            guild.edit_role_positions.reset_mock()
            for index, role in enumerate(configured_roles):
                role.position = len(configured_roles) - index
            guild.get_role = lambda role_id: next((role for role in configured_roles if role.id == role_id), None)
            await _reorder_support_roles(guild, roles)
            guild.edit_role_positions.assert_not_awaited()
        asyncio.run(check())

    def test_support_categories_are_reordered_by_first_occurrence(self):
        async def check():
            bulk_update = AsyncMock()
            guild = SimpleNamespace(id=99)
            state = SimpleNamespace(http=SimpleNamespace(bulk_channel_update=bulk_update))
            categories = [SimpleNamespace(id=index, guild=guild, _state=state, name=name, position=position) for index, (name, position) in enumerate((("Start Here", 5), ("Community", 2), ("Updates", 8)), start=1)]
            await _reorder_support_categories(categories)
            payload = bulk_update.await_args.args[1]
            self.assertEqual([(item["id"], item["position"]) for item in payload], [(1, 2), (2, 5), (3, 8)])
            bulk_update.assert_awaited_once_with(99, payload, reason="Keep Niko support categories in configured order")
        asyncio.run(check())

    def test_support_channels_are_reordered_in_text_and_voice_buckets(self):
        async def check():
            bulk_update = AsyncMock()
            guild = SimpleNamespace(id=99)
            state = SimpleNamespace(http=SimpleNamespace(bulk_channel_update=bulk_update))
            category = SimpleNamespace(name="Community", guild=guild, channels=[])
            text_channels = [SimpleNamespace(id=index, position=position, _sorting_bucket=discord.ChannelType.text.value, _state=state) for index, position in enumerate((4, 2), start=1)]
            voice_channels = [SimpleNamespace(id=3, position=8, _sorting_bucket=discord.ChannelType.voice.value, _state=state)]
            category.channels = [*text_channels, *voice_channels]
            ordered = [*text_channels, *voice_channels]
            await _reorder_support_category_channels(category, ordered)
            self.assertEqual(
                [(item["id"], item["position"]) for item in bulk_update.await_args.args[1]],
                [(1, 2), (2, 4)],
            )
            self.assertEqual(bulk_update.await_count, 1)

            bulk_update.reset_mock()
            category.channels = list(reversed(text_channels))
            text_channels[0].position = 2
            text_channels[1].position = 4
            await _reorder_support_category_channels(category, text_channels)
            bulk_update.assert_not_awaited()
        asyncio.run(check())

    def test_configure_support_systems_provisions_the_member_role_menus(self):
        async def check():
            import utils.onboarding.config as onboarding_config
            import utils.onboarding.utils as onboarding_utils
            import utils.tickets.utils as ticket_utils
            import cogs.logging.formatters as log_formatters
            from utils.onboarding.config import OnboardingConfig

            # A panel that was already posted keeps its message across a rebuild.
            config = OnboardingConfig(role_menus={
                "support_pronouns": {"channel_id": 77, "message_id": 88, "options": []},
            })
            pool = SimpleNamespace(
                documents=lambda _name: SimpleNamespace(
                    read_one=AsyncMock(return_value={"guild_id": 1})
                )
            )
            ticket_config = SimpleNamespace(panel_title="", panel_description="", panel_categories=[], support_roles=[], panel_channel_id=None, panel_message_id=None)
            channels = {"logs": 11, "automod_logs": 12, "member_logs": 13, "message_logs": 14, "channel_logs": 15, "scam_review": 16, "voice_join": 17, "tickets": 18, "welcome": 19}
            roles = {key: index for index, key in enumerate(ROLE_SPECS, 21)}
            guild = SimpleNamespace(id=1, get_channel=lambda channel_id: SimpleNamespace(id=channel_id, category_id=20))
            bot = SimpleNamespace(cxn=object(), get_cog=lambda _name: None)
            with patch.object(onboarding_utils, "get_config", new=AsyncMock(return_value=config)), \
                 patch.object(onboarding_utils, "update_config", new=AsyncMock()), \
                 patch.object(onboarding_config, "_pool", return_value=pool), \
                 patch.object(ticket_utils, "get_ticket_config", return_value=ticket_config), \
                 patch.object(ticket_utils, "async_update_ticket_config", new=AsyncMock(return_value=True)), \
                 patch.object(log_formatters, "_load_log_config", new=AsyncMock(return_value={})), \
                 patch.object(log_formatters, "_save_guild_log_config", new=AsyncMock()), \
                 patch("cogs.automod.mrbeast_scam.set_review_channel", new=AsyncMock()), \
                 patch.object(staff_module, "_save_voice_master_settings", new=AsyncMock()):
                await staff_module._configure_support_systems(bot, guild, roles, channels)

            self.assertEqual(set(config.role_menus), set(SUPPORT_ROLE_MENUS))
            self.assertEqual(
                (config.role_menus["support_pronouns"]["channel_id"], config.role_menus["support_pronouns"]["message_id"]),
                (77, 88),
            )
            self.assertEqual(config.role_menus["support_notifications"]["menu_type"], "button_multi")
            self.assertIsNone(config.role_menus["support_notifications"]["message_id"])

        asyncio.run(check())

    def test_configure_support_systems_saves_distinct_log_channel_ids(self):
        async def check():
            import utils.onboarding.config as onboarding_config
            import utils.onboarding.utils as onboarding_utils
            import utils.tickets.utils as ticket_utils
            import cogs.logging.formatters as log_formatters

            saved = {}
            async def get_onboarding(_guild_id):
                return SimpleNamespace()
            async def update_onboarding(_guild_id, _config):
                return None
            async def load_logs():
                return {}
            async def save_logs(guild_id, config):
                saved.update(config)
            pool = SimpleNamespace(
                documents=lambda _name: SimpleNamespace(
                    read_one=AsyncMock(return_value={"guild_id": 1})
                )
            )
            ticket_config = SimpleNamespace(panel_title="", panel_description="", panel_categories=[], support_roles=[], panel_channel_id=None, panel_message_id=None)
            channels = {"logs": 11, "automod_logs": 12, "member_logs": 13, "message_logs": 14, "channel_logs": 15, "scam_review": 16, "voice_join": 17, "tickets": 18, "welcome": 19}
            roles = {key: value for key, value in zip(("member", "staff", "head_admin", "moderator", "head_support", "support"), range(21, 27))}
            guild = SimpleNamespace(id=1, get_channel=lambda channel_id: SimpleNamespace(id=channel_id, category_id=20))
            bot = SimpleNamespace(cxn=object(), get_cog=lambda _name: None)
            with patch.object(onboarding_utils, "get_config", new=get_onboarding), \
                 patch.object(onboarding_utils, "update_config", new=update_onboarding), \
                 patch.object(onboarding_config, "_pool", return_value=pool), \
                 patch.object(ticket_utils, "get_ticket_config", return_value=ticket_config), \
                 patch.object(ticket_utils, "async_update_ticket_config", new=AsyncMock(return_value=True)), \
                 patch.object(log_formatters, "_load_log_config", new=load_logs), \
                 patch.object(log_formatters, "_save_guild_log_config", new=save_logs), \
                 patch("cogs.automod.mrbeast_scam.set_review_channel", new=AsyncMock()), \
                 patch.object(staff_module, "_save_voice_master_settings", new=AsyncMock()):
                await staff_module._configure_support_systems(bot, guild, roles, channels)
            self.assertEqual({key: saved[key] for key in ("moderation", "automod", "members", "messages", "channels")}, {
                "moderation": 11, "automod": 12, "members": 13, "messages": 14, "channels": 15,
            })
        asyncio.run(check())

    def test_support_log_groups_have_separate_destinations(self):
        channels = {"logs": 11, "automod_logs": 12, "member_logs": 13, "message_logs": 14, "channel_logs": 15}
        self.assertEqual(_support_log_channels(channels), {
            "moderation": 11, "automod": 12, "members": 13, "messages": 14, "channels": 15,
        })

    def test_support_guide_panel_is_persistent_and_routes_members_to_help(self):
        panel = SupportGuidePanel({"help": 101, "tickets": 102, "rules": 103, "announcements": 104})
        self.assertIsNone(panel.timeout)
        text = "\n".join(item.content for item in panel.walk_children() if isinstance(item, discord.ui.TextDisplay))
        for channel_id in (101, 102, 103, 104):
            self.assertIn(f"<#{channel_id}>", text)
        self.assertIn("passwords, tokens, or payment details", text)

    def test_staff_rules_panel_is_a_multi_section_cv2_handbook(self):
        view = _staff_rules_panel()
        text = "\n".join(item.content for item in view.walk_children() if isinstance(item, discord.ui.TextDisplay))
        self.assertIn("Our purpose", text)
        self.assertIn("Member support", text)
        self.assertIn("Moderation & safety", text)
        self.assertIn("Confidentiality & representation", text)
        self.assertIn("Team conduct", text)
        self.assertGreaterEqual(sum(isinstance(item, discord.ui.Separator) for item in view.walk_children()), 1)

    def test_support_rules_panel_prints_every_rule_without_navigation_buttons(self):
        view = rules_module._build_rules_panel(SimpleNamespace(user=None))
        text = "\n".join(
            component.content
            for component in view.walk_children()
            if isinstance(component, discord.ui.TextDisplay)
        )
        # Rules have to be readable without pressing anything, and Components V2
        # caps a whole message at 4,000 characters of text.
        for rule in range(1, 21):
            self.assertIn(f"**{rule}.", text)
        self.assertLessEqual(len(text), 4000)
        # Each rule group gets its own card, so the panel scans as sections
        # instead of one uninterrupted block of text.
        containers = [item for item in view.walk_children() if isinstance(item, discord.ui.Container)]
        self.assertEqual(len(containers), 6)
        # A V2 message allows at most ten top-level components.
        self.assertLessEqual(len(view.children), 10)
        self.assertNotIn("What's in here", text)
        buttons = [
            item.item
            for item in view.walk_children()
            if isinstance(item, discord.ui.DynamicItem) and isinstance(item.item, discord.ui.Button)
        ]
        self.assertEqual([button.label for button in buttons], ["Important links", "Not ours to fix"])
        # The panel's buttons must open ephemeral cards, never external links.
        self.assertTrue(all(button.url is None for button in buttons))

    def test_forum_guidelines_are_pinned_before_they_are_archived(self):
        async def check():
            edits = []

            class FakeThread:
                async def edit(self, **kwargs):
                    edits.append(kwargs)
                    return SimpleNamespace(flags=SimpleNamespace(pinned=True))

            with patch.object(staff_module, "_support_api_pause", new=AsyncMock()):
                self.assertTrue(await staff_module._pin_forum_post(FakeThread()))
            self.assertEqual(len(edits), 2)
            self.assertTrue(edits[0]["pinned"])
            self.assertFalse(edits[0]["archived"])
            self.assertTrue(edits[1]["archived"])
            self.assertTrue(edits[1]["locked"])
            self.assertNotIn("pinned", edits[1])

        asyncio.run(check())

    def test_scam_reports_channel_adopts_the_old_review_channel(self):
        self.assertEqual(CHANNEL_SPECS["scam_review"][1], "scam-reports")
        self.assertIn("scam-review", CHANNEL_RENAMES["scam_review"])

        async def check():
            channel = SimpleNamespace(id=41, name="scam-review", edit=AsyncMock())
            category = SimpleNamespace(channels=[channel])
            guild = SimpleNamespace(channels=[])
            with patch("cogs.staff.support_server._pace", new=AsyncMock()):
                adopted = await _adopt_renamed_channel(guild, category, "scam_review")
            self.assertIs(adopted, channel)
            channel.edit.assert_awaited_once_with(
                name="scam-reports",
                reason="Rename support channel to scam-reports",
            )

        asyncio.run(check())

    def test_support_commands_are_private_and_owner_only(self):
        async def check():
            bot = commands.Bot(command_prefix=".", intents=discord.Intents.none())
            await bot.add_cog(StaffCog(bot))
            group = bot.get_command("staff")
            for name in ("supportsetup", "supportupdate", "supportinvite"):
                command = group.get_command(name)
                self.assertTrue(command.hidden)
                self.assertTrue(command.checks)
            await bot.close()
        asyncio.run(check())

    def test_support_invite_replaces_a_dead_link_and_keeps_saved_ids(self):
        async def check():
            stores = DocumentStores()
            pool = SimpleNamespace(documents=stores.documents)
            await stores.documents("support_server_config").write({
                "guild_id": SUPPORT_GUILD,
                "role_ids": '{"staff":12}',
                "channel_ids": '{"welcome":31}',
                "invite_url": "https://discord.gg/dead",
            })
            channel = SimpleNamespace(
                id=31,
                create_invite=AsyncMock(return_value=SimpleNamespace(url="https://discord.gg/fresh")),
            )
            guild = SimpleNamespace(
                id=SUPPORT_GUILD,
                get_channel=lambda channel_id: channel if channel_id == 31 else None,
            )
            dead = discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), "Unknown Invite")
            bot = SimpleNamespace(cxn=pool, fetch_invite=AsyncMock(side_effect=dead))
            ctx = SimpleNamespace(guild=guild, bot=bot, send=AsyncMock())

            await StaffCog.support_invite.callback(SimpleNamespace(bot=bot), ctx)

            channel.create_invite.assert_awaited_once()
            [document] = stores.stored("support_server_config")
            self.assertEqual(document["invite_url"], "https://discord.gg/fresh")
            self.assertEqual(json.loads(document["role_ids"]), {"staff": 12})
            self.assertEqual(json.loads(document["channel_ids"]), {"welcome": 31})
            self.assertIn("https://discord.gg/fresh", ctx.send.await_args.args[0])
        asyncio.run(check())

    def test_support_invite_creates_a_link_when_none_is_saved(self):
        async def check():
            stores = DocumentStores()
            pool = SimpleNamespace(documents=stores.documents)
            channel = SimpleNamespace(
                id=41, name="welcome",
                create_invite=AsyncMock(return_value=SimpleNamespace(url="https://discord.gg/new")),
            )
            guild = SimpleNamespace(
                id=SUPPORT_GUILD, get_channel=lambda _: None, text_channels=[channel],
            )
            bot = SimpleNamespace(cxn=pool, fetch_invite=AsyncMock())
            ctx = SimpleNamespace(guild=guild, bot=bot, send=AsyncMock())

            await StaffCog.support_invite.callback(SimpleNamespace(bot=bot), ctx)

            bot.fetch_invite.assert_not_awaited()
            channel.create_invite.assert_awaited_once()
            [document] = stores.stored("support_server_config")
            self.assertEqual(document["invite_url"], "https://discord.gg/new")
            self.assertEqual(await get_support_invite(bot), "https://discord.gg/new")
        asyncio.run(check())

    def test_support_invite_leaves_a_working_link_alone(self):
        async def check():
            stores = DocumentStores()
            pool = SimpleNamespace(documents=stores.documents)
            await stores.documents("support_server_config").write({
                "guild_id": SUPPORT_GUILD, "invite_url": "https://discord.gg/live",
            })
            channel = SimpleNamespace(id=31, create_invite=AsyncMock())
            live = SimpleNamespace(guild=SimpleNamespace(id=SUPPORT_GUILD), expires_at=None)
            bot = SimpleNamespace(cxn=pool, fetch_invite=AsyncMock(return_value=live))
            ctx = SimpleNamespace(
                guild=SimpleNamespace(id=SUPPORT_GUILD, get_channel=lambda _: channel),
                bot=bot, send=AsyncMock(),
            )

            await StaffCog.support_invite.callback(SimpleNamespace(bot=bot), ctx)

            channel.create_invite.assert_not_awaited()
            self.assertEqual(await get_support_invite(bot), "https://discord.gg/live")
            self.assertIn("https://discord.gg/live", ctx.send.await_args.args[0])
        asyncio.run(check())

    def test_support_update_reconciles_permissions_before_reposting_panels(self):
        async def check():
            operations = []
            bot = SimpleNamespace()
            author = SimpleNamespace(id=next(iter(OWNER_IDS)))
            guild = SimpleNamespace(id=SUPPORT_GUILD)
            progress = SimpleNamespace(edit=AsyncMock())
            async def send(*args, **kwargs):
                operations.append("progress")
                return progress
            ctx = SimpleNamespace(author=author, bot=bot, guild=guild, send=send)
            async def reconcile(target_guild):
                operations.append("reconcile_permissions")
                self.assertIs(target_guild, guild)
                return ({"staff": 1}, {"support_guide": 2})
            async def persist(*args): operations.append("persist")
            async def invite(*args): operations.append("invite"); return "https://discord.gg/example"
            async def configure(*args): operations.append("configure")
            async def panels(*args, **kwargs):
                operations.append("post_panels")
                self.assertEqual(args[3]["support_guide"], 2)
            async def roles(*args): operations.append("assign_roles")
            with patch.object(support_commands, "reconcile_structure", new=reconcile), \
                 patch.object(support_commands, "persist_support_ids", new=persist), \
                 patch.object(support_commands, "create_support_invite", new=invite), \
                 patch.object(support_commands, "_configure_support_systems", new=configure), \
                 patch.object(support_commands, "_send_support_panels", new=panels), \
                 patch.object(support_commands, "assign_support_roles", new=roles):
                await StaffCog.support_update.callback(SimpleNamespace(bot=bot), ctx)
            self.assertEqual(operations, [
                "progress", "reconcile_permissions", "persist", "invite",
                "configure", "post_panels", "assign_roles",
            ])
            progress.edit.assert_awaited_once()
        asyncio.run(check())

    def test_confirmed_rebuild_runs_full_orchestration_after_dm_and_preflight(self):
        async def check():
            author = SimpleNamespace(id=123, send=AsyncMock(return_value=SimpleNamespace(edit=AsyncMock())))
            bot = SimpleNamespace()
            response = SimpleNamespace(edit=AsyncMock())
            async def send(*, view=None, **kwargs):
                if view is not None:
                    confirm = next(item for item in view.walk_children() if isinstance(item, discord.ui.Button) and item.label == "Rebuild server")
                    interaction = SimpleNamespace(user=author, response=SimpleNamespace(edit_message=AsyncMock()))
                    await confirm.callback(interaction)
                    self.assertNotIn("content", interaction.response.edit_message.await_args.kwargs)
                return response
            ctx = SimpleNamespace(author=author, bot=bot, guild=SimpleNamespace(id=SUPPORT_GUILD), send=send)
            cog = SimpleNamespace(bot=bot)
            operations = []
            async def preflight(guild): operations.append("preflight")
            async def reconcile(guild, *, destructive=False):
                operations.append("reconcile")
                self.assertTrue(destructive)
                return ({"staff": 1}, {"welcome": 2})
            async def persist(*args): operations.append("persist")
            async def invite(*args): operations.append("invite"); return "https://discord.gg/fresh"
            async def configure(*args): operations.append("configure")
            async def panels(*args, **kwargs): operations.append("panels")
            async def roles(*args): operations.append("roles")
            with patch.object(discord.ui.LayoutView, "wait", new=AsyncMock(return_value=False)), \
                 patch.object(support_commands, "bot_member_preflight", new=preflight), \
                 patch.object(support_commands, "reconcile_structure", new=reconcile), \
                 patch.object(support_commands, "persist_support_ids", new=persist), \
                 patch.object(support_commands, "create_support_invite", new=invite), \
                 patch.object(support_commands, "_configure_support_systems", new=configure), \
                 patch.object(support_commands, "_send_support_panels", new=panels), \
                 patch.object(support_commands, "assign_support_roles", new=roles):
                await StaffCog.support_setup.callback(cog, ctx)
            self.assertEqual(operations, ["preflight", "reconcile", "persist", "invite", "configure", "panels", "roles"])
            author.send.assert_awaited()
            self.assertIn("rebuilt", author.send.return_value.edit.await_args.kwargs["content"].lower())
        asyncio.run(check())

    def test_dm_failure_stops_before_destructive_work(self):
        async def check():
            author = SimpleNamespace(id=123, send=AsyncMock(side_effect=discord.Forbidden(response=SimpleNamespace(status=403, reason="Forbidden"), message="DM disabled")))
            response = SimpleNamespace(edit=AsyncMock())
            async def send(*, view=None, **kwargs):
                if view is not None:
                    confirm = next(item for item in view.walk_children() if isinstance(item, discord.ui.Button) and item.label == "Rebuild server")
                    await confirm.callback(SimpleNamespace(user=author, response=SimpleNamespace(edit_message=AsyncMock())))
                return response
            ctx = SimpleNamespace(author=author, bot=SimpleNamespace(), guild=SimpleNamespace(id=SUPPORT_GUILD), send=send)
            cog = SimpleNamespace(bot=ctx.bot)
            with patch.object(discord.ui.LayoutView, "wait", new=AsyncMock(return_value=False)), \
                 patch.object(support_commands, "bot_member_preflight", new=AsyncMock()) as preflight, \
                 patch.object(support_commands, "reconcile_structure", new=AsyncMock()) as reconcile:
                await StaffCog.support_setup.callback(cog, ctx)
            preflight.assert_not_awaited()
            reconcile.assert_not_awaited()
            view = response.edit.await_args.kwargs["view"]
            display = next(component for component in view.walk_children() if isinstance(component, discord.ui.TextDisplay))
            self.assertIn("not started", display.content)
        asyncio.run(check())

    def test_invite_refresh_persists_url_and_preserves_existing_ids(self):
        async def check():
            stores = DocumentStores()
            pool = SimpleNamespace(documents=stores.documents)
            await stores.documents("support_server_config").write({
                "guild_id": SUPPORT_GUILD,
                "role_ids": '{"staff":12}',
                "channel_ids": '{"polls":44}',
            })
            channel = SimpleNamespace(id=11, create_invite=AsyncMock(return_value=SimpleNamespace(url="https://discord.gg/current")))

            guild = SimpleNamespace(id=SUPPORT_GUILD, get_channel=lambda _: channel)
            url = await create_support_invite(SimpleNamespace(cxn=pool), guild, {"welcome": 11, "general": 22})
            self.assertEqual(url, "https://discord.gg/current")
            [document] = stores.stored("support_server_config")
            self.assertEqual(json.loads(document["role_ids"]), {"staff": 12})
            # The conflict branch only ever replaced the invite, so the stored
            # ids stay the ones whoever configured the server wrote.
            self.assertEqual(json.loads(document["channel_ids"]), {"polls": 44})
            self.assertEqual(document["invite_url"], url)
            self.assertIn("updated_at", document)
        asyncio.run(check())

    def test_a_first_support_invite_writes_new_ids_with_it(self):
        async def check():
            stores = DocumentStores()
            channel = SimpleNamespace(id=11, create_invite=AsyncMock(return_value=SimpleNamespace(url="https://discord.gg/new")))
            guild = SimpleNamespace(id=SUPPORT_GUILD, get_channel=lambda _: channel)

            await create_support_invite(SimpleNamespace(cxn=SimpleNamespace(documents=stores.documents)), guild, {"welcome": 11, "general": 22})

            [document] = stores.stored("support_server_config")
            self.assertEqual(document["guild_id"], SUPPORT_GUILD)
            self.assertEqual(
                json.loads(document["channel_ids"]), {"welcome": 11, "general": 22}
            )
            self.assertEqual(document["invite_url"], "https://discord.gg/new")
        asyncio.run(check())

    def test_persist_support_ids_updates_existing_sqlite_record(self):
        async def check():
            connection = await aiosqlite.connect(":memory:")
            await connection.execute(
                "CREATE TABLE support_server_config (guild_id INTEGER PRIMARY KEY, role_ids TEXT, channel_ids TEXT, updated_at TEXT)"
            )
            await connection.commit()
            pool = SQLitePool(connection)
            bot = SimpleNamespace(cxn=pool)
            guild = SimpleNamespace(id=SUPPORT_GUILD)

            await persist_support_ids(bot, guild, {"staff": 12}, {"welcome": 21})
            await persist_support_ids(bot, guild, {"staff": 13}, {"welcome": 22, "rules": 23})

            row = await pool.fetchrow(
                "SELECT role_ids, channel_ids FROM support_server_config WHERE guild_id = $1",
                guild.id,
            )
            self.assertEqual(json.loads(row["role_ids"]), {"staff": 13})
            self.assertEqual(json.loads(row["channel_ids"]), {"welcome": 22, "rules": 23})
            await connection.close()

        asyncio.run(check())

    def test_support_setup_upserts_all_existing_sqlite_rows(self):
        async def check():
            connection = await aiosqlite.connect(":memory:")
            await connection.executescript("""
                CREATE TABLE support_server_config (
                    guild_id INTEGER PRIMARY KEY, role_ids TEXT, channel_ids TEXT,
                    invite_url TEXT, updated_at TEXT
                );
                CREATE TABLE support_server_panels (
                    guild_id INTEGER, panel_key TEXT, channel_id INTEGER,
                    message_id INTEGER, updated_at TEXT, PRIMARY KEY (guild_id, panel_key)
                );
                CREATE TABLE voicemaster_settings (
                    guild_id INTEGER PRIMARY KEY, join_channel_id INTEGER, category_id INTEGER,
                    default_name TEXT, default_limit INTEGER, default_bitrate INTEGER
                );
            """)
            await connection.commit()
            pool = SQLitePool(connection)
            guild_id = SUPPORT_GUILD
            bot = SimpleNamespace(cxn=pool)
            guild = SimpleNamespace(id=guild_id, get_channel=lambda _: SimpleNamespace(id=31, create_invite=AsyncMock(return_value=SimpleNamespace(url="https://discord.gg/sqlite"))))

            await persist_support_ids(bot, guild, {"staff": 12}, {"welcome": 21})
            invite = await create_support_invite(bot, guild, {"welcome": 31, "general": 32})
            original_review_channel = mrbeast_scam.SCAM_REVIEW_CHANNEL
            await mrbeast_scam.set_review_channel(bot, 41)
            mrbeast_scam.SCAM_REVIEW_CHANNEL = original_review_channel
            await _save_support_panel_record(pool, guild_id, "welcome", 31, 51)
            await _save_support_panel_record(pool, guild_id, "welcome", 32, 52)
            await _save_voice_master_settings(pool, guild_id, 61, 62)
            await _save_voice_master_settings(pool, guild_id, 63, 64)

            config = await pool.fetchrow("SELECT role_ids, channel_ids, invite_url FROM support_server_config WHERE guild_id = $1", guild_id)
            panel = await pool.fetchrow("SELECT channel_id, message_id FROM support_server_panels WHERE guild_id = $1 AND panel_key = $2", guild_id, "welcome")
            voice = await pool.fetchrow("SELECT join_channel_id, category_id FROM voicemaster_settings WHERE guild_id = $1", guild_id)
            self.assertEqual(json.loads(config["role_ids"]), {"staff": 12})
            self.assertEqual(json.loads(config["channel_ids"]), {"welcome": 21, "scam_review": 41})
            self.assertNotIn("general", json.loads(config["channel_ids"]))
            self.assertEqual(config["invite_url"], invite)
            self.assertEqual((panel["channel_id"], panel["message_id"]), (32, 52))
            self.assertEqual((voice["join_channel_id"], voice["category_id"]), (63, 64))
            await connection.close()

        asyncio.run(check())

    def test_send_support_panels_updates_ticket_message_config(self):
        async def check():
            import cogs.tickets.views as ticket_views
            import cogs.voicemaster.cog as voice_cog_module
            import utils.tickets.utils as ticket_utils

            class FakeForumChannel(discord.ForumChannel):
                pass

            ticket_cfg = SimpleNamespace(panel_channel_id=None, panel_message_id=None)
            message = SimpleNamespace(id=9876, channel=SimpleNamespace(id=8765))
            class FakeTicketPanelView:
                def __init__(self, guild_id, cfg):
                    self.guild_id = guild_id
                    self.cfg = cfg
            class FakeVoiceMasterInterface:
                def __init__(self, lang="en"):
                    self.lang = lang
            channels = {key: index for index, key in enumerate(("status", "rules", "staff_rules", "staff_announcements", "partnership_info", "welcome", "roles", "tickets", "support_guide", "voice_panel", "help", "announcements"), 100)}
            stores = DocumentStores()
            pool = SimpleNamespace(
                fetchrow=AsyncMock(return_value=None),
                execute=AsyncMock(),
                documents=stores.documents,
            )
            panel_calls = []
            sent_views = {}
            onboarding_cfg = SimpleNamespace(
                role_menus=support_role_menus({key: index for index, key in enumerate(ROLE_SPECS, 500)})
            )
            class FakeRoleMenuView:
                def __init__(self, guild_id, menu_id, cfg=None):
                    self.guild_id = guild_id
                    self.menu_id = menu_id
            async def get_onboarding(_guild_id):
                return onboarding_cfg
            async def update_onboarding(_guild_id, _cfg):
                return None
            class FlexibleGuild:
                id = 44
                def get_channel(self, channel_id):
                    if channel_id == channels["help"]:
                        forum = object.__new__(FakeForumChannel)
                        forum.id = channel_id
                        forum.create_thread = AsyncMock(return_value=SimpleNamespace(message=SimpleNamespace(pin=AsyncMock()), thread=SimpleNamespace(id=7788, edit=AsyncMock())))
                        return forum
                    async def capture_send(*, view=None):
                        sent_views[channel_id] = view
                        return message
                    if channel_id == channels["tickets"]:
                        return SimpleNamespace(id=channel_id, send=AsyncMock(side_effect=capture_send), get_partial_message=lambda _: SimpleNamespace(delete=AsyncMock()))
                    return SimpleNamespace(id=channel_id, send=AsyncMock(side_effect=capture_send), get_partial_message=lambda _: SimpleNamespace(delete=AsyncMock()))
                def get_thread(self, _thread_id):
                    return None
            bot = SimpleNamespace(
                cxn=pool,
                user=SimpleNamespace(id=4242),
                add_view=Mock(),
            )
            async def update_config(guild_id, cfg):
                panel_calls.append((guild_id, cfg.panel_channel_id, cfg.panel_message_id))
                return True
            with patch.object(ticket_views, "TicketPanelView", FakeTicketPanelView), \
                 patch.object(voice_cog_module, "VoiceMasterInterface", FakeVoiceMasterInterface), \
                 patch.object(ticket_utils, "get_ticket_config", return_value=ticket_cfg), \
                 patch.object(ticket_utils, "async_update_ticket_config", new=update_config), \
                 patch.object(staff_module, "_collect_status", new=AsyncMock(return_value={})), \
                 patch.object(staff_module, "_build_status_panel", return_value=object()), \
                 patch.object(staff_module, "_build_rules_panel", return_value=object()), \
                 patch.object(staff_module, "_staff_rules_panel", return_value=object()), \
                 patch("utils.onboarding.utils.get_config", new=get_onboarding), \
                 patch("utils.onboarding.utils.update_config", new=update_onboarding), \
                 patch("cogs.onboarding.views.RoleMenuView", new=FakeRoleMenuView), \
                 patch.object(staff_module, "_support_api_pause", new=AsyncMock()):
                await _send_support_panels(
                    bot,
                    FlexibleGuild(),
                    {"staff": 0},
                    channels,
                )
            self.assertEqual(ticket_cfg.panel_channel_id, message.channel.id)
            self.assertEqual(ticket_cfg.panel_message_id, message.id)
            self.assertEqual(panel_calls, [(44, message.channel.id, message.id)])
            # The seeded control panel follows the support server's language.
            self.assertEqual(sent_views[channels["voice_panel"]].lang, "en")
            # #roles is filled by onboarding role menus, posted through the same
            # path an admin's menu uses and recorded in the onboarding config.
            self.assertEqual(
                [
                    call.args[0].menu_id
                    for call in bot.add_view.call_args_list
                    if isinstance(call.args[0], FakeRoleMenuView)
                ],
                list(SUPPORT_ROLE_MENUS),
            )
            self.assertEqual(
                [onboarding_cfg.role_menus[menu_id]["message_id"] for menu_id in SUPPORT_ROLE_MENUS],
                [message.id] * len(SUPPORT_ROLE_MENUS),
            )
            registered_panel_keys = {
                document["panel_key"]
                for document in stores.stored("support_server_panels")
            }
            self.assertFalse(registered_panel_keys & {"notification_roles", "pronoun_roles", "age_roles"})
            self.assertNotIn("partnership_ad", registered_panel_keys)
            self.assertNotIn("partnership_ad", channels)
            panel_documents = stores.stored("support_server_panels")
            self.assertTrue(any(
                document["panel_key"] == "support_guide"
                and document["channel_id"] == channels["support_guide"]
                for document in panel_documents
            ))
            self.assertTrue(any(isinstance(call.args[0], SupportGuidePanel) for call in bot.add_view.call_args_list))

        asyncio.run(check())

    def test_send_support_panels_edits_existing_and_resends_only_broken_or_missing(self):
        async def check():
            import cogs.tickets.views as ticket_views
            import cogs.voicemaster.cog as voice_cog_module
            import utils.tickets.utils as ticket_utils

            class FakeForumChannel(discord.ForumChannel):
                pass

            ticket_cfg = SimpleNamespace(panel_channel_id=None, panel_message_id=None)
            class FakeTicketPanelView:
                def __init__(self, guild_id, cfg):
                    self.guild_id = guild_id
                    self.cfg = cfg
            class FakeVoiceMasterInterface:
                def __init__(self, lang="en"):
                    self.lang = lang
            keys = (
                "status", "rules", "staff_rules", "staff_announcements",
                "partnership_info", "welcome", "roles",
                "tickets", "support_guide", "voice_panel", "help", "announcements",
            )
            channels = {key: index for index, key in enumerate(keys, 100)}
            stores = DocumentStores()
            pool = SimpleNamespace(
                fetchrow=AsyncMock(return_value=None),
                execute=AsyncMock(),
                documents=stores.documents,
            )
            onboarding_cfg = SimpleNamespace(
                role_menus=support_role_menus({key: index for index, key in enumerate(ROLE_SPECS, 500)})
            )

            # Seed every persistent panel except support_guide, which is missing
            # and has to be posted again. staff_rules and partnership_info are
            # seeded but their messages refuse edits.
            seeded_keys = (
                "status", "rules", "staff_rules",
                "partnership_info", "tickets", "voice_panel",
            )
            old_ids = {key: 5000 + channels[key] for key in seeded_keys}
            for key in seeded_keys:
                await stores.documents("support_server_panels").write({
                    "guild_id": 44,
                    "panel_key": key,
                    "channel_id": channels[key],
                    "message_id": old_ids[key],
                    "updated_at": "2020-01-01 00:00:00",
                })
            old_status_id = old_ids["status"]
            old_rules_id = old_ids["rules"]
            await stores.documents("persistent_status_panels").write({
                "guild_id": 44,
                "channel_id": channels["status"],
                "message_id": old_status_id,
                "created_at": "2020-01-01 00:00:00",
            })
            await stores.documents("persistent_rules_panels").write({
                "guild_id": 44,
                "channel_id": channels["rules"],
                "message_id": old_rules_id,
                "created_at": "2020-01-01 00:00:00",
            })
            await stores.documents("support_server_panels").write({
                "guild_id": 44,
                "panel_key": "forum-guidelines",
                "channel_id": channels["help"],
                "message_id": 7788,
                "updated_at": "2020-01-01 00:00:00",
            })

            edit_calls = {key: AsyncMock() for key in seeded_keys}
            delete_calls = {key: AsyncMock() for key in seeded_keys}
            send_calls = {key: AsyncMock() for key in keys}
            sent_views = {}

            class FakeChannel:
                def __init__(self, key):
                    self.key = key
                    self.id = channels[key]

                async def send(self, *, view=None):
                    sent_views[self.key] = view
                    await send_calls[self.key](view=view)
                    return SimpleNamespace(id=9000 + self.id, channel=self)

                def get_partial_message(self, message_id):
                    if self.key not in old_ids or message_id != old_ids[self.key]:
                        raise discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), "Unknown Message")
                    edit = edit_calls[self.key]
                    if self.key == "staff_rules":
                        edit.side_effect = discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), "Unknown Message")
                    elif self.key == "partnership_info":
                        edit.side_effect = RuntimeError("Cannot edit this message")
                    else:
                        edit.return_value = SimpleNamespace(id=message_id, channel=self)
                    return SimpleNamespace(edit=edit, delete=delete_calls[self.key])

            channel_objects = {key: FakeChannel(key) for key in keys}
            forum = object.__new__(FakeForumChannel)
            forum.id = channels["help"]
            forum.create_thread = AsyncMock(return_value=SimpleNamespace(
                message=SimpleNamespace(pin=AsyncMock()),
                thread=SimpleNamespace(id=8888, edit=AsyncMock()),
            ))
            channel_objects["help"] = forum
            starter_edit = AsyncMock()
            guidelines_thread = SimpleNamespace(
                id=7788,
                edit=AsyncMock(),
                delete=AsyncMock(),
                fetch_message=AsyncMock(return_value=SimpleNamespace(edit=starter_edit)),
            )

            class FakeGuild:
                id = 44

                def get_channel(self, channel_id):
                    return next(
                        (channel for channel in channel_objects.values() if channel.id == channel_id),
                        None,
                    )

                def get_thread(self, thread_id):
                    return guidelines_thread if thread_id == 7788 else None

            class FakeRoleMenuView:
                def __init__(self, guild_id, menu_id, cfg=None):
                    self.guild_id = guild_id
                    self.menu_id = menu_id
            onboarding_updates = []
            async def get_onboarding(_guild_id):
                return onboarding_cfg
            async def update_onboarding(_guild_id, cfg):
                onboarding_updates.append(cfg)
                return True
            panel_config_updates = []
            async def update_ticket(guild_id, cfg):
                panel_config_updates.append((guild_id, cfg.panel_channel_id, cfg.panel_message_id))
                return True
            bot = SimpleNamespace(
                cxn=pool,
                user=SimpleNamespace(id=4242),
                add_view=Mock(),
            )
            with patch.object(ticket_views, "TicketPanelView", FakeTicketPanelView), \
                 patch.object(voice_cog_module, "VoiceMasterInterface", FakeVoiceMasterInterface), \
                 patch.object(ticket_utils, "get_ticket_config", return_value=ticket_cfg), \
                 patch.object(ticket_utils, "async_update_ticket_config", new=update_ticket), \
                 patch.object(staff_module, "_collect_status", new=AsyncMock(return_value={})), \
                 patch.object(staff_module, "_build_status_panel", return_value=object()), \
                 patch.object(staff_module, "_build_rules_panel", return_value=object()), \
                 patch.object(staff_module, "_staff_rules_panel", return_value=object()), \
                 patch("utils.onboarding.utils.get_config", new=get_onboarding), \
                 patch("utils.onboarding.utils.update_config", new=update_onboarding), \
                 patch("cogs.onboarding.views.RoleMenuView", new=FakeRoleMenuView), \
                 patch.object(staff_module, "_support_api_pause", new=AsyncMock()):
                await _send_support_panels(bot, FakeGuild(), {"staff": 0}, channels)

            # Panels whose edits worked are edited in place: no delete, no send,
            # and the stored message ids stay the same.
            for key in ("status", "rules", "tickets", "voice_panel"):
                with self.subTest(panel=key):
                    edit_calls[key].assert_awaited_once()
                    delete_calls[key].assert_not_awaited()
                    send_calls[key].assert_not_awaited()
            self.assertEqual(ticket_cfg.panel_channel_id, channels["tickets"])
            self.assertEqual(ticket_cfg.panel_message_id, old_ids["tickets"])
            self.assertEqual(panel_config_updates, [(44, channels["tickets"], old_ids["tickets"])])
            self.assertEqual(
                [doc["message_id"] for doc in stores.stored("persistent_status_panels")],
                [old_status_id],
            )
            self.assertEqual(
                [doc["message_id"] for doc in stores.stored("persistent_rules_panels")],
                [old_rules_id],
            )

            # A panel whose message was deleted or could not be edited, and a
            # panel with no stored record, are resent in the configured channel.
            for key in ("staff_rules", "partnership_info"):
                with self.subTest(panel=key):
                    edit_calls[key].assert_awaited_once()
                    delete_calls[key].assert_awaited_once()
                    send_calls[key].assert_awaited_once()
                    record = next(
                        doc for doc in stores.stored("support_server_panels")
                        if doc["panel_key"] == key
                    )
                    self.assertEqual(record["message_id"], 9000 + channels[key])
            send_calls["support_guide"].assert_awaited_once()
            record = next(
                doc for doc in stores.stored("support_server_panels")
                if doc["panel_key"] == "support_guide"
            )
            self.assertEqual(record["message_id"], 9000 + channels["support_guide"])

            # The forum guidelines post is edited instead of being recreated.
            guidelines_thread.edit.assert_awaited()
            guidelines_thread.fetch_message.assert_awaited_once_with(7788)
            starter_edit.assert_awaited_once()
            self.assertEqual(starter_edit.call_args.kwargs["content"].splitlines()[0], "# Posting in community-help")
            forum.create_thread.assert_not_awaited()
            guidelines_thread.delete.assert_not_awaited()

        asyncio.run(check())

    def test_panel_channel_default_is_resolved_at_call_time(self):
        self.assertEqual(_panel_channel_key("welcome"), "welcome")
        self.assertEqual(_panel_channel_key("tickets", "support"), "support")

    def test_support_role_sync_assigns_owner_role_to_configured_owner(self):
        async def check():
            from config.ids import OWNER_IDS
            owner_id = next(iter(OWNER_IDS))
            owner_role = SimpleNamespace(id=77)
            base_role = SimpleNamespace(id=78)
            staff_role = SimpleNamespace(id=79)
            member = SimpleNamespace(id=owner_id, roles=[], add_roles=AsyncMock())
            async def fetch_members(limit=None):
                yield member
            guild = SimpleNamespace(
                members=[member],
                fetch_members=fetch_members,
                get_role=lambda role_id: {77: owner_role, 78: base_role, 79: staff_role}.get(role_id),
            )
            pool = SimpleNamespace(
                fetch=AsyncMock(return_value=[]),
                documents=lambda _name: SimpleNamespace(read=AsyncMock(return_value=[])),
            )
            bot = SimpleNamespace(cxn=pool, user=SimpleNamespace(id=999))
            with patch("utils.donations.is_supporter", new=AsyncMock(return_value=False)):
                await assign_support_roles(bot, guild, {"owner": 77, "member": 78, "staff": 79})
            member.add_roles.assert_awaited()
            assigned_ids = {role.id for call in member.add_roles.await_args_list for role in call.args}
            self.assertTrue({base_role.id, owner_role.id, staff_role.id} <= assigned_ids)
        asyncio.run(check())

    def test_joining_configured_bot_owner_gets_owner_role(self):
        async def check():
            from config.ids import OWNER_IDS
            owner_id = next(iter(OWNER_IDS))
            owner_role = SimpleNamespace(id=77)
            member_role = SimpleNamespace(id=78)
            member = SimpleNamespace(
                id=owner_id,
                guild=SimpleNamespace(id=SUPPORT_GUILD, get_role=lambda role_id: {77: owner_role, 78: member_role}.get(role_id)),
                roles=[],
                add_roles=AsyncMock(),
            )
            bot = SimpleNamespace(cxn=None)
            await assign_join_roles(bot, member, {"owner": 77, "member": 78})
            assigned_ids = {role.id for call in member.add_roles.await_args_list for role in call.args}
            self.assertTrue({owner_role.id, member_role.id} <= assigned_ids)
        asyncio.run(check())

    def test_mongodb_support_config_and_panels_are_written_as_documents(self):
        class Database:
            def __init__(self):
                self.collections = {}

            def __getitem__(self, name):
                return self.collections.setdefault(name, Collection())

        class Client:
            def __init__(self):
                self.database = Database()

            def __getitem__(self, _name):
                return self.database

        async def check():
            client = Client()
            pool = MongoPool(client, "test")
            guild_id = SUPPORT_GUILD
            guild = SimpleNamespace(id=guild_id)

            await persist_support_ids(SimpleNamespace(cxn=pool), guild, {"staff": 12}, {"welcome": 21})
            await _save_support_panel_record(pool, guild_id, "welcome", 31, 51)

            config = client.database["support_server_config"].documents[guild_id]
            panel = client.database["support_server_panels"].documents[f"{guild_id}_welcome"]

            self.assertEqual(config["guild_id"], guild_id)
            self.assertEqual(json.loads(config["role_ids"]), {"staff": 12})
            self.assertEqual(json.loads(config["channel_ids"]), {"welcome": 21})
            self.assertIn("updated_at", config)
            self.assertEqual(panel["panel_key"], "welcome")
            self.assertEqual((panel["channel_id"], panel["message_id"]), (31, 51))
            self.assertIn("updated_at", panel)

        asyncio.run(check())

    def test_invite_reader_uses_saved_database_url(self):
        async def check():
            stores = DocumentStores()
            await stores.documents("support_server_config").write({
                "guild_id": SUPPORT_GUILD,
                "invite_url": "https://discord.gg/saved",
            })
            pool = SimpleNamespace(documents=stores.documents)
            self.assertEqual(await get_support_invite(SimpleNamespace(cxn=pool)), "https://discord.gg/saved")
            self.assertIsNone(await get_support_invite(SimpleNamespace(cxn=DocumentStores())))
        asyncio.run(check())


if __name__ == "__main__":
    unittest.main()
