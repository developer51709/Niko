from .views import *
from utils import logging
from utils.moderation.manager import BlacklistManager
from utils.prefix_manager import get_prefixes
from utils.command_locales import command_texts

CMDS = command_texts(__package__)


def _is_active(giveaway) -> bool:
    """Whether a stored giveaway is still running.

    SQLite writes ``0`` and Mongo writes ``False`` for the same flag, and rows
    written before the column existed carry no value at all, so the flag is
    read for truthiness rather than compared to one backend's spelling.
    """
    return not (giveaway or {}).get("ended")


def _reply_card(*, ok: bool, title: str, body: str) -> discord.ui.LayoutView:
    """Components v2 reply card for the ban and unban commands.

    These two commands answered in plain text, and the success reply prefixed
    the message with ``get_emoji('check')`` — a key the catalog does not have
    (it is ``tick``), so a successful ban or unban began with the literal word
    "None". The card uses the status glyph the rest of the bot uses and an
    accent colour that says whether the action went through, matching the
    giveaway panels instead of a bare message.
    """
    view = discord.ui.LayoutView()
    view.add_item(discord.ui.Container(
        discord.ui.TextDisplay(
            content=f"### {get_emoji('tick') if ok else get_emoji('cross')} {title}\n{body}"
        ),
        accent_colour=discord.Color.green() if ok else discord.Color.red(),
    ))
    return view


class Giveaway(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.check_giveaways.start()

    async def cog_load(self):
        await self.bot.cxn.execute("""
            CREATE TABLE IF NOT EXISTS giveaways (
                message_id    INTEGER PRIMARY KEY,
                channel_id    INTEGER,
                guild_id      INTEGER,
                prize         TEXT,
                winners_count INTEGER,
                end_time      TEXT,
                ended         BOOLEAN DEFAULT 0,
                host_id       INTEGER,
                requirements  TEXT
            )
        """)
        await self.bot.cxn.execute("""
            CREATE TABLE IF NOT EXISTS participants (
                message_id INTEGER,
                user_id    INTEGER,
                PRIMARY KEY (message_id, user_id)
            )
        """)
        # Giveaway bans are per server and outlive the giveaway they were set
        # in, so they belong to the schema rather than to one giveaway row.
        await self.bot.cxn.execute("""
            CREATE TABLE IF NOT EXISTS giveaway_bans (
                guild_id   INTEGER,
                user_id    INTEGER,
                banned_by  INTEGER,
                created_at TEXT,
                PRIMARY KEY (guild_id, user_id)
            )
        """)
        # Migrate older databases: add the requirements column if missing.
        try:
            await self.bot.cxn.execute("ALTER TABLE giveaways ADD COLUMN requirements TEXT")
        except Exception:
            pass
        # Giveaways locked by a blacklist lockdown must stay locked after a
        # restart, so the column belongs to the schema and not just to memory.
        try:
            await self.bot.cxn.execute("ALTER TABLE giveaways ADD COLUMN locked INTEGER DEFAULT 0")
        except Exception:
            pass

        # Sanitise rows with unparseable end_time
        giveaways = self.bot.cxn.documents("giveaways")
        for giveaway in await giveaways.read():
            if not _is_active(giveaway) or giveaway.get("end_time") is None:
                continue
            if not re.match(r"^.{4}-", str(giveaway.get("end_time"))):
                await giveaways.update(
                    {"message_id": giveaway["message_id"]}, {"$set": {"ended": 1}}
                )

    @commands.Cog.listener()
    async def on_interaction(self, interaction: discord.Interaction):
        """Answer giveaway buttons from their custom ids.

        The buttons carry the giveaway's message id, so no per-giveaway view is
        stored and there is nothing to re-register at startup: the row is read
        from the database when the button is pressed.
        """
        await handle_component(interaction)

    async def cog_unload(self):
        self.check_giveaways.cancel()

    # ─── HELPERS ─────────────────────────────────────────────

    def parse_duration(self, duration_str: str) -> int:
        m = re.match(r"([\d\.]+)([smhd])", duration_str.lower())
        if not m:
            return -1
        try:
            value = float(m.group(1))
            unit  = m.group(2)
            return int(value * {"s": 1, "m": 60, "h": 3600, "d": 86400}[unit])
        except ValueError:
            return -1

    # ─── COMMANDS ─────────────────────────────────────────────

    @commands.group(
        name="giveaway",
        aliases=["g"],
        invoke_without_command=True,
        help=CMDS.help("giveaway"),
    )
    async def giveaway(self, ctx):
        """Manage giveaways."""
        view = discord.ui.LayoutView()
        container = discord.ui.Container(
            discord.ui.TextDisplay(
                content=f"### {get_emoji('giveaway')} {msg(ctx, 'group_title')}"
            ),
            discord.ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small),
            discord.ui.TextDisplay(
                content=msg(ctx, "group_body", prefix=ctx.clean_prefix)
            ),
            accent_colour=discord.Color.purple()
        )
        view.add_item(container)
        await ctx.send(view=view, allowed_mentions=ALLOWED_MENTIONS)

    @giveaway.command(name="start", help=CMDS.help("giveaway.start"))
    @commands.has_permissions(manage_guild=True)
    async def start(self, ctx, *, _ignored: str = ""):
        """Open the interactive giveaway setup panel."""
        state = _SetupState(channel_id=ctx.channel.id)
        view  = _build_setup_view(self.bot, ctx, state, ctx.author.id)
        sent  = await ctx.send(view=view, allowed_mentions=ALLOWED_MENTIONS)
        view.message = sent

    @giveaway.command(name="reroll", help=CMDS.help("giveaway.reroll"))
    @commands.has_permissions(manage_guild=True)
    async def reroll(self, ctx, message_id: int):
        """Reroll a finished giveaway to pick a new winner."""
        giveaway = await self.bot.cxn.documents("giveaways").read_one(
            {"message_id": message_id}
        )
        if not giveaway:
            return await ctx.send(
                msg(ctx, "reroll_not_found"), allowed_mentions=ALLOWED_MENTIONS
            )
        if _is_active(giveaway):
            return await ctx.send(
                msg(ctx, "reroll_not_ended"), allowed_mentions=ALLOWED_MENTIONS
            )

        rows = await self.bot.cxn.documents("participants").read(
            {"message_id": message_id}
        )
        participants = [row["user_id"] for row in rows]
        banned = await self._banned_user_ids(ctx.guild.id if ctx.guild else None)
        participants = [uid for uid in participants if int(uid) not in banned]
        if not participants:
            return await ctx.send(
                msg(ctx, "reroll_no_participants"), allowed_mentions=ALLOWED_MENTIONS
            )

        new_winners     = random.sample(participants, 1)
        winner_mentions = ", ".join(f"<@{w}>" for w in new_winners)
        # A reroll announces a winner, so it pings the new winner and nobody
        # else: the prize text cannot pull in an extra mention.
        await ctx.send(
            msg(ctx, "reroll_announce", prize=giveaway["prize"], mentions=winner_mentions),
            allowed_mentions=discord.AllowedMentions(
                everyone=False,
                roles=False,
                users=[discord.Object(id=int(w)) for w in new_winners],
            ),
        )

    # ─── GIVEAWAY BANS ────────────────────────────────────────

    def logger(self):
        """The server-logging cog, or None when it is not loaded."""
        get_cog = getattr(self.bot, "get_cog", None)
        return get_cog("ServerLogger") if get_cog else None

    async def _log_ban_change(self, ctx, member, *, banned: bool, cleared: int = 0) -> None:
        """Record a giveaway ban or unban in the server's moderation logs.

        Discord's own audit log knows nothing about a giveaway ban — the member
        keeps talking, they only stop being eligible for prizes — so this entry
        is the only place a moderator can see who was kept out of the draw and
        by whom. A missing logging cog or channel is not an error: the ban has
        already been written and the command answered either way.
        """
        logger = self.logger()
        if logger is None or ctx.guild is None:
            return

        title = "Giveaway Ban" if banned else "Giveaway Unban"
        body = (
            f"**User:** {member.mention} (`{member}` — ID: `{member.id}`)\n"
            f"**Action:** {title}\n"
        )
        if banned:
            body += f"**Entries removed:** {cleared}\n"
        body += f"**Moderator:** {ctx.author.mention}"

        try:
            await logger.log_event(
                ctx.guild, "moderation", title, body,
                target_id=member.id, action_key=title,
            )
        except Exception as exc:
            logging.error(
                "Giveaway", f"Could not log the {title.lower()} for {member.id}: {exc}"
            )

    async def _banned_user_ids(self, guild_id) -> set[int]:
        """Every member banned from this server's giveaways.

        The draw reads this set instead of trusting that a ban only ever lands
        before entries are cleared: an entry recorded while a giveaway was
        ending must never be able to win.
        """
        if guild_id is None:
            return set()
        rows = await self.bot.cxn.documents("giveaway_bans").read(
            {"guild_id": guild_id}
        )
        return {int(row["user_id"]) for row in rows}

    async def _clear_entries(self, guild_id, user_id) -> int:
        """Remove the entries a banned member still holds in active giveaways."""
        active = [
            row
            for row in await self.bot.cxn.documents("giveaways").read()
            if int(row.get("guild_id") or 0) == int(guild_id) and _is_active(row)
        ]
        participants_store = self.bot.cxn.documents("participants")
        cleared = 0
        for row in active:
            message_id = row["message_id"]
            held = await participants_store.read_one(
                {"message_id": message_id, "user_id": user_id}
            )
            if held is None:
                continue
            await participants_store.delete(
                {"message_id": message_id, "user_id": user_id}
            )
            cleared += 1
        return cleared

    @giveaway.command(name="ban", help=CMDS.help("giveaway.ban"))
    @commands.has_permissions(manage_guild=True)
    async def ban(self, ctx, member: discord.Member):
        """Ban a member from joining giveaways in this server."""
        if member.bot:
            return await ctx.send(view=_reply_card(
                ok=False, title=msg(ctx, "ban_card_title"), body=msg(ctx, "join_bot")
            ), allowed_mentions=ALLOWED_MENTIONS)

        guild_id = ctx.guild.id
        bans = self.bot.cxn.documents("giveaway_bans")
        existing = await bans.read_one(
            {"guild_id": guild_id, "user_id": member.id}
        )
        if existing is not None:
            return await ctx.send(view=_reply_card(
                ok=False, title=msg(ctx, "ban_card_title"),
                body=msg(ctx, "ban_already", user=member.display_name),
            ), allowed_mentions=ALLOWED_MENTIONS)

        await bans.write({
            "guild_id": guild_id,
            "user_id": member.id,
            "banned_by": ctx.author.id,
            "created_at": datetime.datetime.now(datetime.timezone.utc).isoformat(
                timespec="seconds"
            ),
        })
        # Existing entries would still be eligible at the draw, so a ban also
        # removes what the member already holds.
        cleared = await self._clear_entries(guild_id, member.id)
        await ctx.send(view=_reply_card(
            ok=True, title=msg(ctx, "ban_card_title"),
            body=msg(ctx, "ban_success", user=member.display_name, count=cleared),
        ), allowed_mentions=ALLOWED_MENTIONS)
        await self._log_ban_change(ctx, member, banned=True, cleared=cleared)

    @giveaway.command(name="unban", help=CMDS.help("giveaway.unban"))
    @commands.has_permissions(manage_guild=True)
    async def unban(self, ctx, member: discord.Member):
        """Lift a giveaway ban so the member can enter again."""
        guild_id = ctx.guild.id
        bans = self.bot.cxn.documents("giveaway_bans")
        existing = await bans.read_one(
            {"guild_id": guild_id, "user_id": member.id}
        )
        if existing is None:
            return await ctx.send(view=_reply_card(
                ok=False, title=msg(ctx, "unban_card_title"),
                body=msg(ctx, "unban_not_banned", user=member.display_name),
            ), allowed_mentions=ALLOWED_MENTIONS)

        await bans.delete({"guild_id": guild_id, "user_id": member.id})
        await ctx.send(view=_reply_card(
            ok=True, title=msg(ctx, "unban_card_title"),
            body=msg(ctx, "unban_success", user=member.display_name),
        ), allowed_mentions=ALLOWED_MENTIONS)
        await self._log_ban_change(ctx, member, banned=False)

    # ─── BACKGROUND TASK ─────────────────────────────────────

    @tasks.loop(seconds=15)
    async def check_giveaways(self):
        try:
            now  = datetime.datetime.now(datetime.timezone.utc)
            rows = [
                row for row in await self.bot.cxn.documents("giveaways").read()
                if _is_active(row)
            ]
            blacklist = BlacklistManager()
            for row in rows:
                message_id   = row["message_id"]
                # A giveaway of a blacklisted server is frozen, not ended: it keeps
                # its entries and end time so an approved appeal resumes it.
                if row.get("locked") or blacklist.is_guild_blacklisted(int(row["guild_id"])):
                    continue
                end_time_str = row["end_time"]
                try:
                    end_time = datetime.datetime.fromisoformat(str(end_time_str))
                    if end_time.tzinfo is None:
                        end_time = end_time.replace(tzinfo=datetime.timezone.utc)
                except (TypeError, ValueError):
                    await self.bot.cxn.documents("giveaways").update(
                        {"message_id": message_id}, {"$set": {"ended": 1}}
                    )
                    continue

                if now >= end_time:
                    await self.end_giveaway(
                        message_id, row["channel_id"], row["guild_id"],
                        row["prize"], row["winners_count"], row["host_id"],
                    )
                    await asyncio.sleep(0.1)
        except Exception as e:
            print(f"[Giveaway Task Error] {e}")

    # ─── END GIVEAWAY ─────────────────────────────────────────

    async def _command_prefix(self, guild_id) -> str:
        """The prefix the copy-ready `.giveaway ...` hint should use here.

        Prefixes are per server, so a hint with the wrong one would be just as
        useless as no hint. A prefix lookup failure falls back to the default
        rather than holding up the draw announcement.
        """
        try:
            prefixes = await get_prefixes(int(guild_id), self.bot.cxn)
        except Exception as exc:
            logging.error("Giveaway", f"Could not read the prefix for guild {guild_id}: {exc}")
            prefixes = []
        return (prefixes or ["."])[0]

    async def end_giveaway(self, message_id, channel_id, guild_id, prize, winners_count, host_id):
        await self.bot.cxn.documents("giveaways").update(
            {"message_id": message_id}, {"$set": {"ended": 1}}
        )

        channel = self.bot.get_channel(channel_id)
        if not channel:
            try:
                channel = await self.bot.fetch_channel(channel_id)
            except Exception:
                return

        guild = self.bot.get_guild(guild_id) or getattr(channel, "guild", None)

        try:
            giveaway_msg = await channel.fetch_message(message_id)
        except Exception:
            giveaway_msg = None

        rows         = await self.bot.cxn.documents("participants").read(
            {"message_id": message_id}
        )
        participants = [row["user_id"] for row in rows]
        # A ban is authoritative at the draw: a member banned mid-giveaway must
        # not win even if their entry outlived the ban that cleared it.
        banned = await self._banned_user_ids(guild_id)
        participants = [uid for uid in participants if int(uid) not in banned]
        msg_url      = f"https://discord.com/channels/{guild_id}/{channel_id}/{message_id}"

        if not participants:
            ended_view = _build_ended_view(guild, prize, host_id, winners=None)
            if giveaway_msg:
                try:
                    await giveaway_msg.edit(
                        view=ended_view, allowed_mentions=ALLOWED_MENTIONS
                    )
                except Exception:
                    pass
            await channel.send(
                _guild_msg(guild, "no_participants_msg", prize=prize),
                allowed_mentions=ALLOWED_MENTIONS,
            )
            return

        winner_count    = min(winners_count, len(participants))
        winners         = random.sample(participants, winner_count)
        winner_mentions = ", ".join(f"<@{w}>" for w in winners)

        ended_view = _build_ended_view(guild, prize, host_id, winners=winners)
        if giveaway_msg:
            try:
                await giveaway_msg.edit(
                    view=ended_view, allowed_mentions=ALLOWED_MENTIONS
                )
            except Exception:
                pass

        # Most members do not know how to copy a message id, so the end message
        # spells out the reroll command with this giveaway's id in it and the
        # server's own prefix. The host can copy the whole line unchanged.
        reroll_hint = _guild_msg(
            guild, "reroll_hint",
            command=f"{await self._command_prefix(guild_id)}giveaway reroll {message_id}",
        )
        # The draw is the one giveaway message that pings: exactly the winners
        # it names, so a prize or hint cannot notify anyone else.
        await channel.send(
            _guild_msg(guild, "winner_announce", mentions=winner_mentions, prize=prize, url=msg_url)
            + "\n" + reroll_hint,
            allowed_mentions=discord.AllowedMentions(
                everyone=False,
                roles=False,
                users=[discord.Object(id=int(w)) for w in winners],
            ),
        )

    @check_giveaways.before_loop
    async def before_check_giveaways(self):
        await self.bot.wait_until_ready()


async def setup(bot):
    await bot.add_cog(Giveaway(bot))
