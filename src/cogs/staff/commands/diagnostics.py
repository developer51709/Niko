"""``.staff ping`` and the guild-inspection tooling behind it."""

import asyncio
import os
import time

import psutil
import discord
from discord.ext import commands

from config.emojis import get_emoji
from cogs.staff.base import CMDS, StaffCommands


class DiagnosticsCommands:
    """Health, memory and guild inspection for staff."""

    @StaffCommands.staff.command(name="status", help=CMDS.help("devstatus"), hidden=True)
    async def status(self, ctx):
        """Latency, uptime, memory and task count in one panel."""
        before = time.monotonic()
        message = await ctx.send("Checking status…")
        roundtrip = (time.monotonic() - before) * 1000

        delta = time.time() - self.start_time
        days, remainder = divmod(delta, 86400)
        hours, remainder = divmod(remainder, 3600)
        minutes, seconds = divmod(remainder, 60)
        uptime = " ".join(
            part for part in (
                f"{int(days)}d" if days else "",
                f"{int(hours)}h",
                f"{int(minutes)}m",
                f"{int(seconds)}s",
            ) if part
        )

        memory = "N/A"
        try:
            process = psutil.Process(os.getpid())
            rss = process.memory_info().rss / 1024 / 1024
            memory = f"{rss:.2f} MB ({process.memory_percent():.1f}%)"
        except Exception:
            pass

        view = discord.ui.LayoutView()
        view.add_item(discord.ui.Container(
            discord.ui.TextDisplay(content=f"## {get_emoji('stats')} Bot Status"),
            discord.ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small),
            discord.ui.TextDisplay(content=(
                "### Latency\n"
                f"**Roundtrip:** `{roundtrip:.2f}ms`\n"
                f"**Websocket:** `{self.bot.latency * 1000:.2f}ms`"
            )),
            discord.ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small),
            discord.ui.TextDisplay(content=(
                "### Runtime\n"
                f"**Uptime:** `{uptime}`\n"
                f"**Memory (RSS):** `{memory}`\n"
                f"**Asyncio tasks:** `{len(asyncio.all_tasks())}`"
            )),
        ))
        await message.edit(content=None, view=view)

    @StaffCommands.staff.command(name="guild", help=CMDS.help("devguild"), hidden=True)
    async def guild_info(self, ctx, guild_id: int = None):
        if guild_id:
            g = self.bot.get_guild(guild_id)
            if not g:
                return await ctx.send("Guild not found.")
        else:
            g = ctx.guild
        view = discord.ui.LayoutView()
        container = discord.ui.Container(
            discord.ui.TextDisplay(
                content=f"## ℹ️ Guild Information\nGuild: {g.name}"
            ),
            discord.ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small),
            discord.ui.TextDisplay(
                content=f"### Details\n\n**ID:** `{g.id}`\n**Members:** `{g.member_count}`\n**Owner:** `{g.owner}`\n**Channels:** `{len(g.channels)}`\n**Roles:** `{len(g.roles)}`\n**Created:** `{g.created_at.strftime('%Y-%m-%d %H:%M:%S')}`"
            )
        )
        view.add_item(container)
        await ctx.send(view=view)
