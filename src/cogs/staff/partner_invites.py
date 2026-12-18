"""Keep partner server invites alive and update their support-server ads."""

from __future__ import annotations

import asyncio

from discord.ext import commands

from utils import logging, partners


class PartnerInviteCog(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self._locks: dict[int, asyncio.Lock] = {}
        self._startup_started = False

    def _lock(self, guild_id: int) -> asyncio.Lock:
        guild_id = int(guild_id)
        lock = self._locks.get(guild_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[guild_id] = lock
        return lock

    async def _repair(self, guild_id: int, *, guild=None) -> None:
        pool = getattr(self.bot, "cxn", None)
        if pool is None:
            return
        async with self._lock(guild_id):
            try:
                row = await partners.get_partner_by_guild(pool, guild_id)
            except Exception as error:
                logging.warning("Partners", f"Could not load partner {guild_id}: {error}")
                return
            if row is None or str(row.get("status") or "") != "active":
                return
            if guild is None:
                getter = getattr(self.bot, "get_guild", None)
                guild = getter(int(guild_id)) if callable(getter) else None
            await partners.repair_partner_invite(self.bot, row, guild=guild)

    @commands.Cog.listener()
    async def on_invite_delete(self, invite):
        guild = getattr(invite, "guild", None)
        guild_id = getattr(guild, "id", None)
        if not guild_id:
            return
        pool = getattr(self.bot, "cxn", None)
        if pool is None:
            return
        try:
            row = await partners.get_partner_by_guild(pool, guild_id)
        except Exception:
            return
        if row is None or str(row.get("status") or "") != "active":
            return
        deleted_code = str(getattr(invite, "code", None) or partners.invite_code(getattr(invite, "url", "")))
        stored_code = str(row.get("invite_code") or partners.invite_code(row.get("invite_url")))
        if stored_code and deleted_code and deleted_code != stored_code:
            return
        getter = getattr(self.bot, "get_guild", None)
        guild = getter(int(guild_id)) if callable(getter) else guild
        await self._repair(int(guild_id), guild=guild)

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel):
        guild = getattr(channel, "guild", None)
        guild_id = getattr(guild, "id", None)
        if not guild_id:
            return
        pool = getattr(self.bot, "cxn", None)
        if pool is None:
            return
        try:
            row = await partners.get_partner_by_guild(pool, guild_id)
        except Exception:
            return
        if row is None or str(row.get("status") or "") != "active":
            return
        stored_channel = row.get("invite_channel_id")
        if not stored_channel or str(getattr(channel, "id", "")) != str(stored_channel):
            return
        getter = getattr(self.bot, "get_guild", None)
        guild = getter(int(guild_id)) if callable(getter) else guild
        await self._repair(int(guild_id), guild=guild)

    @commands.Cog.listener()
    async def on_ready(self):
        if self._startup_started:
            return
        pool = getattr(self.bot, "cxn", None)
        if pool is None:
            return
        self._startup_started = True
        try:
            rows = await partners.list_partners(pool)
        except Exception as error:
            self._startup_started = False
            logging.warning("Partners", f"Could not load partner invites: {error}")
            return
        for row in rows:
            if str(row.get("status") or "") != "active":
                continue
            try:
                needs_repair = (
                    int(row.get("ad_format_version") or 1) != partners.PARTNER_AD_FORMAT_VERSION
                    or not await partners.partner_invite_is_valid(self.bot, row)
                    or not row.get("support_message_id")
                )
                if needs_repair:
                    await self._repair(int(row["guild_id"]))
            except Exception as error:
                logging.warning("Partners", f"Could not check partner invite for {row.get('slug')}: {error}")


async def setup(bot):
    await bot.add_cog(PartnerInviteCog(bot))
