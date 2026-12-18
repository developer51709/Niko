"""Watch the public support channels for leaked Niko developer API keys.

A leaked key is revoked as soon as a message containing it is seen. The bot
keeps the original message so support can still help with the user's issue,
then posts a short notice that mentions the key owner. The notice carries a persistent button whose custom id
is handled by ``on_interaction``; clicking it opens an ephemeral, paginated
explanation that still works after a restart because no view state is stored.
"""

from __future__ import annotations

import re

import discord
from discord.ext import commands

from cogs.staff.support_server import CHANNEL_SPECS, get_support_ids
from config.ids import SUPPORT_GUILD
from config.links import WEBSITE
from utils import logging
from utils.stateless_views import CallbackOnlyButton, CallbackOnlyLayoutView

#: Raw keys are ``niko_dev_`` followed by a URL-safe secret. The long minimum
#: keeps ordinary words from matching while still accepting any future longer
#: token that the portal hashes and recognises.
API_KEY_PATTERN = re.compile(
    r"(?<![A-Za-z0-9_-])niko_dev_[A-Za-z0-9_-]{20,}(?![A-Za-z0-9_-])"
)

API_KEY_LEAK_BUTTON_ID = "niko:developer:key-leak:help"
API_KEY_LEAK_PAGE_PREFIX = "niko:developer:key-leak:page:"

PORTAL_KEYS_URL = f"{WEBSITE}/dashboard/developer/keys"
POLICIES_URL = f"{WEBSITE}/developers/policies"
SUPPORT_DOCS_URL = f"{WEBSITE}/developers/support"

#: Channel keys in the support-server blueprint that are visible to the public.
PUBLIC_CHANNEL_KEYS = frozenset(
    key
    for key, (_category, _name, kind, staff_only) in CHANNEL_SPECS.items()
    if not staff_only and kind != "voice"
)
PUBLIC_CHANNEL_NAMES = frozenset(
    name
    for _category, name, kind, staff_only in CHANNEL_SPECS.values()
    if not staff_only and kind != "voice"
)

LEAK_EXPLANATION_PAGES: tuple[str, ...] = (
    (
        "### Why was this key revoked?\n"
        "Niko's automated security filter found a Niko developer API key in a public support server channel. "
        "Anyone who could see that message could copy the key and make requests as your integration, so the key "
        "was revoked immediately. The message was not deleted, so support can still see what you needed help with.\n\n"
        "This is a safety action, not a penalty. Your developer account and applications are not suspended, and "
        "your other active keys are not changed."
    ),
    (
        "### What happens now?\n"
        "- The exposed key no longer works for any API request.\n"
        "- A revoked key cannot be restored or un-revoked.\n"
        "- You can check your keys and recent usage in the Developer portal.\n\n"
        f"Open the [API keys page]({PORTAL_KEYS_URL}) to see the revoked key. "
        "If you need help, open a support ticket in the support server. Do not post the key again."
    ),
    (
        "### Rotate the key safely\n"
        "Create a replacement key and switch your integration to it:\n"
        f"1. Open the [API keys page]({PORTAL_KEYS_URL}) in the Developer portal.\n"
        "2. Create a new key with only the permissions your integration needs. If the old key was bound to an "
        "application, choose the same application.\n"
        "3. Copy the new secret once and store it in your server-side secret manager or environment variables.\n"
        "4. Deploy or restart your integration and confirm its requests succeed.\n"
        "5. Delete the old revoked key from the portal when you no longer need its record."
    ),
    (
        "### Keep the new key private\n"
        "- Never paste API keys into Discord, tickets, support posts, screenshots, public repositories, or "
        "browser or mobile code.\n"
        "- Use environment variables or a secret manager, and keep one key per integration.\n"
        "- If a key is exposed again, Niko will revoke it again automatically.\n\n"
        f"Read the [developer policies]({POLICIES_URL}) and the [support guide]({SUPPORT_DOCS_URL}) for more help."
    ),
)


def _safe_label(value, limit: int = 60) -> str:
    """Keep user-controlled key names safe inside a markdown code span."""
    text = " ".join(str(value or "").split()).replace("`", "'").replace("@", "@\u200b")
    return text[:limit] or "API key"


def _is_private_thread(channel) -> bool:
    private_type = getattr(discord.ChannelType, "private_thread", None)
    if private_type is not None and getattr(channel, "type", None) == private_type:
        return True
    checker = getattr(channel, "is_private", None)
    if callable(checker):
        try:
            return bool(checker())
        except Exception:
            return False
    return bool(checker) if checker is not None else False


async def is_public_support_channel(bot, channel) -> bool:
    """Whether a message in *channel* is visible to the public in the support server."""
    guild = getattr(channel, "guild", None)
    if guild is None or getattr(guild, "id", None) != SUPPORT_GUILD:
        return False

    try:
        config = await get_support_ids(bot)
    except Exception as error:
        logging.warning("DeveloperAPI", f"Could not read support channel config: {error}")
        config = {}
    channels = config.get("channels") if isinstance(config, dict) else {}
    public_ids: set[int] = set()
    if isinstance(channels, dict):
        for key in PUBLIC_CHANNEL_KEYS:
            raw_id = channels.get(key)
            if raw_id is None:
                continue
            try:
                public_ids.add(int(raw_id))
            except (TypeError, ValueError):
                continue

    channel_id = getattr(channel, "id", None)
    parent = getattr(channel, "parent", None)
    parent_id = getattr(channel, "parent_id", None) or getattr(parent, "id", None)
    if public_ids:
        if channel_id in public_ids:
            return True
        return parent_id in public_ids and not _is_private_thread(channel)

    # If the support setup has not stored channel ids yet, fall back to the
    # canonical channel names and then to @everyone visibility.
    channel_name = str(getattr(channel, "name", "") or "")
    if channel_name in PUBLIC_CHANNEL_NAMES:
        return not _is_private_thread(channel)
    parent_name = str(getattr(parent, "name", "") or "")
    if parent_name in PUBLIC_CHANNEL_NAMES:
        return not _is_private_thread(channel)
    try:
        return bool(channel.permissions_for(guild.default_role).view_channel)
    except Exception:
        return False


def leak_notice_view(user_id: str, keys: list[dict]) -> CallbackOnlyLayoutView:
    """The notice posted in the support channel, with its persistent button."""
    user_ref = f"<@{user_id}>" if str(user_id or "").isdigit() else "Developer"
    if len(keys) == 1:
        key = keys[0]
        name = _safe_label(key.get("name"))
        prefix = _safe_label(key.get("prefix"), 32)
        key_line = f"**Key:** `{name}`" + (f" (`{prefix}…`)" if prefix else "")
    else:
        names = ", ".join(f"`{_safe_label(key.get('name'))}`" for key in keys[:5])
        key_line = f"**Keys revoked:** {len(keys)} — {names}"

    view = CallbackOnlyLayoutView(timeout=None)
    view.add_item(discord.ui.Container(
        discord.ui.TextDisplay(content=(
            "### API key revoked\n"
            f"{user_ref}, a Niko developer API key you own appeared in a public support server message and "
            "was revoked automatically for security.\n"
            f"{key_line}\n"
            "Use the button below to see why it was revoked and how to rotate it so your integration can "
            "keep using the API."
        )),
        discord.ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small),
        discord.ui.ActionRow(
            CallbackOnlyButton(
                label="Why was my key revoked?",
                style=discord.ButtonStyle.primary,
                custom_id=API_KEY_LEAK_BUTTON_ID,
            ),
        ),
        accent_colour=discord.Colour.red(),
    ))
    return view


def leak_explanation_view(page: int = 0) -> CallbackOnlyLayoutView:
    """One page of the ephemeral explanation opened by the notice button."""
    total = len(LEAK_EXPLANATION_PAGES)
    try:
        current = int(page)
    except (TypeError, ValueError):
        current = 0
    current = max(0, min(current, total - 1))

    children: list[discord.ui.Item] = [
        discord.ui.TextDisplay(content=LEAK_EXPLANATION_PAGES[current]),
        discord.ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small),
    ]
    buttons: list[discord.ui.Item] = []
    if current > 0:
        buttons.append(CallbackOnlyButton(
            label="Previous",
            style=discord.ButtonStyle.secondary,
            custom_id=f"{API_KEY_LEAK_PAGE_PREFIX}{current - 1}",
        ))
    if current < total - 1:
        buttons.append(CallbackOnlyButton(
            label="Next",
            style=discord.ButtonStyle.primary,
            custom_id=f"{API_KEY_LEAK_PAGE_PREFIX}{current + 1}",
        ))
    if buttons:
        children.append(discord.ui.ActionRow(*buttons))
    children.append(discord.ui.TextDisplay(
        content=f"-# Page {current + 1} of {total} · Only you can see this explanation."
    ))

    view = CallbackOnlyLayoutView(timeout=None)
    view.add_item(discord.ui.Container(*children, accent_colour=discord.Colour.red()))
    return view


def _owner_allowed_mentions(user_ids) -> discord.AllowedMentions:
    users = []
    for user_id in user_ids:
        try:
            users.append(discord.Object(id=int(user_id)))
        except (TypeError, ValueError):
            continue
    return discord.AllowedMentions(users=users, roles=False, everyone=False)


class APIKeyGuard(commands.Cog):
    """Revoke exposed developer API keys and explain how to rotate them."""

    def __init__(self, bot):
        self.bot = bot

    async def _safe_handle_message(self, message: discord.Message) -> None:
        try:
            await self._handle_message(message)
        except Exception as error:
            logging.error("DeveloperAPI", f"API key leak guard failed: {error}")

    async def _handle_message(self, message: discord.Message) -> None:
        guild = getattr(message, "guild", None)
        if guild is None or getattr(guild, "id", None) != SUPPORT_GUILD:
            return
        author = getattr(message, "author", None)
        if getattr(author, "bot", False) or getattr(message, "webhook_id", None):
            return
        content = getattr(message, "content", "") or ""
        tokens = list(dict.fromkeys(API_KEY_PATTERN.findall(content)))
        if not tokens:
            return
        channel = getattr(message, "channel", None)
        if not await is_public_support_channel(self.bot, channel):
            return

        from webapp.developer import portal

        revoked: list[dict] = []
        for token in tokens:
            try:
                info = portal.revoke_leaked_key(token)
            except Exception as error:
                logging.error("DeveloperAPI", f"Could not revoke a leaked API key: {error}")
                continue
            if info is None:
                continue
            if info.get("revoked"):
                revoked.append(info)
                logging.warning(
                    "DeveloperAPI",
                    f"Revoked leaked API key {info.get('prefix') or info.get('id')} for user "
                    f"{info.get('user_id')} in support channel {getattr(channel, 'id', '?')}.",
                )

        if not revoked:
            return

        by_owner: dict[str, list[dict]] = {}
        for info in revoked:
            by_owner.setdefault(str(info.get("user_id") or ""), []).append(info)

        for user_id, keys in by_owner.items():
            if not user_id:
                continue
            try:
                await channel.send(
                    view=leak_notice_view(user_id, keys),
                    allowed_mentions=_owner_allowed_mentions([user_id]),
                )
            except Exception as error:
                logging.warning(
                    "DeveloperAPI",
                    f"Could not post the API key revocation notice for {user_id}: {error}",
                )

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        await self._safe_handle_message(message)

    @commands.Cog.listener()
    async def on_message_edit(self, before: discord.Message, after: discord.Message):
        if (getattr(before, "content", "") or "") == (getattr(after, "content", "") or ""):
            return
        await self._safe_handle_message(after)

    @commands.Cog.listener()
    async def on_interaction(self, interaction: discord.Interaction):
        if getattr(interaction, "type", discord.InteractionType.component) != discord.InteractionType.component:
            return
        custom_id = (getattr(interaction, "data", None) or {}).get("custom_id") or ""
        if custom_id == API_KEY_LEAK_BUTTON_ID:
            try:
                await interaction.response.send_message(
                    view=leak_explanation_view(0),
                    ephemeral=True,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            except Exception as error:
                logging.warning("DeveloperAPI", f"Could not open the API key explanation: {error}")
            return
        if not custom_id.startswith(API_KEY_LEAK_PAGE_PREFIX):
            return
        try:
            page = int(custom_id[len(API_KEY_LEAK_PAGE_PREFIX):])
        except ValueError:
            return
        try:
            await interaction.response.edit_message(
                view=leak_explanation_view(page),
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except Exception as error:
            logging.warning("DeveloperAPI", f"Could not change the API key explanation page: {error}")


async def setup(bot):
    await bot.add_cog(APIKeyGuard(bot))
