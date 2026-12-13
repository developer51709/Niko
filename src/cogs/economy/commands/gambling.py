"""
Economy — gambling commands (crime, rob).
"""
import math
import random

import discord
from discord.ext import commands
from ..data import (
    _info_view, _reply, _check_achievements, locale_t,
    COOLDOWN_CRIME, COOLDOWN_ROB,
    get_emoji,
    ACCENT_GOLD, ACCENT_RED, ACCENT_BROWN,
)
from utils.cooldown import cooldown_ready_at, cooldown_view
from utils.economy.amount import resolve_amount
from utils.i18n import get_lang
from utils.locales import load_locales

from utils.command_locales import command_texts

CMDS = command_texts(__package__)

T = locale_t(load_locales("cogs.economy", "gambling"))


def _normalise_call(call: str) -> str | None:
    """The canonical side for the accepted spellings, or ``None`` if invalid."""
    call = str(call).strip().lower()
    if call in ("heads", "h"):
        return "heads"
    if call in ("tails", "t"):
        return "tails"
    return None


class _PromptContext:
    """A command-context stand-in for a press on the call prompt.

    The card helpers only read an author, a guild for the language and somewhere
    to put their view. For a component interaction that somewhere is the prompt's
    own message, so ``send`` edits it in place and ``interaction`` stays unset:
    the shared helpers then take their "send a message" route, which here edits
    the panel rather than posting a second message beside it.
    """

    interaction = None

    def __init__(self, interaction: discord.Interaction):
        self._interaction = interaction
        self.author = interaction.user
        self.guild = interaction.guild
        self.channel = interaction.channel

    async def send(self, *, view=None, **kwargs):
        return await self._interaction.edit_original_response(view=view, **kwargs)


class _CoinflipCallView(discord.ui.LayoutView):
    """Heads-or-tails buttons, shown when ``coinflip`` has no call argument."""

    def __init__(self, cog, user_id: int, amount: int, lang: str):
        super().__init__(timeout=300)
        self.cog = cog
        self.user_id = user_id
        self.amount = amount
        self.lang = lang
        heads = discord.ui.Button(
            label=T(lang, "cf_heads").capitalize(), style=discord.ButtonStyle.primary)
        tails = discord.ui.Button(
            label=T(lang, "cf_tails").capitalize(), style=discord.ButtonStyle.secondary)
        heads.callback = self._heads
        tails.callback = self._tails
        self.add_item(discord.ui.Container(
            discord.ui.TextDisplay(content=f"### {T(lang, 'cf_pick_title')}"),
            discord.ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small),
            discord.ui.TextDisplay(content=T(lang, "cf_pick_body", amount=f"{amount:,}")),
            discord.ui.ActionRow(heads, tails),
            accent_colour=ACCENT_BROWN,
        ))

    async def _heads(self, interaction: discord.Interaction):
        await self._pick(interaction, "heads")

    async def _tails(self, interaction: discord.Interaction):
        await self._pick(interaction, "tails")

    async def _pick(self, interaction: discord.Interaction, call: str):
        if interaction.user.id != self.user_id:
            return await interaction.response.send_message(
                T(self.lang, "private_panel"), ephemeral=True)
        await interaction.response.defer()
        self.stop()
        await self.cog._play_coinflip(_PromptContext(interaction), self.amount, call)


class GamblingMixin:
    """crime and rob commands."""


    @commands.hybrid_command(
        name="crime",
        description=CMDS.text("crime.description"),
        help=CMDS.help("crime"),
    )
    async def crime(self, ctx: commands.Context):
        if ctx.interaction:
            await ctx.interaction.response.defer()

        import time
        lang = get_lang(ctx)
        data = await self.get_user_economy_data(ctx.author.id)
        now = int(time.time())
        if now - int(data.get("last_crime", 0)) < COOLDOWN_CRIME:
            view = cooldown_view(
                T(lang, "crime_cd_action"),
                cooldown_ready_at(data.get("last_crime"), COOLDOWN_CRIME),
                title=T(lang, "crime_cd_title"),
                note=T(lang, "crime_cd_note"),
            )
            return await _reply(ctx, view)

        effects = data.setdefault("effects", {})
        boost   = 0.25 if effects.pop("crime_boost", 0) else 0.0
        success = random.random() < (0.5 + boost)

        if success:
            reward = random.randint(200, 500)
            if effects.pop("gambling_boost", 0):
                reward = int(reward * 1.5)
            self._credit(data, reward, "crime", T(lang, "note_crime_win"))
            title, subtitle, amount, accent = (
                T(lang, "crime_win_title"), T(lang, "crime_win_sub"), reward, ACCENT_GOLD)
        else:
            loss = random.randint(100, 300)
            loss = min(loss, int(data.get("balance", 0)))
            self._credit(data, -loss, "crime_fine", T(lang, "note_crime_loss"))
            title, subtitle, amount, accent = (
                T(lang, "crime_loss_title"), T(lang, "crime_loss_sub"), -loss, ACCENT_RED)

        data["last_crime"] = now
        _check_achievements(data)
        await self.save_user_economy_data(ctx.author.id)

        await self._send_reward_card(
            ctx, title=title, subtitle=subtitle, amount=amount, accent=accent,
            footer=T(lang, "crime_tip"),
        )


    @commands.hybrid_command(
        name="rob",
        description=CMDS.text("rob.description"),
        help=CMDS.help("rob"),
    )
    async def rob(self, ctx: commands.Context, member: discord.Member):
        if ctx.interaction:
            await ctx.interaction.response.defer()

        import time
        lang = get_lang(ctx)
        if member.id == ctx.author.id:
            return await _reply(ctx, _info_view(
                T(lang, "rob_self_title"), T(lang, "rob_self_body")))

        if member.bot:
            return await _reply(ctx, _info_view(
                T(lang, "rob_bot_title", bot=get_emoji("bot")),
                T(lang, "rob_bot_body")))

        data   = await self.get_user_economy_data(ctx.author.id)
        target = await self.get_user_economy_data(member.id)
        now = int(time.time())

        if data["balance"] < 100:
            return await _reply(ctx, _info_view(
                T(lang, "rob_broke_title"), T(lang, "rob_broke_body")))

        if target["balance"] < 100:
            return await _reply(ctx, _info_view(
                T(lang, "rob_mercy_title"), T(lang, "rob_mercy_body")))

        if now - int(data.get("last_rob", 0)) < COOLDOWN_ROB:
            view = cooldown_view(
                T(lang, "rob_cd_action"),
                cooldown_ready_at(data.get("last_rob"), COOLDOWN_ROB),
                title=T(lang, "rob_cd_title"),
            )
            return await _reply(ctx, view)

        target_effects = target.setdefault("effects", {})
        if target_effects.pop("rob_shield", 0):
            data["last_rob"] = now
            await self.save_user_economy_data(ctx.author.id)
            await self.save_user_economy_data(member.id)
            return await _reply(ctx, _info_view(
                T(lang, "rob_shield_title"),
                T(lang, "rob_shield_body", name=member.display_name),
            ))

        success = random.random() < 0.4
        effects = data.setdefault("effects", {})
        if success:
            amount = random.randint(10, min(target["balance"], 500))
            if effects.pop("gambling_boost", 0):
                amount = int(amount * 1.5)
            self._credit(data, amount, "rob",
                         T(lang, "note_rob_win", name=member.display_name))
            self._credit(target, -amount, "robbed",
                         T(lang, "note_robbed", name=ctx.author.display_name))
            title, subtitle, accent = (
                T(lang, "rob_win_title"),
                T(lang, "rob_win_sub", name=member.display_name),
                ACCENT_GOLD,
            )
            shown_amount = amount
        else:
            loss = 150
            loss = min(loss, int(data.get("balance", 0)))
            self._credit(data, -loss, "rob_fail",
                         T(lang, "note_rob_fail", name=member.display_name))
            self._credit(target, loss, "rob_apology",
                         T(lang, "note_rob_apology", name=ctx.author.display_name))
            title, subtitle, accent = (
                T(lang, "rob_fail_title"),
                T(lang, "rob_fail_sub", name=member.display_name),
                ACCENT_RED,
            )
            shown_amount = -loss

        data["last_rob"] = now
        _check_achievements(data)
        await self.save_user_economy_data(ctx.author.id)
        await self.save_user_economy_data(member.id)
        await self._send_reward_card(ctx, title=title, subtitle=subtitle, amount=shown_amount, accent=accent)


    @commands.hybrid_command(
        name="coinflip", aliases=["cf"],
        description=CMDS.text("coinflip.description"),
        help=CMDS.help("coinflip"),
    )
    async def coinflip(self, ctx: commands.Context, amount: str, call: str = None):
        if ctx.interaction:
            await ctx.interaction.response.defer()

        lang = get_lang(ctx)
        data = await self.get_user_economy_data(ctx.author.id)
        # ``all`` stakes the whole wallet, so the balance has to be known before
        # the amount can be checked.
        amount = resolve_amount(amount, int(data.get("balance", 0)))
        if amount is None or amount <= 0:
            return await self._send_err(ctx, T(lang, "bad_amount_title"), T(lang, "bad_bet_body"))

        if int(data.get("balance", 0)) < amount:
            return await self._send_err(
                ctx, T(lang, "no_cash_title"),
                T(lang, "no_cash_body", amount=f"{amount:,}", balance=f"{data['balance']:,}"))

        # With no call, ask with buttons instead of quietly betting heads.
        if call is None:
            panel = _CoinflipCallView(self, ctx.author.id, amount, lang)
            if ctx.interaction:
                return await ctx.interaction.followup.send(view=panel, ephemeral=True)
            return await ctx.send(view=panel)

        side = _normalise_call(call)
        if side is None:
            return await self._send_err(
                ctx, T(lang, "cf_bad_call_title"), T(lang, "cf_bad_call_body"))
        await self._play_coinflip(ctx, amount, side)

    async def _play_coinflip(self, ctx, amount: int, call: str):
        """Flip for a validated bet and post the reward card.

        Shared by the command and the prompt's buttons, so a press turns the
        prompt into the same card the command would have posted.
        """
        lang = get_lang(ctx)
        data = await self.get_user_economy_data(ctx.author.id)
        if int(data.get("balance", 0)) < amount:
            return await self._send_err(
                ctx, T(lang, "no_cash_title"),
                T(lang, "no_cash_body", amount=f"{amount:,}", balance=f"{data['balance']:,}"))

        call_name = T(lang, "cf_heads" if call == "heads" else "cf_tails")

        effects = data.setdefault("effects", {})
        has_booster = effects.pop("coin_booster", 0)
        # One roll picks the side. The booster only loads the coin (60/40); a
        # second roll would halve the win chance without changing the payout.
        heads_chance = 0.60 if has_booster else 0.50
        result = "heads" if random.random() < heads_chance else "tails"
        result_name = T(lang, "cf_heads" if result == "heads" else "cf_tails")
        won = result == call

        if won:
            profit = amount
            self._credit(data, profit, "coinflip_win",
                         T(lang, "note_cf_win", call=call_name))
            title = T(lang, "cf_heads_title" if result == "heads" else "cf_tails_title")
            subtitle, accent, shown = (
                T(lang, "cf_win_sub", call=call_name), ACCENT_GOLD, profit)
        else:
            self._credit(data, -amount, "coinflip_loss",
                         T(lang, "note_cf_loss", result=result_name))
            title = T(lang, "cf_heads_title" if result == "heads" else "cf_tails_title")
            subtitle, accent, shown = (
                T(lang, "cf_loss_sub", call=call_name, result=result_name),
                ACCENT_RED, -amount)

        footer = T(lang, "cf_booster") if has_booster else ""

        _check_achievements(data)
        await self.save_user_economy_data(ctx.author.id)
        await self._send_reward_card(
            ctx, title=title, subtitle=subtitle, amount=shown, accent=accent, footer=footer,
        )

    @commands.hybrid_command(
        name="dice", aliases=["roll"],
        description=CMDS.text("dice.description"),
        help=CMDS.help("dice"),
    )
    async def dice(self, ctx: commands.Context, amount: str, target: int = 50):
        if ctx.interaction:
            await ctx.interaction.response.defer()

        lang = get_lang(ctx)
        data = await self.get_user_economy_data(ctx.author.id)
        # ``all`` stakes the whole wallet, so the balance is read first.
        amount = resolve_amount(amount, int(data.get("balance", 0)))
        if amount is None or amount <= 0:
            return await self._send_err(ctx, T(lang, "bad_amount_title"), T(lang, "bad_bet_body"))

        if int(data.get("balance", 0)) < amount:
            return await self._send_err(
                ctx, T(lang, "no_cash_title"),
                T(lang, "no_cash_body", amount=f"{amount:,}", balance=f"{data['balance']:,}"))

        # A target of 1 wins on every roll, so it is not a bet; the payout
        # would be capped at 50x and print coins.
        if not 2 <= target <= 99:
            return await self._send_err(
                ctx, T(lang, "dice_bad_target_title"), T(lang, "dice_bad_target_body"))

        roll = random.randint(1, 100)
        won = roll >= target

        # A roll wins on ``target`` to 100, so the chance is (101 - target) / 100
        # and the fair payout is its inverse. Rounded down: rounding up would
        # pay more than fair and make every target a slow coin printer.
        chance = (101 - target) / 100
        multiplier = math.floor(min(1 / chance, 50.0) * 100) / 100

        effects = data.setdefault("effects", {})
        if won:
            profit = int(amount * multiplier)
            if effects.pop("gambling_boost", 0):
                profit = int(profit * 1.5)
            self._credit(data, profit, "dice_win", T(lang, "note_dice", roll=roll, target=target))
            title = T(lang, "dice_win_title")
            subtitle = T(lang, "dice_win_sub", roll=roll, target=target, mult=f"{multiplier:.1f}")
            accent = ACCENT_GOLD
            shown = profit
        else:
            self._credit(data, -amount, "dice_loss", T(lang, "note_dice", roll=roll, target=target))
            title = T(lang, "dice_loss_title")
            subtitle = T(lang, "dice_loss_sub", roll=roll, target=target)
            accent = ACCENT_RED
            shown = -amount

        _check_achievements(data)
        await self.save_user_economy_data(ctx.author.id)
        await self._send_reward_card(
            ctx, title=title, subtitle=subtitle, amount=shown, accent=accent,
        )

    async def _send_err(self, ctx, title: str, body: str):
        await _reply(ctx, _info_view(title, body))
