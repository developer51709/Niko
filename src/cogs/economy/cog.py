import json
import time

import discord
from discord import app_commands

from config.ids import SUPPORT_GUILD

from utils.guild_economy import (
    ACTIVE_GUILD_ECONOMY,
    USERS_COLLECTION as GUILD_USERS,
    accent_rgb,
    bind_guild_economy,
    current_guild_economy,
    with_guild_economy,
)
from utils.premium import is_premium
from utils.i18n import get_lang
from utils.image.cards import edit_with_card
from utils.loading_cards import hold_placeholder
from utils.locales import load_locales

from .data import *
from .data import (
    _default_guild_user,
    _get_guild_user_from_db,
    _save_guild_user_to_db,
)
from .commands.currency import CurrencyMixin
from .commands.jobs import JobsMixin
from .commands.gambling import GamblingMixin
from .commands.leaderboard import LeaderboardMixin
from .commands.shop import ShopMixin, _ShopActionView
from .commands.bank import BankMixin
from .commands.lottery import LotteryMixin
from .voting import VoteMixin

# Card footers live in the currency catalogue: they belong to the balance card
# the balance and profile commands render.
_CARD_T = locale_t(load_locales("cogs.economy", "currency"))
# Draw announcements read the support server's own language.
_LOTTO_T = locale_t(load_locales("cogs.economy", "lottery"))

# ── Account cache ────────────────────────────────────────────────────────────
# A loaded account is ~15 KB in memory (transaction log, inventory, achievements,
# season baselines), so caching every member who has ever run an economy command
# made the process grow with each execution until it held the whole table. The
# cache is a least-recently-used map of the accounts commands are working with:
# it trims itself to ``ACCOUNT_CACHE_LIMIT`` idle accounts, may sit above that
# while an unusual number of members are active at once, and never exceeds
# ``ACCOUNT_CACHE_MAX`` (~30 MB).
ACCOUNT_CACHE_LIMIT = 1024
ACCOUNT_CACHE_MAX = 2048
# How long an account has to be untouched before trimming may drop it. Longer
# than any command keeps one: a casino view holds its account for the game.
ACCOUNT_CACHE_IDLE_SECONDS = 120.0

_LOTTERY_ACCENT = discord.Colour(0xF1C40F)
_LOTTERY_EMPTY_ACCENT = discord.Colour(0x95A5A6)


def _lottery_draw_view(
    lang: str,
    *,
    winner_name: str | None,
    winner_avatar: str | None,
    payout: int,
    tickets: int,
    entrants: int,
    pot: int,
    time_left: str,
    unlocked: list[str] | None = None,
    ping_role_id: int | None = None,
) -> discord.ui.LayoutView:
    """The draw post: a gold highlight card with the winner, stats, and next draw."""
    won = bool(winner_name)
    title = _LOTTO_T(lang, "announce_title" if won else "announce_none_title")
    kicker = _LOTTO_T(lang, "announce_kicker" if won else "announce_none_kicker")
    container = discord.ui.Container(
        accent_colour=_LOTTERY_ACCENT if won else _LOTTERY_EMPTY_ACCENT,
    )
    header_lines = [f"# {title}"]
    if ping_role_id:
        header_lines.append(f"<@&{int(ping_role_id)}>")
    container.add_item(discord.ui.TextDisplay(content="\n".join(header_lines)))
    container.add_item(discord.ui.TextDisplay(content=f"-# {kicker}"))
    container.add_item(discord.ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small))
    if won:
        highlight = (
            f"## {get_emoji('trophy')} {winner_name}\n"
            f"{_LOTTO_T(lang, 'announce_winner_takes', payout=f'{payout:,}')}"
        )
        if winner_avatar:
            container.add_item(discord.ui.Section(
                discord.ui.TextDisplay(content=highlight),
                accessory=discord.ui.Thumbnail(discord.UnfurledMediaItem(url=winner_avatar)),
            ))
        else:
            container.add_item(discord.ui.TextDisplay(content=highlight))
        stats = (
            f"> **{_LOTTO_T(lang, 'announce_tickets_label')}** · {tickets:,}\n"
            f"> **{_LOTTO_T(lang, 'announce_players_label')}** · {entrants:,}\n"
            f"> **{_LOTTO_T(lang, 'announce_next_pot_label')}** · {pot:,} 🪙"
        )
        container.add_item(discord.ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small))
        container.add_item(discord.ui.TextDisplay(content=stats))
        if unlocked:
            container.add_item(discord.ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small))
            container.add_item(discord.ui.TextDisplay(
                content=_LOTTO_T(lang, "announce_unlocked", items=", ".join(unlocked)).strip(),
            ))
    else:
        container.add_item(discord.ui.TextDisplay(content=(
            f"{_LOTTO_T(lang, 'announce_none_explain')}\n\n"
            f"**{_LOTTO_T(lang, 'announce_next_pot_label')}** · {pot:,} 🪙"
        )))
    container.add_item(discord.ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small))
    footer = (
        f"{_LOTTO_T(lang, 'announce_next_draw', time=time_left)} · "
        f"{_LOTTO_T(lang, 'announce_buy_hint')}"
    )
    container.add_item(discord.ui.TextDisplay(content=f"-# {footer}"))
    view = discord.ui.LayoutView()
    view.add_item(container)
    return view


class EconomyCog(
    CurrencyMixin,
    JobsMixin,
    GamblingMixin,
    LeaderboardMixin,
    ShopMixin,
    BankMixin,
    LotteryMixin,
    VoteMixin,
    commands.Cog,
):
    """Premium economy with image cards, jobs, banking, a lottery and voting."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

        # Use database instead of JSON files. The cache holds the accounts in
        # play, in LRU order (see ACCOUNT_CACHE_LIMIT), not the whole table.
        self.economy_data: dict[str, dict] = {}
        # Accounts of premium servers that run their own economy, keyed by
        # (guild_id, user_id). Kept apart from the global cache so the two
        # economies can never see each other's balances.
        self.guild_economy_data: dict[tuple[int, str], dict] = {}
        # When each cached account was last loaded, so an account a command is
        # still working with is never evicted under it.
        self._account_used: dict[str, float] = {}
        self.lottery: dict = {}  # Will be loaded from database in setup

        # Right-click a user → the same level + wallet card, without typing a
        # command. It lives here because ``/profile`` already renders the full
        # card and both read the same economy tables.
        self._profile_menu = app_commands.ContextMenu(
            name="📊 User Profile",
            callback=self.user_profile_context,
        )
        self.bot.tree.add_command(self._profile_menu)

        self._tick_task.start()

    async def cog_load(self):
        # The shop card's Buy/Sell buttons have stable custom ids and need no
        # per-message state, so a single registration covers every shop message
        # and they keep working after a restart.
        self.bot.add_view(_ShopActionView(self, timeout=None))
        # Bind a premium server's custom economy before every command, including
        # the casino commands outside this cog that read the economy cog.
        self.bot.before_invoke(self._bind_guild_economy)

    async def _bind_guild_economy(self, ctx):
        await bind_guild_economy(self.bot, ctx)

    def cog_unload(self):
        self.bot.tree.remove_command(
            self._profile_menu.name, type=self._profile_menu.type)
        try:
            self._tick_task.cancel()
        except Exception:
            pass

    # ── Context menu: user profile ────────────────

    @with_guild_economy
    async def user_profile_context(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
    ) -> None:
        """Right-click a user → a compact level and wallet card."""
        await interaction.response.defer(ephemeral=True)
        lang = get_lang(interaction)
        lines: list[str] = [f"### {get_emoji('user')} {member.display_name}"]

        try:
            row = await self.bot.cxn.fetchrow(
                "SELECT xp, level FROM user_levels WHERE guild_id = $1 AND user_id = $2",
                interaction.guild_id, member.id,
            )
            if row:
                lines.append(
                    f"**{_CARD_T(lang, 'profile_level')}:** {row['level']}  •  "
                    f"**{_CARD_T(lang, 'profile_xp')}:** {row['xp']}"
                )
        except Exception:
            pass

        try:
            eco = await self.bot.cxn.fetchrow(
                "SELECT balance, bank FROM economy WHERE guild_id = $1 AND user_id = $2",
                interaction.guild_id, member.id,
            )
            if eco:
                lines.append(
                    f"**{_CARD_T(lang, 'profile_wallet')}:** {eco['balance']:,} ☕  •  "
                    f"**{_CARD_T(lang, 'profile_bank')}:** {eco['bank']:,} ☕"
                )
        except Exception:
            pass

        joined = (
            discord.utils.format_dt(member.joined_at, "R")
            if member.joined_at
            else _CARD_T(lang, "profile_unknown")
        )
        lines.append(f"-# {_CARD_T(lang, 'profile_joined')}: {joined}")
        lines.append(
            f"-# {_CARD_T(lang, 'profile_account')}: "
            f"{discord.utils.format_dt(member.created_at, 'R')}"
        )

        section = discord.ui.Section(
            discord.ui.TextDisplay(content="\n".join(lines)),
            accessory=discord.ui.Thumbnail(
                discord.UnfurledMediaItem(url=member.display_avatar.url)
            ),
        )
        view = discord.ui.LayoutView()
        view.add_item(discord.ui.Container(
            section, accent_colour=discord.Colour(0xc8a882)))
        await interaction.followup.send(view=view, ephemeral=True)

    # ── Persistence ──────────────────────────────────────────────────────────
    def _load_all(self) -> dict[str, dict]:
        """Legacy method - now uses database."""
        return {}

    def load_economy_data(self) -> dict[str, dict]:
        """Alias kept for backward-compat with other cogs."""
        return {}

    def save_economy_data(self) -> None:
        """Now uses database - this is a no-op for compatibility."""
        pass

    async def get_user_economy_data(self, user_id) -> dict:
        """Get user economy data from database with caching."""
        # Guard against non-integer user IDs
        try:
            user_id = int(user_id)
        except (TypeError, ValueError):
            log.warning("Economy", f"Rejected non-integer user_id: {user_id!r}")
            return _migrate_user(_default_user())
        uid = str(user_id)
        now = time.time()

        active = current_guild_economy()
        if active:
            return await self._get_guild_account(
                int(active["guild_id"]), active.get("settings") or {}, user_id, uid, now
            )

        # Check cache first. Re-inserting a hit puts the account at the end of
        # the cache, which is the recency order eviction works from.
        if uid in self.economy_data:
            data = self.economy_data.pop(uid)
            self.economy_data[uid] = data
        else:
            # Try to load from database
            data = await _get_user_from_db(self.bot, user_id)
            if data:
                self.economy_data[uid] = data
            else:
                # Create new user
                data = _default_user()
                self.economy_data[uid] = data
                await _save_user_to_db(self.bot, user_id, data)

        used = getattr(self, "_account_used", None)
        if used is None:
            self._account_used = used = {}
        used[uid] = now
        self._trim_account_cache(now)

        # The account is handed to the command now and the command is what will
        # move the counters, so this is the last moment a seasonal badge's
        # window baseline can still be the value the window opened with.
        ensure_season_baselines(data)
        return _migrate_user(data)

    async def _get_guild_account(
        self, guild_id: int, settings: dict, user_id: int, uid: str, now: float
    ) -> dict:
        """Load one account from a server's own economy, creating it if new."""
        key = (guild_id, uid)
        cache = self.guild_economy_data
        if key in cache:
            data = cache.pop(key)
            cache[key] = data
        else:
            data = await _get_guild_user_from_db(self.bot, guild_id, user_id)
            if data is None:
                data = _default_guild_user(settings.get("starting_balance", 100))
                await _save_guild_user_to_db(self.bot, guild_id, user_id, data)
            cache[key] = data
            while len(cache) > ACCOUNT_CACHE_MAX:
                cache.pop(next(iter(cache)), None)
        ensure_season_baselines(data)
        return _migrate_user(data)

    def _trim_account_cache(self, now: float) -> None:
        """Drop the least recently used accounts past the cache cap.

        Above ``ACCOUNT_CACHE_LIMIT`` only accounts that have been idle for
        ``ACCOUNT_CACHE_IDLE_SECONDS`` are dropped: the accounts a command may
        still be holding are the most recently used ones, not the oldest, and
        anything the bot just touched was saved by the command that touched it.
        Above ``ACCOUNT_CACHE_MAX`` the oldest goes regardless, so a burst of
        activity cannot turn the cap into no cap at all.
        """
        used = getattr(self, "_account_used", {})
        while len(self.economy_data) > ACCOUNT_CACHE_LIMIT:
            oldest = next(iter(self.economy_data))
            if (
                len(self.economy_data) <= ACCOUNT_CACHE_MAX
                and now - used.get(oldest, 0.0) < ACCOUNT_CACHE_IDLE_SECONDS
            ):
                return
            self.economy_data.pop(oldest, None)
            used.pop(oldest, None)

    async def save_user_economy_data(self, user_id) -> None:
        """Save a single user's data to database."""
        try:
            user_id = int(user_id)
        except (TypeError, ValueError):
            return
        uid = str(user_id)
        active = current_guild_economy()
        if active:
            key = (int(active["guild_id"]), uid)
            if key in self.guild_economy_data:
                await _save_guild_user_to_db(
                    self.bot, key[0], user_id, self.guild_economy_data[key]
                )
            return
        if uid in self.economy_data:
            await _save_user_to_db(self.bot, user_id, self.economy_data[uid])

    # ── Internal helpers ─────────────────────────────────────────────────────
    def _credit(self, data: dict, amount: int, kind: str, note: str = ""):
        amount = int(amount)
        data["balance"] = int(data.get("balance", 0)) + amount
        if amount > 0:
            data["total_earned"] = int(data.get("total_earned", 0)) + amount
        else:
            data["total_spent"] = int(data.get("total_spent", 0)) + abs(amount)
        _log_tx(data, kind, amount, note)

    def record_gamble(self, data: dict, amount: int, kind: str, note: str = "") -> list[str]:
        """Apply a casino result to an account and write it to the ledger.

        The casino cogs (blackjack, slots, roulette) live outside the economy
        mixins and used to move ``data["balance"]`` directly. That left their
        wins and losses out of ``total_earned``/``total_spent`` and, more
        visibly, out of the recent activity card on the dashboard. Every casino
        payout now goes through here so it is recorded the same way as crime,
        rob, coinflip and dice, and so gambling achievements still unlock.

        Returns the display labels of any badges the result unlocked.
        """
        amount = int(amount)
        if amount:
            self._credit(data, amount, kind, note)
        return _check_achievements(data)

    async def _net_rank(self, net_worth: int) -> int | None:
        """Global net-worth rank, counted by the database in one query.

        Ranking used to read every economy account and sort it in the bot, so
        each rank card built a copy of the whole table in memory on the event
        loop -- a spike in exactly the process that is also rendering the card.
        The dashboard ranks the same way, with a count of the accounts above
        this one, so the bot and the website agree.
        """
        active = current_guild_economy()
        try:
            if active:
                higher = await self.bot.cxn.documents(GUILD_USERS).count(
                    {"guild_id": int(active["guild_id"]), "net_worth": {"$gt": int(net_worth)}}
                )
            else:
                higher = await self.bot.cxn.documents("economy_users").count(
                    {"net_worth": {"$gt": int(net_worth)}}
                )
        except Exception as e:
            log.error("Economy", f"Error computing net-worth rank: {e}")
            return None
        return int(higher or 0) + 1

    async def _show_loading_card(self, ctx, card_type: str, **kwargs):
        """Show the matching animated loading card while a render is in flight.

        The public GIF is sent first and then edited into the finished PNG card,
        so a slow avatar fetch never leaves the member with a bare "thinking"
        state. Prefix commands get a new message; slash commands reuse the
        deferred response, so neither path leaves a duplicate card behind.

        Returns the message and the monotonic time it was posted, which the
        caller passes to :func:`hold_placeholder` before swapping the render in:
        a fast render has to wait out the placeholder's minimum time or the two
        edits can arrive at Discord out of order.

        ``**kwargs`` reach :func:`_loading_card_view` — the shop passes its row
        count and disabled controls so the placeholder matches the final card.
        """
        view = _loading_card_view(card_type, lang=get_lang(ctx), **kwargs)
        shown_at = time.monotonic()
        if ctx.interaction:
            message = await ctx.interaction.edit_original_response(view=view)
        else:
            message = await ctx.send(view=view)
        return message, shown_at

    async def _send_balance_card(self, ctx, target: discord.Member, *, title: str = "Wallet"):
        message, shown_at = await self._show_loading_card(ctx, "balance")
        data = await self.get_user_economy_data(target.id)
        avatar_bytes = await fetch_avatar_bytes(str(target.display_avatar.replace(size=256, format="png")), size=256)

        lvl      = int(data.get("level", 0))
        in_lvl   = int(data.get("xp", 0)) - total_xp_for_level(lvl)
        nxt      = xp_to_next(lvl)
        job      = get_job(data.get("job"))
        cap      = bank_cap(int(data.get("bank_tier", 0)))
        tier_name = bank_name(int(data.get("bank_tier", 0)))
        net_worth = int(data.get("balance", 0)) + int(data.get("bank", 0))
        rank     = await self._net_rank(net_worth)

        active = current_guild_economy()
        currency = "Cash"
        accent = None
        if active:
            settings = active.get("settings") or {}
            currency = settings.get("currency_name") or currency
            accent = accent_rgb(settings)
        buf = await render_balance_card(
            avatar_bytes=avatar_bytes,
            name=target.display_name,
            cash=int(data.get("balance", 0)),
            bank=int(data.get("bank", 0)),
            bank_cap_v=cap,
            bank_tier_name=tier_name,
            net_worth=net_worth,
            level=lvl,
            xp_in_level=max(0, in_lvl),
            xp_for_next=nxt,
            job_name=job["name"],
            job_emoji="",
            daily_streak=int(data.get("daily_streak", 0)),
            rank=rank,
            title=title,
            accent=accent,
            currency=currency,
        )
        prefix = await _resolve_prefix(self.bot, ctx)
        lang = get_lang(ctx)
        view = _card_view(
            title=f"{get_emoji('credit_card')} {title}",
            image_name="balance.png",
            footer_lines=[
                _CARD_T(lang, "card_footer_vault", prefix=prefix),
                _CARD_T(lang, "card_footer_earn", prefix=prefix),
            ],
        )
        await hold_placeholder(shown_at)
        await edit_with_card(message, view=view, buffer=buf, filename="balance.png")

    async def _send_reward_card(
        self,
        ctx,
        *,
        title: str,
        subtitle: str,
        amount: int,
        accent,
        footer: str = "",
        announce: str | None = None,
    ):
        message, shown_at = await self._show_loading_card(ctx, "reward")
        data = await self.get_user_economy_data(ctx.author.id)
        avatar_bytes = await fetch_avatar_bytes(
            str(ctx.author.display_avatar.replace(size=256, format="png")), size=256
        )
        new_balance = int(data.get("balance", 0))
        active = current_guild_economy()
        currency = ""
        if active:
            settings = active.get("settings") or {}
            accent = accent_rgb(settings) or accent
            currency = settings.get("currency_name") or ""
        buf = await render_reward_card(
            avatar_bytes=avatar_bytes,
            name=ctx.author.display_name,
            title=title,
            subtitle=subtitle,
            amount=amount,
            new_balance=new_balance,
            accent=accent,
            footer=footer,
            currency=currency,
        )
        view = _card_view(
            title=f"### {title}".replace("###", "").strip() or title,
            image_name="reward.png",
            footer_lines=[announce] if announce else [],
        )
        await hold_placeholder(shown_at)
        await edit_with_card(message, view=view, buffer=buf, filename="reward.png")

    # ── Lottery announcements ────────────────────────────────────────────────
    async def _lottery_channel(self):
        """The support server's #lottery channel, or None when it is not set up.

        The channel id comes from the same `support_server_config` row the
        `.staff supportsetup` command writes, so nothing is hardcoded and the
        announcement stays optional: a deployment without the support server
        simply draws the lottery silently.
        """
        cached = getattr(self, "_lottery_channel_cache", None)
        if cached is not None:
            return cached
        pool = getattr(self.bot, "cxn", None)
        if pool is None:
            return None
        try:
            row = await pool.documents("support_server_config").read_one(
                {"guild_id": int(SUPPORT_GUILD)}
            )
        except Exception as exc:
            log.error("Economy", f"Could not read the support server channels: {exc}")
            return None
        channel_ids = row.get("channel_ids") if row else None
        if isinstance(channel_ids, str):
            try:
                channel_ids = json.loads(channel_ids or "{}")
            except (TypeError, ValueError):
                channel_ids = None
        channel_id = channel_ids.get("lottery") if isinstance(channel_ids, dict) else None
        if not channel_id:
            return None
        channel = self.bot.get_channel(int(channel_id))
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(int(channel_id))
            except Exception:
                return None
        self._lottery_channel_cache = channel
        return channel

    async def _lottery_ping_role_id(self) -> int | None:
        """The support server's Lottery ping role, written by support setup."""
        pool = getattr(self.bot, "cxn", None)
        if pool is None:
            return None
        try:
            row = await pool.documents("support_server_config").read_one(
                {"guild_id": int(SUPPORT_GUILD)}
            )
        except Exception as exc:
            log.error("Economy", f"Could not read the support server roles: {exc}")
            return None
        role_ids = row.get("role_ids") if row else None
        if isinstance(role_ids, str):
            try:
                role_ids = json.loads(role_ids or "{}")
            except (TypeError, ValueError):
                role_ids = None
        if not isinstance(role_ids, dict) or not role_ids.get("lottery_ping"):
            return None
        try:
            return int(role_ids["lottery_ping"])
        except (TypeError, ValueError):
            return None

    async def _announce_lottery_draw(
        self, *, winner_name: str | None, payout: int, tickets: int, entrants: int,
        unlocked: list[str] | None = None, winner_id: str | None = None,
    ) -> None:
        """Post the weekly draw to #lottery. Best effort: never fail the draw."""
        try:
            channel = await self._lottery_channel()
            if channel is None:
                return
            remaining = max(0, int(self.lottery.get("next_draw", 0)) - int(time.time()))
            lang = get_lang(getattr(channel, "guild", None))
            ping_role_id = await self._lottery_ping_role_id()
            winner_avatar = await self._winner_avatar(winner_id) if winner_name else None
            view = _lottery_draw_view(
                lang,
                winner_name=winner_name,
                winner_avatar=winner_avatar,
                payout=payout,
                tickets=tickets,
                entrants=entrants,
                pot=int(self.lottery.get("pot", 0)),
                time_left=_fmt_remaining(remaining),
                unlocked=unlocked,
                ping_role_id=ping_role_id,
            )
            if ping_role_id:
                await channel.send(
                    view=view,
                    allowed_mentions=discord.AllowedMentions(
                        roles=[discord.Object(id=ping_role_id)], everyone=False, users=False,
                    ),
                )
            else:
                await channel.send(view=view)
        except Exception as exc:
            log.error("Economy", f"Could not announce the lottery draw: {exc}")

    async def _winner_name(self, winner_id: str | None) -> str | None:
        """The winner's display name for the announcement, or None if unknown."""
        if not winner_id:
            return None
        try:
            user = self.bot.get_user(int(winner_id))
            if user is None:
                user = await self.bot.fetch_user(int(winner_id))
            return getattr(user, "display_name", None) or getattr(user, "name", None)
        except Exception:
            return None

    async def _winner_avatar(self, winner_id: str | None) -> str | None:
        """The winner's avatar URL for the draw card, or None if unavailable."""
        if not winner_id:
            return None
        try:
            user = self.bot.get_user(int(winner_id))
            if user is None:
                fetch_user = getattr(self.bot, "fetch_user", None)
                if fetch_user is None:
                    return None
                user = await fetch_user(int(winner_id))
        except Exception:
            return None
        avatar = getattr(user, "display_avatar", None)
        url = str(getattr(avatar, "url", "") or "")
        return url if url.startswith("https://") else None

    # ── Background tick: bank interest + lottery draw ────────────────────────
    @tasks.loop(minutes=30)
    async def _tick_task(self):
        try:
            await self._apply_bank_interest()
            await self._maybe_draw_lottery()
            await self._apply_guild_bank_interest()
            await self._maybe_draw_guild_lotteries()
        except Exception as exc:
            log.error("Economy", f"Tick task failed: {exc}")

    @_tick_task.before_loop
    async def _before_tick(self):
        await self.bot.wait_until_ready()
        await asyncio.sleep(20)

    async def _apply_bank_interest(self):
        now = int(time.time())
        today_utc = datetime.datetime.utcfromtimestamp(now).strftime("%Y-%m-%d")
        changed = 0
        
        # Get all users from database
        rows = await self.bot.cxn.documents("economy_users").read(
            projection={
                "user_id": 1,
                "bank": 1,
                "bank_tier": 1,
                "total_earned": 1,
                "last_interest_day": 1,
            }
        )
        
        for row in rows:
            user_id = row["user_id"]
            
            # ── Skip fake / malformed records (non-integer user IDs) ──────
            try:
                uid_int = int(user_id)
            except (TypeError, ValueError):
                log.warning("Economy", f"Skipping malformed economy record with non-integer user_id: {user_id!r}")
                await self.bot.cxn.documents("economy_users").delete(
                    {"user_id": user_id}
                )
                continue
            
            # ── Compare last_interest_day safely ──────────────────────
            # MongoDB stores dates as datetime objects; convert to string
            # before comparing with the YYYY-MM-DD string.
            last_day = row.get("last_interest_day")
            if last_day is not None:
                last_day_str = str(last_day)[:10]  # handles datetime → "2026-09-02 ..."
            else:
                last_day_str = None
            
            if last_day_str == today_utc:
                continue
            
            tier = int(row.get("bank_tier", 0))
            cap  = bank_cap(tier)
            rate = bank_rate(tier)
            bank = int(row.get("bank", 0))
            
            if bank <= 0:
                await self.bot.cxn.documents("economy_users").update(
                    {"user_id": uid_int}, {"$set": {"last_interest_day": today_utc}}
                )
                continue
            
            principal = min(bank, cap)
            interest  = int(principal * rate)
            
            if interest <= 0:
                await self.bot.cxn.documents("economy_users").update(
                    {"user_id": uid_int}, {"$set": {"last_interest_day": today_utc}}
                )
                continue
            
            new_bank = bank + interest
            new_total_earned = int(row.get("total_earned", 0)) + interest
            
            await self.bot.cxn.documents("economy_users").update(
                {"user_id": uid_int},
                {"$set": {
                    "bank": new_bank,
                    "total_earned": new_total_earned,
                    "last_interest_day": today_utc,
                }},
            )
            
            # Update cache if user is in memory
            uid = str(uid_int)
            if uid in self.economy_data:
                self.economy_data[uid]["bank"] = new_bank
                self.economy_data[uid]["total_earned"] = new_total_earned
                self.economy_data[uid]["last_interest_day"] = today_utc
                _log_tx(self.economy_data[uid], "interest", interest, f"daily {bank_name(tier)} interest")
            
            changed += 1
        
        if changed:
            log.info("Economy", f"Applied bank interest to {changed} accounts.")

    async def _maybe_draw_lottery(self):
        now = int(time.time())
        
        # Load lottery state from database
        lottery_state = await _get_lottery_from_db(self.bot)
        self.lottery = lottery_state
        
        if now < int(self.lottery.get("next_draw", 0)):
            return
        
        entrants: list[tuple[str, int]] = []
        total_tickets = 0
        
        # Get all users with lottery tickets from database
        rows = await self.bot.cxn.documents("economy_users").read(
            {"lottery_tickets": {"$gt": 0}},
            projection={"user_id": 1, "lottery_tickets": 1},
        )
        
        for row in rows:
            uid = str(row["user_id"])
            tix = int(row["lottery_tickets"])
            if tix > 0:
                entrants.append((uid, tix))
                total_tickets += tix

        pot = int(self.lottery.get("pot", LOTTERY_BASE_POT))
        if not entrants or total_tickets <= 0 or pot <= 0:
            # Nothing to pay out, but the draw still happened: the channel post
            # tells members the pot rolled over and when the next draw runs.
            self.lottery["next_draw"] = now + LOTTERY_DRAW_INTERVAL
            await _save_lottery_to_db(self.bot, self.lottery)
            await self._announce_lottery_draw(
                winner_name=None, payout=0, tickets=0, entrants=0,
            )
            return

        roll = random.randint(1, total_tickets)
        cur  = 0
        winner_id = entrants[-1][0]
        for uid, tix in entrants:
            cur += tix
            if roll <= cur:
                winner_id = uid
                break

        rake   = int(pot * LOTTERY_HOUSE_RAKE)
        payout = pot - rake

        winner_data = await self.get_user_economy_data(int(winner_id))
        self._credit(winner_data, payout, "lottery", f"weekly draw winner ({total_tickets} tickets)")
        # Winning a draw is its own milestone, and the badge rewards are paid on
        # the same save as the payout.
        winner_data["lottery_wins"] = int(winner_data.get("lottery_wins", 0)) + 1
        unlocked = _check_achievements(winner_data)
        await self.save_user_economy_data(int(winner_id))

        # Reset lottery tickets for all entrants
        for uid, _ in entrants:
            await self.bot.cxn.documents("economy_users").update(
                {"user_id": int(uid)}, {"$set": {"lottery_tickets": 0}}
            )
            # Update cache if user is in memory
            if uid in self.economy_data:
                self.economy_data[uid]["lottery_tickets"] = 0

        self.lottery = {
            "pot":         max(LOTTERY_BASE_POT, rake),
            "next_draw":   now + LOTTERY_DRAW_INTERVAL,
            "last_winner": winner_id,
            "last_pot":    payout,
        }
        await _save_lottery_to_db(self.bot, self.lottery)
        log.info("Economy", f"Lottery: paid {payout:,} coins to {winner_id} (next pot starts at {self.lottery['pot']:,}).")
        await self._announce_lottery_draw(
            winner_name=await self._winner_name(winner_id),
            payout=payout,
            tickets=total_tickets,
            entrants=len(entrants),
            unlocked=unlocked,
            winner_id=winner_id,
        )

    # ── Background tick for premium server economies ─────────────────────────
    async def _active_guild_economy_configs(self) -> list[dict]:
        """Servers whose custom economy is switched on and still premium."""
        try:
            configs = await self.bot.cxn.documents("guild_economy_config").read(
                {"enabled": True}
            )
        except Exception as exc:
            log.error("Economy", f"Could not read guild economy settings: {exc}")
            return []
        active = []
        for cfg in configs:
            try:
                guild_id = int(cfg.get("guild_id") or 0)
            except (TypeError, ValueError):
                continue
            if not guild_id:
                continue
            try:
                if await is_premium(self.bot.cxn, guild_id):
                    active.append(cfg)
            except Exception:
                continue
        return active

    async def _apply_guild_bank_interest(self):
        """Daily bank interest for every active server economy."""
        now = int(time.time())
        today_utc = datetime.datetime.utcfromtimestamp(now).strftime("%Y-%m-%d")
        changed = 0
        for cfg in await self._active_guild_economy_configs():
            guild_id = int(cfg["guild_id"])
            try:
                rows = await self.bot.cxn.documents(GUILD_USERS).read(
                    {"guild_id": guild_id},
                    projection={
                        "guild_id": 1,
                        "user_id": 1,
                        "bank": 1,
                        "bank_tier": 1,
                        "total_earned": 1,
                        "last_interest_day": 1,
                    },
                )
            except Exception as exc:
                log.error("Economy", f"Could not read guild economy users for {guild_id}: {exc}")
                continue
            for row in rows:
                try:
                    uid_int = int(row["user_id"])
                except (KeyError, TypeError, ValueError):
                    continue
                last_day = row.get("last_interest_day")
                last_day_str = str(last_day)[:10] if last_day is not None else None
                if last_day_str == today_utc:
                    continue
                tier = int(row.get("bank_tier", 0) or 0)
                cap = bank_cap(tier)
                rate = bank_rate(tier)
                bank = int(row.get("bank", 0) or 0)
                interest = int(min(bank, cap) * rate) if bank > 0 else 0
                updates = {"last_interest_day": today_utc}
                if interest > 0:
                    updates["bank"] = bank + interest
                    updates["total_earned"] = int(row.get("total_earned", 0) or 0) + interest
                try:
                    await self.bot.cxn.documents(GUILD_USERS).update(
                        {"guild_id": guild_id, "user_id": uid_int}, {"$set": updates}
                    )
                except Exception:
                    continue
                cached = self.guild_economy_data.get((guild_id, str(uid_int)))
                if cached is not None:
                    cached.update(updates)
                    if interest > 0:
                        _log_tx(cached, "interest", interest, f"daily {bank_name(tier)} interest")
                if interest > 0:
                    changed += 1
        if changed:
            log.info("Economy", f"Applied bank interest to {changed} custom economy accounts.")

    async def _guild_channel(self, channel_id: int):
        channel = self.bot.get_channel(int(channel_id))
        if channel is not None:
            return channel
        try:
            return await self.bot.fetch_channel(int(channel_id))
        except Exception:
            return None

    async def _announce_guild_lottery(
        self, channel, state: dict, *, winner_name: str | None, payout: int,
        tickets: int, entrants: int, unlocked: list[str] | None = None,
        settings: dict | None = None, winner_id: str | None = None,
    ) -> None:
        """Post a server's custom lottery draw in its chosen channel."""
        if channel is None:
            return
        # Bind the server's economy so the announcement uses its currency name
        # and symbol instead of the default coin wording.
        token = (ACTIVE_GUILD_ECONOMY.set({"guild_id": int(settings.get("guild_id") or 0), "settings": settings})
                 if settings is not None else None)
        try:
            remaining = max(0, int(state.get("next_draw", 0)) - int(time.time()))
            lang = get_lang(getattr(channel, "guild", None))
            winner_avatar = await self._winner_avatar(winner_id) if winner_name else None
            view = _lottery_draw_view(
                lang,
                winner_name=winner_name,
                winner_avatar=winner_avatar,
                payout=payout,
                tickets=tickets,
                entrants=entrants,
                pot=int(state.get("pot", 0)),
                time_left=_fmt_remaining(remaining),
                unlocked=unlocked,
                ping_role_id=None,
            )
            await channel.send(view=view)
        except Exception as exc:
            log.error("Economy", f"Could not announce a custom lottery draw: {exc}")
        finally:
            if token is not None:
                ACTIVE_GUILD_ECONOMY.reset(token)

    async def _maybe_draw_guild_lotteries(self):
        """Draw every active server economy's lottery whose turn has come."""
        now = int(time.time())
        for cfg in await self._active_guild_economy_configs():
            guild_id = int(cfg["guild_id"])
            try:
                state = await _get_lottery_from_db(self.bot, guild_id)
            except Exception:
                continue
            if now < int(state.get("next_draw", 0)):
                continue
            try:
                rows = await self.bot.cxn.documents(GUILD_USERS).read(
                    {"guild_id": guild_id, "lottery_tickets": {"$gt": 0}},
                    projection={"user_id": 1, "lottery_tickets": 1},
                )
            except Exception:
                rows = []
            entrants = [
                (str(row["user_id"]), int(row["lottery_tickets"]))
                for row in rows
                if int(row.get("lottery_tickets") or 0) > 0
            ]
            total_tickets = sum(tickets for _, tickets in entrants)
            pot = int(state.get("pot", LOTTERY_BASE_POT))
            channel = None
            if cfg.get("lottery_channel_id"):
                channel = await self._guild_channel(int(cfg["lottery_channel_id"]))
            if not entrants or total_tickets <= 0 or pot <= 0:
                state["next_draw"] = now + LOTTERY_DRAW_INTERVAL
                await _save_lottery_to_db(self.bot, state, guild_id)
                await self._announce_guild_lottery(
                    channel, state, winner_name=None, payout=0,
                    tickets=0, entrants=0, settings={**cfg, "guild_id": guild_id},
                )
                continue

            roll = random.randint(1, total_tickets)
            cur = 0
            winner_id = entrants[-1][0]
            for uid, tickets in entrants:
                cur += tickets
                if roll <= cur:
                    winner_id = uid
                    break
            rake = int(pot * LOTTERY_HOUSE_RAKE)
            payout = pot - rake

            token = ACTIVE_GUILD_ECONOMY.set({"guild_id": guild_id, "settings": cfg})
            try:
                winner_data = await self.get_user_economy_data(int(winner_id))
                self._credit(
                    winner_data, payout, "lottery",
                    f"weekly draw winner ({total_tickets} tickets)",
                )
                winner_data["lottery_wins"] = int(winner_data.get("lottery_wins", 0)) + 1
                unlocked = _check_achievements(winner_data)
                await self.save_user_economy_data(int(winner_id))
                for uid, _ in entrants:
                    await self.bot.cxn.documents(GUILD_USERS).update(
                        {"guild_id": guild_id, "user_id": int(uid)},
                        {"$set": {"lottery_tickets": 0}},
                    )
                    cached = self.guild_economy_data.get((guild_id, str(uid)))
                    if cached is not None:
                        cached["lottery_tickets"] = 0
            except Exception as exc:
                log.error("Economy", f"Guild lottery draw failed for {guild_id}: {exc}")
                continue
            finally:
                ACTIVE_GUILD_ECONOMY.reset(token)

            state = {
                "pot": max(LOTTERY_BASE_POT, rake),
                "next_draw": now + LOTTERY_DRAW_INTERVAL,
                "last_winner": winner_id,
                "last_pot": payout,
            }
            await _save_lottery_to_db(self.bot, state, guild_id)
            log.info("Economy", f"Guild {guild_id} lottery: paid {payout:,} to {winner_id}.")
            await self._announce_guild_lottery(
                channel, state,
                winner_name=await self._winner_name(winner_id),
                payout=payout,
                tickets=total_tickets,
                entrants=len(entrants),
                unlocked=unlocked,
                settings={**cfg, "guild_id": guild_id},
                winner_id=winner_id,
            )


async def setup(bot: commands.Bot):
    await bot.add_cog(EconomyCog(bot))
