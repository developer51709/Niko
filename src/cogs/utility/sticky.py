"""
Sticky Messages — keep a chosen message pinned to the bottom of a channel.

Commands (`sticky` group):
    sticky set <message>   — create or update the sticky message for this channel
    sticky remove          — remove the sticky message from this channel
    sticky list             — list every channel with an active sticky in this server

Behaviour: whenever a new human message is sent in a channel with an active
sticky, or Niko posts to a configured starboard, level-up, or suggestion
channel, the old sticky is reposted after a short debounce window. Niko's own
sticky reposts are ignored to prevent repost loops.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Optional

import discord
from discord.ext import commands

from config.emojis import get_emoji

from utils.command_locales import command_texts
from utils.i18n import make_flat_msg
from utils.locales import load_locales

CMDS = command_texts(__package__)
MESSAGES = load_locales(__package__, "misc")
msg = make_flat_msg(MESSAGES)

#: The guild settings collection; ``channel_id`` is its key.
COLLECTION = "sticky_messages"

MAX_CONTENT_LEN = 1000
MAX_STICKIES_PER_GUILD = 50
REPOST_DELAY = 3.0  # seconds — debounce window so bursts only trigger one repost
DEFAULT_COLOR = 0x5865F2


def _sticky_view(content: str, color: int, locale=None) -> discord.ui.LayoutView:
    view = discord.ui.LayoutView()
    view.add_item(discord.ui.Container(
        discord.ui.TextDisplay(content=msg(locale, "sticky_title")),
        discord.ui.Separator(),
        discord.ui.TextDisplay(content=f"{content}"),
        accent_colour=discord.Colour(color),
    ))
    return view


def _feedback(content: str, ok: bool = True) -> discord.ui.LayoutView:
    view = discord.ui.LayoutView()
    view.add_item(discord.ui.Container(
        discord.ui.TextDisplay(content=f"{get_emoji('tick') if ok else get_emoji('cross')} {content}"),
        accent_colour=discord.Colour.green() if ok else discord.Colour.red(),
    ))
    return view


class StickyCog(commands.Cog, name="Sticky"):
    """Keep a message stuck to the bottom of a channel."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._pending: set[int] = set()  # channel_ids with a repost currently scheduled
        self._own_sticky_ids: set[int] = set()  # active sticky post IDs, including unsaved reposts

    # ── database helpers ────────────────────────────────────────────────

    async def _get(self, guild_id: int, channel_id: int) -> Optional[dict]:
        """Fetch a sticky entry from the database."""
        return await self.bot.cxn.documents(COLLECTION).read_one(
            {"channel_id": channel_id}
        )

    async def _get_count(self, guild_id: int) -> int:
        """Count sticky messages in a guild."""
        return await self.bot.cxn.documents(COLLECTION).count({"guild_id": guild_id})

    async def _save(self, document: dict) -> None:
        """Create or replace the sticky for the document's channel."""
        await self.bot.cxn.documents(COLLECTION).write(document)

    async def _remove(self, channel_id: int) -> None:
        await self.bot.cxn.documents(COLLECTION).delete({"channel_id": channel_id})

    async def _set_message_id(self, channel_id: int, message_id: int) -> None:
        await self.bot.cxn.documents(COLLECTION).update(
            {"channel_id": channel_id}, {"$set": {"message_id": message_id}}
        )

    # ── commands ─────────────────────────────────────────────────────────

    @commands.hybrid_group(
        name="sticky",
        description=CMDS.text("sticky.description"),
        invoke_without_command=True,
    )
    @commands.guild_only()
    async def sticky(self, ctx: commands.Context):
        prefix = ctx.prefix or "."
        view = discord.ui.LayoutView()
        view.add_item(discord.ui.Container(
            discord.ui.TextDisplay(content=msg(ctx, "sticky_help_title")),
            discord.ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small),
            discord.ui.TextDisplay(
                content=msg(ctx, "sticky_help_body", prefix=prefix)
            ),
        ))
        await ctx.send(view=view, allowed_mentions=discord.AllowedMentions.none())

    @sticky.command(
        name="set",
        description=CMDS.text("sticky.set.description"),
        help=CMDS.help("sticky.set"),
    )
    @commands.has_permissions(manage_messages=True)
    @commands.guild_only()
    async def sticky_set(self, ctx: commands.Context, *, message: str):
        message = message.strip()
        ephemeral = bool(ctx.interaction)

        if not message:
            return await ctx.send(
                view=_feedback(msg(ctx, "sticky_set_missing"), ok=False),
                ephemeral=ephemeral,
            )
        if len(message) > MAX_CONTENT_LEN:
            return await ctx.send(
                view=_feedback(
                    msg(ctx, "sticky_too_long", max=MAX_CONTENT_LEN), ok=False
                ),
                ephemeral=ephemeral,
            )

        existing = await self._get(ctx.guild.id, ctx.channel.id)
        if existing is None:
            count = await self._get_count(ctx.guild.id)
            if count >= MAX_STICKIES_PER_GUILD:
                return await ctx.send(
                    view=_feedback(
                        msg(ctx, "sticky_max", max=MAX_STICKIES_PER_GUILD), ok=False
                    ),
                    ephemeral=ephemeral,
                )

        # Delete the previous sticky post (if any) before sending the new one.
        old_message_id = existing.get("message_id") if existing else None
        if old_message_id:
            self._own_sticky_ids.discard(int(old_message_id))
            try:
                old_msg = await ctx.channel.fetch_message(old_message_id)
                await old_msg.delete()
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                pass

        color = existing.get("color") if existing else DEFAULT_COLOR

        try:
            posted = await ctx.channel.send(view=_sticky_view(message, color, ctx))
            self._own_sticky_ids.add(posted.id)
        except discord.Forbidden:
            return await ctx.send(
                view=_feedback(msg(ctx, "sticky_no_permission"), ok=False),
                ephemeral=ephemeral,
            )

        # One write for both cases: the replace keeps the row's creator and
        # creation time, which the old UPDATE left alone.
        await self._save({
            "channel_id": ctx.channel.id,
            "guild_id": ctx.guild.id,
            "content": message,
            "color": color,
            "message_id": posted.id,
            "created_by": (existing or {}).get("created_by", ctx.author.id),
            "created_at": (existing or {}).get("created_at")
            or datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
        })

        await ctx.send(
            view=_feedback(
                msg(ctx, "sticky_set" if existing is None else "sticky_updated")
            ),
            ephemeral=ephemeral,
        )

    @sticky.command(
        name="remove",
        aliases=["clear", "delete"],
        description=CMDS.text("sticky.remove.description"),
        help=CMDS.help("sticky.remove"),
    )
    @commands.has_permissions(manage_messages=True)
    @commands.guild_only()
    async def sticky_remove(self, ctx: commands.Context):
        ephemeral = bool(ctx.interaction)
        entry = await self._get(ctx.guild.id, ctx.channel.id)
        if entry is None:
            return await ctx.send(
                view=_feedback(msg(ctx, "sticky_none_here"), ok=False),
                ephemeral=ephemeral,
            )

        await self._remove(ctx.channel.id)

        if entry.get("message_id"):
            self._own_sticky_ids.discard(int(entry["message_id"]))
            try:
                old_msg = await ctx.channel.fetch_message(entry["message_id"])
                await old_msg.delete()
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                pass

        await ctx.send(view=_feedback(msg(ctx, "sticky_removed")), ephemeral=ephemeral)

    @sticky.command(
        name="list",
        description=CMDS.text("sticky.list.description"),
        help=CMDS.help("sticky.list"),
    )
    @commands.has_permissions(manage_messages=True)
    @commands.guild_only()
    async def sticky_list(self, ctx: commands.Context):
        ephemeral = bool(ctx.interaction)
        rows = await self.bot.cxn.documents(COLLECTION).read({"guild_id": ctx.guild.id})
        if not rows:
            return await ctx.send(
                view=_feedback(msg(ctx, "sticky_none_yet"), ok=False),
                ephemeral=ephemeral,
            )

        lines = []
        for row in rows:
            content = row["content"]
            preview = content[:80] + ("…" if len(content) > 80 else "")
            lines.append(f"• <#{row['channel_id']}> — {preview}")

        view = discord.ui.LayoutView()
        view.add_item(discord.ui.Container(
            discord.ui.TextDisplay(content=msg(ctx, "sticky_list_title", count=len(rows))),
            discord.ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small),
            discord.ui.TextDisplay(content="\n".join(lines)),
        ))
        await ctx.send(view=view, ephemeral=ephemeral, allowed_mentions=discord.AllowedMentions.none())

    # ── restick logic ────────────────────────────────────────────────────

    async def _is_feature_channel(self, guild_id: int, channel_id: int) -> bool:
        """Check whether the channel is configured for a Niko message feature."""
        configured_channels = (
            (
                await self.bot.cxn.documents("starboard_config").read_one(
                    {"guild_id": guild_id}
                )
                or {}
            ).get("channel_id"),
            (
                await self.bot.cxn.documents("level_config").read_one(
                    {"guild_id": guild_id}
                )
                or {}
            ).get("level_up_channel"),
            (
                await self.bot.cxn.documents("suggestion_config").read_one(
                    {"guild_id": guild_id}
                )
                or {}
            ).get("channel_id"),
        )
        return any(
            configured is not None and int(configured) == channel_id
            for configured in configured_channels
        )

    async def _schedule_repost(self, guild_id: int, channel_id: int):
        """Schedule one debounced repost for a channel with an active sticky."""
        if channel_id in self._pending:
            return

        # Reserve the channel before awaiting the DB so simultaneous gateway
        # events cannot start duplicate repost tasks.
        self._pending.add(channel_id)
        try:
            entry = await self._get(guild_id, channel_id)
            if entry is None:
                self._pending.discard(channel_id)
                return

            task = asyncio.create_task(self._repost_after_delay(guild_id, channel_id))
            task.add_done_callback(lambda t: self._pending.discard(channel_id))
        except Exception:
            self._pending.discard(channel_id)
            raise

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if not message.guild:
            return
        if message.id in self._own_sticky_ids:
            return

        entry = await self._get(message.guild.id, message.channel.id)
        if entry is None:
            return

        if message.author.bot:
            # Other bots stay ignored. Niko's posts only count in configured
            # feature channels, and the current sticky ID/pending lock prevent
            # our repost from scheduling another delete/send cycle.
            if self.bot.user is None or message.author.id != self.bot.user.id:
                return
            if message.id == entry.get("message_id") or message.channel.id in self._pending:
                return
            if not await self._is_feature_channel(message.guild.id, message.channel.id):
                return

        await self._schedule_repost(message.guild.id, message.channel.id)

    @commands.Cog.listener()
    async def on_sticky_feature_message(self, guild_id: int, channel_id: int):
        """Repost after a feature message, including level-ups without a set channel."""
        await self._schedule_repost(guild_id, channel_id)

    async def _repost_after_delay(self, guild_id: int, channel_id: int):
        try:
            await asyncio.sleep(REPOST_DELAY)

            entry = await self._get(guild_id, channel_id)
            if entry is None:
                return  # sticky was removed while we were waiting

            channel = self.bot.get_channel(channel_id)
            if channel is None:
                return

            old_message_id = entry.get("message_id")
            if old_message_id:
                self._own_sticky_ids.discard(int(old_message_id))
                try:
                    old_msg = await channel.fetch_message(old_message_id)
                    await old_msg.delete()
                except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                    pass

            try:
                posted = await channel.send(view=_sticky_view(
                    entry["content"],
                    entry.get("color", DEFAULT_COLOR),
                    getattr(channel, "guild", None),
                ))
                self._own_sticky_ids.add(posted.id)
            except (discord.Forbidden, discord.HTTPException):
                return

            await self._set_message_id(channel_id, posted.id)
        except Exception:
            # Never let a background repost task crash the event loop silently.
            pass


async def setup(bot: commands.Bot):
    await bot.add_cog(StickyCog(bot))
