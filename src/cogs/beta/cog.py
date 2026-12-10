"""The hidden ``.beta`` command set.

Beta access itself is granted by staff with ``.staff beta add``. These commands
are the member's side of it: switch beta mode on, switch it off, and read what
is in beta. Nothing here is listed in the help panel, and a member without a
grant gets the same refusal as every other beta-gated feature.
"""

import discord
from discord.ext import commands

from cogs.system.error_handler import beta_access
from utils import logging
from utils.beta_experiments import active as active_experiments
from utils.premium import BetaAccess

from .views import ExperimentsView

PREFIX_FALLBACK = "."


class Beta(commands.Cog):
    """Switch beta features on or off, and list the experiments."""

    def __init__(self, bot):
        self.bot = bot

    def _card(self, text: str, colour: discord.Colour | None = None) -> discord.ui.LayoutView:
        view = discord.ui.LayoutView(timeout=120)
        view.add_item(discord.ui.Container(discord.ui.TextDisplay(content=text), accent_colour=colour))
        return view

    async def _prefix(self, ctx) -> str:
        from utils.prefix_manager import resolve_prefix

        try:
            return await resolve_prefix(self.bot, ctx)
        except Exception:
            return PREFIX_FALLBACK

    @commands.group(name="beta", invoke_without_command=True, hidden=True)
    @beta_access()
    async def beta(self, ctx: commands.Context):
        prefix = await self._prefix(ctx)
        await ctx.send(
            view=self._card(
                "### Beta\n"
                f"`{prefix}beta enable` — use beta versions of commands\n"
                f"`{prefix}beta disable` — use the normal versions\n"
                f"`{prefix}beta experiments` — list what is in beta",
                discord.Color.gold(),
            )
        )

    @beta.command(name="enable", hidden=True)
    @beta_access()
    async def beta_enable(self, ctx: commands.Context):
        """Turn beta mode on for this member."""
        try:
            enabled = await BetaAccess.mode_enabled(self.bot.cxn, ctx.author.id)
            if not enabled:
                await BetaAccess.set_mode(self.bot.cxn, ctx.author.id, True)
        except Exception as exc:
            logging.warning("Beta", f"Could not enable beta mode for {ctx.author.id}: {exc}")
            return await ctx.send(view=self._card("Beta mode could not be saved. Try again."))

        if enabled:
            return await ctx.send(view=self._card("Beta mode is already on."))
        prefix = await self._prefix(ctx)
        await ctx.send(
            view=self._card(
                "### Beta mode on\n"
                "Commands with a beta version now use it for you. "
                "Other members keep the normal commands. "
                f"Use `{prefix}beta disable` to go back.",
                discord.Color.green(),
            )
        )

    @beta.command(name="disable", hidden=True)
    @beta_access()
    async def beta_disable(self, ctx: commands.Context):
        """Turn beta mode off for this member."""
        try:
            enabled = await BetaAccess.mode_enabled(self.bot.cxn, ctx.author.id)
            if enabled:
                await BetaAccess.set_mode(self.bot.cxn, ctx.author.id, False)
        except Exception as exc:
            logging.warning("Beta", f"Could not disable beta mode for {ctx.author.id}: {exc}")
            return await ctx.send(view=self._card("Beta mode could not be saved. Try again."))

        if not enabled:
            return await ctx.send(view=self._card("Beta mode is already off."))
        prefix = await self._prefix(ctx)
        await ctx.send(
            view=self._card(
                "### Beta mode off\n"
                "You now get the same commands and features as everyone else. "
                f"Use `{prefix}beta enable` to switch back.",
                discord.Color.blurple(),
            )
        )

    @beta.command(name="experiments", aliases=["list"], hidden=True)
    @beta_access()
    async def beta_experiments(self, ctx: commands.Context):
        """List every active experiment, with a detail page for each."""
        panel = ExperimentsView(active_experiments())
        panel.message = await ctx.send(view=panel)


async def setup(bot):
    await bot.add_cog(Beta(bot))
