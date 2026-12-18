"""Support-server wiring: configure every system, then post its persistent panels.

``support_server`` builds the channels and roles; this module fills them with
the onboarding, ticket, logging, voice and panel configuration that makes the
community usable. Both ``.staff supportsetup`` and ``.staff supportupdate`` go
through here, so a rebuild and a refresh can never drift apart.
"""

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace

import discord

from config.links import WEBSITE
from cogs.staff.panels.rules import _build_rules_panel
from cogs.staff.panels.status import _build_status_panel, _collect_status
from cogs.staff.support_server import (
    SupportGuidePanel,
    SUPPORT_ROLE_MENUS,
    _updated_at,
    support_rules_text,
)
from utils import logging
from utils.i18n import get_lang


async def bot_member_preflight(guild):
    """Refuse the destructive rebuild unless Niko can reach every channel."""
    bot_member = guild.me
    if bot_member is None or not bot_member.guild_permissions.administrator:
        raise RuntimeError("For the destructive setup, give Niko Administrator temporarily; then rerun the confirmed command. This prevents partial loss from inaccessible channels/roles.")


async def _save_support_panel_record(pool, guild_id: int, panel_key: str, channel_id: int, message_id: int) -> None:
    """Write the registry document for one posted panel."""
    await pool.documents("support_server_panels").write({
        "guild_id": int(guild_id),
        "panel_key": panel_key,
        "channel_id": int(channel_id),
        "message_id": int(message_id),
        "updated_at": _updated_at(),
    })


async def _save_voice_master_settings(pool, guild_id: int, channel_id: int, category_id: int) -> None:
    """Upsert the support guild's voice-master channel configuration."""
    store = pool.documents("voicemaster_settings")
    if await store.read_one({"guild_id": int(guild_id)}) is None:
        await store.write({
            "guild_id": int(guild_id),
            "join_channel_id": int(channel_id),
            "category_id": int(category_id),
            "default_name": "{user}'s Channel",
            "default_limit": 0,
            "default_bitrate": 64000,
        })
        return
    # A rebuild only repoints the hub; the chat settings are left as they were.
    await store.update(
        {"guild_id": int(guild_id)},
        {"$set": {"join_channel_id": int(channel_id), "category_id": int(category_id)}},
    )


def _panel_channel_key(panel_key: str, channel_key: str | None = None) -> str:
    """Resolve a panel's target channel without evaluating a parameter as a default."""
    return channel_key or panel_key


def _support_log_channels(channels: dict) -> dict[str, int]:
    """Map each logging event group to its dedicated support-server channel."""
    return {
        "moderation": int(channels["logs"]),
        "automod": int(channels["automod_logs"]),
        "members": int(channels["member_logs"]),
        "messages": int(channels["message_logs"]),
        "channels": int(channels["channel_logs"]),
    }


async def _configure_support_systems(bot, guild, roles, channels):
    from utils.onboarding.utils import get_config, update_config
    from utils.tickets.utils import get_ticket_config, async_update_ticket_config

    def channel_ref(key: str, fallback: str) -> str:
        channel_id = channels.get(key)
        return f"<#{int(channel_id)}>" if channel_id else fallback

    onboarding = await get_config(guild.id)
    onboarding.welcome_channel = int(channels["welcome"])
    onboarding.welcome_title = "Welcome to the Niko community"
    onboarding.welcome_description = (
        "Welcome {user} to the official Niko server — glad you made it here!\n\n"
        "**Get set up**\n"
        f"- Read {channel_ref('rules', '#rules')} once; it takes a minute and covers everything.\n"
        f"- Pick the pings you actually want in {channel_ref('roles', '#roles')} — announcements, events, polls and community news.\n"
        f"- Say hi in {channel_ref('introductions', '#introductions')} if you'd like to meet people.\n\n"
        "**Getting help with Niko**\n"
        f"- Setup questions, errors and feature ideas belong in the {channel_ref('help', '#community-help')} forum. "
        "Search first, then pick the closest tag — **Bug**, **Setup**, **Account** or **Feature request**.\n"
        f"- Account, billing, appeal or other private matters need a ticket in {channel_ref('tickets', '#create-a-ticket')}. "
        "Staff will follow up there, so you never have to share private details in public.\n\n"
        "**A few small things**\n"
        "- Never share passwords, tokens or payment details, and redact personal information from screenshots.\n"
        "- If someone breaks the rules, report it to staff instead of replying to them.\n"
        "- Keep support questions in the support channels so everyone can find the answers later.\n"
        "- Niko is a community project run by volunteers: there is no uptime guarantee, and bot currency has no real-world value.\n\n"
        "Take a look around, and welcome home!"
    )
    onboarding.autorole_ids = [int(roles["member"])]
    onboarding.welcome_color = 0xC8A882
    onboarding.welcome_image = None
    onboarding.captcha_enabled = False
    onboarding.captcha_channel_id = None
    onboarding.captcha_panel_message_id = None
    onboarding.captcha_add_role_ids = []
    onboarding.captcha_remove_role_ids = []
    onboarding.captcha_kick_on_fail = False

    # The member role panels (#roles) are stored as regular onboarding role
    # menus, so `.onboarding role-menu` manages them like any other menu and
    # the startup hook re-registers them after a restart.
    from cogs.staff.support_server import support_role_menus

    menus = support_role_menus(roles)
    if menus:
        configured = getattr(onboarding, "role_menus", None) or {}
        for menu_id, menu in menus.items():
            # Keep where the panel was last posted so a rebuild refreshes the
            # same message instead of leaving a duplicate behind.
            posted = configured.get(menu_id) or {}
            menu["channel_id"] = posted.get("channel_id")
            menu["message_id"] = posted.get("message_id")
            configured[menu_id] = menu
        onboarding.role_menus = configured

    await update_config(guild.id, onboarding)
    from utils.onboarding.config import COLLECTION, _pool
    onboarding_pool = _pool()
    if onboarding_pool is None:
        raise RuntimeError("The database is unavailable; onboarding settings could not be saved.")
    saved_config = await onboarding_pool.documents(COLLECTION).read_one(
        {"guild_id": guild.id}
    )
    if not saved_config:
        raise RuntimeError("Onboarding settings could not be saved to the database.")

    ticket_cfg = get_ticket_config(guild.id)
    ticket_cfg.panel_title = "Contact Niko Support"
    ticket_cfg.panel_description = (
        "Open a private ticket and our support team will help you as soon as someone is available.\n\n"
        "**Before you open a ticket**\n"
        "- Check the community-help forum first — most setup questions already have an answer there.\n"
        "- Keep it to one issue per ticket, with a short and specific subject.\n"
        "- Include what you expected, what actually happened, and any error text or screenshots.\n\n"
        "**Please keep in mind**\n"
        "- Never post passwords, tokens, payment details or other private information. Niko staff will never ask for them.\n"
        "- Tickets are answered by volunteers, so response times vary. Opening duplicates slows everyone down.\n"
        "- Abusing the ticket system — spam, harassment or fake reports — can lead to restrictions.\n\n"
        "**Not for Discord-wide issues.** Account recovery, Nitro billing and reports about other users or servers "
        "go to Discord Support, not here."
    )
    ticket_cfg.panel_categories = ["General Support", "Bug Report", "Account & Billing", "Moderation Appeal"]
    ticket_cfg.support_roles = [int(roles[key]) for key in ("staff", "head_admin", "moderator", "head_support", "support")]
    ticket_cfg.panel_channel_id = int(channels["tickets"])
    ticket_cfg.panel_message_id = None
    if not await async_update_ticket_config(guild.id, ticket_cfg):
        raise RuntimeError("Ticket settings could not be saved to the database.")

    from cogs.logging.formatters import _guild_config, _load_log_config, _save_guild_log_config
    all_logs = await _load_log_config()
    log_cfg = dict(_guild_config(all_logs, guild.id))
    log_cfg.update(_support_log_channels(channels))
    await _save_guild_log_config(guild.id, log_cfg)

    from cogs.automod import mrbeast_scam
    await mrbeast_scam.set_review_channel(bot, int(channels["scam_review"]))

    join_channel = guild.get_channel(int(channels["voice_join"]))
    if join_channel is None:
        raise RuntimeError("The configured voice-master join channel disappeared before its settings were saved.")
    await _save_voice_master_settings(
        bot.cxn, guild.id, join_channel.id, join_channel.category_id,
    )
    voice_cog = bot.get_cog("VoiceMaster")
    if voice_cog:
        voice_cog._bust_cache(guild.id)


async def _send_support_panels(bot, guild, roles, channels, *, invite_url: str | None = None):
    from cogs.onboarding.views import RoleMenuView
    from cogs.tickets.views import TicketPanelView
    from utils.onboarding.utils import get_config, update_config
    from utils.tickets.utils import get_ticket_config, async_update_ticket_config
    from cogs.voicemaster.cog import VoiceMasterInterface

    pool = bot.cxn

    async def remove_panel(key):
        """Remove an obsolete setup panel and its registry row, if present."""
        store = pool.documents("support_server_panels")
        old = await store.read_one({"guild_id": int(guild.id), "panel_key": key})
        if old:
            channel = guild.get_channel(int(old["channel_id"]))
            if channel is not None:
                try:
                    await channel.get_partial_message(int(old["message_id"])).delete()
                except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                    pass
            await store.delete({"guild_id": int(guild.id), "panel_key": key})

    async def delete_message(channel_obj, message_id):
        """Delete an old panel message, ignoring one that is already gone."""
        if channel_obj is None or not message_id:
            return
        partial = None
        try:
            partial = channel_obj.get_partial_message(int(message_id))
        except Exception:
            return
        try:
            await partial.delete()
        except Exception:
            # A panel that is already deleted is the normal reason a resend is
            # needed; other delete failures must not stop the new post.
            pass

    async def post(key, view, *, unique_table=None, channel_key=None):
        channel_key = _panel_channel_key(key, channel_key)
        channel = guild.get_channel(int(channels[channel_key]))
        if channel is None:
            raise RuntimeError(f"Configured channel `{channel_key}` disappeared before panel post.")
        panel_store = pool.documents("support_server_panels")
        old = await panel_store.read_one(
            {"guild_id": int(guild.id), "panel_key": key}
        )
        unique_store = pool.documents(unique_table) if unique_table else None
        unique_key = {"channel_id": int(channel.id), "guild_id": int(guild.id)}
        old_unique = await unique_store.read_one(unique_key) if unique_store else None

        # Edit the existing message in place when it is still in this channel.
        # A deleted message, a removed channel or a message this bot cannot edit
        # falls through to the old delete-and-resend path below.
        candidate_id = None
        if old and int(old.get("channel_id") or 0) == int(channel.id) and old.get("message_id"):
            candidate_id = int(old["message_id"])
        elif old_unique and old_unique.get("message_id"):
            candidate_id = int(old_unique["message_id"])

        edited = False
        edited_message = None
        if candidate_id:
            try:
                partial = channel.get_partial_message(int(candidate_id))
                edited_message = await partial.edit(view=view)
                edited = True
            except Exception:
                edited = False

        if candidate_id and edited:
            message_id = int(getattr(edited_message, "id", None) or candidate_id)
            message = edited_message if getattr(edited_message, "id", None) is not None else SimpleNamespace(id=message_id, channel=channel)
            await _save_support_panel_record(pool, guild.id, key, channel.id, message_id)
            if unique_store is not None and (
                old_unique is None or int(old_unique.get("message_id") or 0) != message_id
            ):
                await unique_store.write({
                    **unique_key,
                    "message_id": message_id,
                    "created_at": (old_unique or {}).get("created_at") or datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
                })
            return message

        # Resend only a panel that is missing or could not be edited. Remove the
        # stale copy first when it is reachable so the channel keeps one panel.
        if old:
            old_channel = guild.get_channel(int(old.get("channel_id") or 0))
            if old_channel is None and int(old.get("channel_id") or 0) == int(channel.id):
                old_channel = channel
            await delete_message(old_channel, old.get("message_id"))
        if old_unique and int(old_unique.get("message_id") or 0) != int((old or {}).get("message_id") or 0):
            await delete_message(channel, old_unique.get("message_id"))

        message = await channel.send(view=view)
        await _save_support_panel_record(pool, guild.id, key, channel.id, message.id)
        if unique_store is not None:
            await unique_store.delete(unique_key)
            await unique_store.write({
                **unique_key,
                "message_id": int(message.id),
                "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
            })
        return message

    async def post_role_menu(menu_id, menu, cfg):
        """Post or refresh one member role panel as its onboarding role menu.

        The menu config owns the message location, exactly as it does for a menu
        an admin posted with `.onboarding role-menu`, so a refresh edits the
        existing message and a deleted panel is simply reposted.
        """
        channel = guild.get_channel(int(channels["roles"]))
        if channel is None:
            raise RuntimeError("Configured channel `roles` disappeared before panel post.")
        view = RoleMenuView(guild.id, menu_id, cfg=cfg)
        message = None
        if menu.get("channel_id") and menu.get("message_id"):
            posted_channel = guild.get_channel(int(menu["channel_id"])) or channel
            try:
                message = await posted_channel.get_partial_message(int(menu["message_id"])).edit(view=view)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                message = None
        if message is None:
            message = await channel.send(view=view)
        menu["channel_id"] = message.channel.id
        menu["message_id"] = message.id
        bot.add_view(RoleMenuView(guild.id, menu_id, cfg=cfg), message_id=message.id)
        return message

    # These channels are self-explanatory; remove legacy setup panels as well
    # as stopping them from being reposted on future support-server refreshes.
    await remove_panel("welcome")
    await remove_panel("staff_announcements")

    status = await _collect_status(bot)
    await post("status", _build_status_panel(bot, status), unique_table="persistent_status_panels")
    # Rules panel content is intentionally the established `.staff sendpanel rules` panel,
    # not the onboarding rules acknowledgement flow.
    await post("rules", _build_rules_panel(bot), unique_table="persistent_rules_panels")
    await post("staff_rules", _staff_rules_panel(), channel_key="staff_rules")
    website_url = f"{WEBSITE.rstrip('/')}/discord"
    # The partnership info page explains the invite-only program; approved
    # partners get their own custom link and edit their support-server ad in
    # the Partner portal in their dashboard.
    ad_url = f"{WEBSITE.rstrip('/')}/discord/partnership"
    partnership_ad = discord.ui.LayoutView().add_item(discord.ui.Container(
        discord.ui.TextDisplay(content=(
            "# Niko × your community\n"
            "-# Official partner ads"
        )),
        discord.ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small),
        discord.ui.TextDisplay(content=(
            "Approved partners get an ad right here in our support server. "
            "Their server owner writes the message in the partner portal, and it always includes "
            "their own custom link on `partner.nikobot.cc`.\n\n"
            "**What partners get**\n"
            "- Priority support in tickets opened by the partner server or its owner\n"
            "- 25% off Niko Premium on every term\n"
            "- A custom partner landing page that names their server as an official partner\n\n"
            "**What partners do**\n"
            "- Post their custom Niko ad somewhere visible in their server\n"
            "- Encourage their members to add Niko and use it\n\n"
            "Partnerships are invite-only. The Niko team invites every partner directly."
        )),
        discord.ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small),
        discord.ui.TextDisplay(content=(
            "-# Approved partner owners edit their ad from the Partner portal in their dashboard."
        )),
        discord.ui.ActionRow(
            discord.ui.Button(label="Partnership info", style=discord.ButtonStyle.link, url=ad_url),
            discord.ui.Button(label="Support server", style=discord.ButtonStyle.link, url=website_url),
        ),
        accent_colour=0xC8A882,
    ))
    await post("partnership_ad", partnership_ad, channel_key="partnership_ad")
    partnership_info = discord.ui.LayoutView().add_item(discord.ui.Container(
        discord.ui.TextDisplay(content=(
            "# Niko server partnerships\n"
            "Niko partnerships are an invite-only program for welcoming Discord communities that want to help their members get more from Niko. The Niko team invites each partner directly — there is no open application form.\n\n"
            "## Partner benefits\n"
            "- **Priority support:** tickets opened in a partner server, or by its owner, are marked for priority support.\n"
            "- **Discounted Premium:** active partners get 25% off Niko Premium on every term. If a sale is also running, the better discount applies (they do not stack).\n"
            "- **Support-server ad:** your ad is posted in our partners channel. You choose the message in the partner portal; it must include your custom partner link.\n"
            "- **Custom landing page:** every approved partner gets a permanent link like `https://partner.nikobot.cc/your-slug` that advertises Niko and names your server as an official partner.\n\n"
            "## What partners agree to\n"
            "- Post the custom Niko ad somewhere visible in your server, using the link and message from your partner portal.\n"
            "- Encourage your members to add Niko and use it.\n"
            "- Keep your ad accurate and tell the team if your invite, server focus, or moderation standards change.\n\n"
            "## Partner portal\n"
            "Partners are invited by a **Partnership Manager** or the **Partnerships & Promotions Lead**. Once approved, the server owner gets a private **Partner portal** page in their dashboard, shown only to approved partner owners and the partnerships team, to choose their ad message, copy their custom link, and republish their ad.\n\n"
            "## Guidelines\n"
            "Keep advertisements accurate, respectful, and relevant. Do not post mass DMs, invite bait, or ads for scams, hate, or NSFW content. The Niko team may revoke a partnership if a server becomes inactive or no longer meets these standards."
        )),
        accent_colour=0xC8A882,
    ))
    await post("partnership_info", partnership_info, channel_key="partnership_info")
    await post("support_guide", SupportGuidePanel(channels), channel_key="support_guide")
    # #roles holds onboarding role menus now, so clear the messages left behind
    # by the former support-only panels and then refresh each menu in place.
    for legacy_key in ("notification_roles", "pronoun_roles", "age_roles"):
        await remove_panel(legacy_key)
    onboarding_cfg = await get_config(guild.id)
    for menu_id in SUPPORT_ROLE_MENUS:
        menu = (onboarding_cfg.role_menus or {}).get(menu_id)
        if menu is not None:
            await post_role_menu(menu_id, menu, onboarding_cfg)
    await update_config(guild.id, onboarding_cfg)
    ticket_message = await post("tickets", TicketPanelView(guild.id, get_ticket_config(guild.id)))
    ticket_cfg = get_ticket_config(guild.id)
    ticket_cfg.panel_channel_id = ticket_message.channel.id
    ticket_cfg.panel_message_id = ticket_message.id
    if not await async_update_ticket_config(guild.id, ticket_cfg):
        raise RuntimeError("Ticket panel message settings could not be saved to the database.")
    voice_message = await post("voice_panel", VoiceMasterInterface(get_lang(guild)))
    forum = guild.get_channel(int(channels["help"]))
    if not isinstance(forum, discord.ForumChannel):
        raise RuntimeError("The configured public help channel is not a forum.")
    guideline_content = (
        "# Posting in community-help\n\n"
        "Use this forum for Niko questions that other community members can help answer. A little context makes it much easier for someone to reproduce the issue and point you in the right direction.\n\n"
        "## Before you post\n"
        "- Search the forum for a similar question and check the documentation or command guide.\n"
        "- Choose the closest topic tag, such as **Bug**, **Setup**, or **Feature request**.\n"
        "- Keep one question or issue per post, with a clear, specific title.\n\n"
        "## Help us understand\n"
        "Include what you were trying to do, the steps you took, what you expected, and what happened instead. For bugs, add the command or feature involved, the relevant error text, and screenshots when useful. Mention your platform or client if it may matter. Be patient—volunteers may not be online right away.\n\n"
        "## Keep everyone safe\n"
        "Be respectful and assume good intent. Never post passwords, authentication tokens, payment details, private messages, or other sensitive personal information. Redact private data from screenshots. Move account-specific, moderation, or otherwise sensitive cases to a private support ticket.\n\n"
        "## Follow up\n"
        "Reply in your original post with useful updates, and mark the topic **Solved** when you find an answer. Please do not bump repeatedly, advertise, or share content that violates the server rules."
    )
    old_guidelines = await pool.documents("support_server_panels").read_one(
        {"guild_id": int(guild.id), "panel_key": "forum-guidelines"}
    )
    old_thread = None
    if old_guidelines:
        old_thread = guild.get_thread(int(old_guidelines["message_id"]))
        if old_thread is None:
            # Archived posts are not in the thread cache.
            try:
                old_thread = await bot.fetch_channel(int(old_guidelines["message_id"]))
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                old_thread = None
    guidelines_edited = False
    if old_thread is not None:
        try:
            # A locked/archived guidelines post has to be reopened to edit it.
            await old_thread.edit(
                archived=False, locked=False,
                reason="Refresh support forum guidelines",
            )
            await _support_api_pause()
            starter = await old_thread.fetch_message(old_thread.id)
            await starter.edit(content=guideline_content)
            await _support_api_pause()
            await _pin_forum_post(old_thread)
            await _save_support_panel_record(
                pool, guild.id, "forum-guidelines", forum.id, old_thread.id,
            )
            guidelines_edited = True
        except Exception:
            guidelines_edited = False
    if not guidelines_edited:
        if old_thread is not None:
            try:
                await old_thread.delete(reason="Refresh support forum guidelines")
                await _support_api_pause()
            except discord.HTTPException:
                pass
        guideline_post = await forum.create_thread(
            name="Post guidelines",
            content=guideline_content,
            reason="Publish community-help post guidelines",
        )
        await _support_api_pause()
        await _pin_forum_post(guideline_post.thread)
        await _save_support_panel_record(
            pool, guild.id, "forum-guidelines", forum.id, guideline_post.thread.id,
        )

    bot.add_view(SupportGuidePanel(channels))
    bot.add_view(VoiceMasterInterface(), message_id=voice_message.id)
    bot.add_view(TicketPanelView(guild.id, get_ticket_config(guild.id)), message_id=ticket_message.id)


async def _support_api_pause():
    await asyncio.sleep(0.35)


async def _pin_forum_post(thread) -> bool:
    """Pin a forum post, then lock and archive it.

    Discord ignores the pinned flag when ``archived`` is sent in the same
    request, which is why the community-help guidelines post was published
    without ever showing up in the forum's pinned list. Pinning first — while
    the post is still active — then archiving keeps it pinned.
    """
    try:
        pinned = await thread.edit(
            archived=False, pinned=True,
            reason="Pin the read-only community-help post guidelines",
        )
    except discord.HTTPException as exc:
        logging.warning("SupportServer", f"Could not pin the community-help guidelines post: {exc}")
        return False
    pin_kept = bool(getattr(getattr(pinned, "flags", None), "pinned", False))
    if not pin_kept:
        logging.warning("SupportServer", "Discord did not keep the community-help guidelines post pinned.")
    await _support_api_pause()
    # Lock and archive either way: an unlocked guidelines post invites replies
    # that nobody monitors, even if the pin above needs a manual retry.
    try:
        await thread.edit(
            archived=True, locked=True,
            reason="Lock the read-only community-help post guidelines",
        )
    except discord.HTTPException as exc:
        logging.warning("SupportServer", f"Could not lock the community-help guidelines post: {exc}")
    await _support_api_pause()
    return pin_kept


def _staff_rules_panel():
    view = discord.ui.LayoutView()
    sections = support_rules_text().split("\n\n")
    items = [
        discord.ui.TextDisplay(content="# Staff guidelines\n-# Niko Support · Internal team handbook"),
        discord.ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small),
    ]
    for index, section in enumerate(sections):
        if index:
            items.append(discord.ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small))
        items.append(discord.ui.TextDisplay(content=section))
    view.add_item(discord.ui.Container(*items, accent_colour=0xC8A882))
    return view
