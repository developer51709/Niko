import discord
from discord.ext import commands
import json
import re
import random
from pathlib import Path
from typing import Dict
from utils import logging
from utils.i18n import make_flat_msg
from utils.locales import load_locales

from utils.command_locales import command_texts

CMDS = command_texts(__package__)


BLOCKED_WORDS_FILE = Path(__file__).with_name("blocked_words.json")
_MAX_RECENT_MESSAGES = 2000

# -----------------------------
# MESSAGE DICTIONARY
# -----------------------------
MESSAGES = load_locales("cogs.fun", "uwulock")

msg = make_flat_msg(MESSAGES)


# -----------------------------
# UWU LOCK COG
# -----------------------------
async def _replace_stale_webhook(
    cxn, guild_id: int, channel_id: int, stale_url: str, fresh_url: str
) -> None:
    """Point every rule in one channel from a dead webhook to its replacement.

    The document API updates one document at a time, so each rule sharing the
    stale URL is rewritten by its own full key.
    """
    store = cxn.documents("uwulock_config")
    rows = await store.read({
        "guild_id": int(guild_id),
        "channel_id": int(channel_id),
        "webhook_url": stale_url,
    })
    for row in rows:
        await store.update(
            {
                "guild_id": int(guild_id),
                "channel_id": int(channel_id),
                "user_id": int(row["user_id"]),
            },
            {"$set": {"webhook_url": fresh_url}},
        )


async def _store_attribution(cxn, repost_id, message) -> None:
    """Remember which original message a transformed repost stands for.

    The starboard reads this back to credit the member whose message was
    uwu-ified instead of the webhook that posted the copy.
    """
    await cxn.documents("uwulock_messages").write({
        "message_id": int(repost_id),
        "guild_id": int(message.guild.id),
        "channel_id": int(message.channel.id),
        "original_message_id": int(message.id),
        "author_id": int(message.author.id),
        "author_name": str(message.author.display_name),
        "author_avatar_url": str(message.author.display_avatar.url),
        "original_created_at": message.created_at.timestamp(),
    })


class UwULock(commands.Cog):
    """UwU-lock system with bilingual support."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.data: Dict[int, Dict[int, Dict[int, dict]]] = {}
        # Guards against double processing when both the explicit hook from
        # events.on_message and the fallback listener see the same message.
        self._recent: list[int] = []

    async def cog_load(self):
        """Load active lock rules from the primary database."""
        rows = await self.bot.cxn.documents("uwulock_config").read()
        for row in rows:
            self.data.setdefault(int(row["guild_id"]), {}).setdefault(
                int(row["channel_id"]), {}
            )[int(row["user_id"])] = {"webhook": row["webhook_url"]}

    # -----------------------------
    # uwulock command
    # -----------------------------
    @commands.command(
        name="uwulock",
        help=CMDS.help("uwulock"),
    )
    @commands.guild_only()
    @commands.bot_has_permissions(manage_webhooks=True, manage_messages=True)
    @commands.has_permissions(administrator=True)
    async def uwulock(self, ctx: commands.Context, *, user: discord.Member):
        guild_id = ctx.guild.id
        channel_id = ctx.channel.id
        user_id = user.id
        existing = self.data.get(guild_id, {}).get(channel_id, {}).get(user_id)

        if existing:
            shared_webhook = any(
                member_id != user_id and entry["webhook"] == existing["webhook"]
                for member_id, entry in self.data[guild_id][channel_id].items()
            )
            if not shared_webhook:
                try:
                    webhook = discord.Webhook.from_url(existing["webhook"], client=self.bot)
                    await webhook.delete(reason=f"UwU lock removed by {ctx.author}")
                except discord.NotFound:
                    pass
                except discord.HTTPException as exc:
                    logging.warning("UwULock", f"Could not delete webhook for {channel_id}: {exc}")
                    return await ctx.send(msg(ctx, "fetch_fail"))

            await self.bot.cxn.documents("uwulock_config").delete(
                {"guild_id": guild_id, "channel_id": channel_id, "user_id": user_id}
            )
            del self.data[guild_id][channel_id][user_id]
            if not self.data[guild_id][channel_id]:
                del self.data[guild_id][channel_id]
            if not self.data[guild_id]:
                del self.data[guild_id]
            return await ctx.send(msg(ctx, "uwu_unlocked", mention=user.mention))

        webhook_channel = (
            ctx.channel.parent
            if isinstance(ctx.channel, discord.Thread)
            else ctx.channel
        )
        if webhook_channel is None or not hasattr(webhook_channel, "create_webhook"):
            return await ctx.send(msg(ctx, "fetch_fail"))

        channel_rules = self.data.get(guild_id, {}).get(channel_id, {})
        webhook_url = next(
            (entry["webhook"] for entry in channel_rules.values()), None
        )
        stale_webhook_url = None
        webhook = None
        if webhook_url:
            try:
                webhook = discord.Webhook.from_url(webhook_url, client=self.bot)
                await webhook.fetch()
            except discord.NotFound:
                stale_webhook_url = webhook_url
                webhook = None
            except discord.HTTPException as exc:
                logging.warning("UwULock", f"Could not verify webhook in {channel_id}: {exc}")
                return await ctx.send(msg(ctx, "fetch_fail"))

        if webhook is None:
            try:
                webhook = await webhook_channel.create_webhook(
                    name="UwU Lock",
                    reason=f"UwU lock enabled by {ctx.author}",
                )
            except discord.HTTPException as exc:
                logging.warning("UwULock", f"Could not create webhook in {channel_id}: {exc}")
                return await ctx.send(msg(ctx, "fetch_fail"))

        if stale_webhook_url:
            await _replace_stale_webhook(
                self.bot.cxn, guild_id, channel_id, stale_webhook_url, webhook.url
            )
            for entry in channel_rules.values():
                if entry["webhook"] == stale_webhook_url:
                    entry["webhook"] = webhook.url

        try:
            store = self.bot.cxn.documents("uwulock_config")
            # One rule per member per channel: a second lock must fail the same
            # way the plain insert did, so the new webhook is cleaned up.
            existing_row = await store.read_one({
                "guild_id": guild_id,
                "channel_id": channel_id,
                "user_id": user_id,
            })
            if existing_row is not None:
                raise RuntimeError("This member is already UwU-locked in this channel")
            await store.write({
                "guild_id": guild_id,
                "channel_id": channel_id,
                "user_id": user_id,
                "webhook_url": webhook.url,
            })
        except Exception:
            try:
                await webhook.delete(reason="UwU lock setup could not be saved")
            except discord.HTTPException:
                pass
            raise

        self.data.setdefault(guild_id, {}).setdefault(channel_id, {})[user_id] = {
            "webhook": webhook.url,
        }
        return await ctx.send(msg(ctx, "uwu_locked", mention=user.mention))

    # -----------------------------
    # Message transformation
    # -----------------------------
    async def process_message(self, message: discord.Message) -> bool:
        """Transform a locked message; return whether it was handled.

        Called explicitly from ``events.on_message`` so locked messages are
        handled before AI triggers, and also from the listener below as a
        fallback.  The ``_recent`` guard keeps the two paths from double
        processing the same message.
        """
        if message.author.bot or not message.guild:
            return False

        entry = self.data.get(message.guild.id, {}).get(message.channel.id, {}).get(message.author.id)
        if not entry:
            return False

        if message.id in self._recent:
            return True
        self._recent.append(message.id)
        if len(self._recent) > _MAX_RECENT_MESSAGES:
            del self._recent[: len(self._recent) - _MAX_RECENT_MESSAGES]

        logging.info(
            "UwULock",
            f"Detected locked message {message.id} from {message.author.id} in {message.channel.id}",
        )

        bot_member = message.guild.me
        if bot_member is None:
            logging.warning("UwULock", "Bot member is unavailable; cannot check permissions.")
            return True
        permissions = message.channel.permissions_for(bot_member)
        if not permissions.manage_messages:
            logging.warning(
                "UwULock",
                f"Missing Manage Messages in channel {message.channel.id}; skipping transform.",
            )
            return True

        files = []
        repost = None
        try:
            for attachment in message.attachments[:10]:
                files.append(await attachment.to_file())

            text = self.uwuify(message.content)
            if message.stickers:
                # Webhook messages cannot carry stickers (Webhook.send has no
                # stickers parameter), so mirror them as closely as Discord
                # allows: the matching guild emoji when one exists (stickers
                # created from an emoji share its id), otherwise a text note.
                guild_emojis = list(getattr(message.guild, "emojis", []) or [])
                sticker_bits: list[str] = []
                for sticker in message.stickers:
                    emoji = self.bot.get_emoji(sticker.id)
                    if emoji is None:
                        emoji = discord.utils.find(
                            lambda e, name=sticker.name.lower(): e.name.lower() == name,
                            guild_emojis,
                        )
                    sticker_bits.append(str(emoji) if emoji else f"[Sticker: {sticker.name}]")
                sticker_line = "".join(sticker_bits)
                text = f"{text}\n{sticker_line}" if text else sticker_line
            if len(text) > 2000:
                text = text[:1999] + "…"
            if not text and not files and not message.embeds:
                text = "‎"

            webhook = discord.Webhook.from_url(entry["webhook"], client=self.bot)
            send_options = {}
            if isinstance(message.channel, discord.Thread):
                send_options["thread"] = message.channel
            send_kwargs = {
                "content": text or None,
                "username": message.author.display_name[:80],
                "avatar_url": message.author.display_avatar.url,
                "allowed_mentions": discord.AllowedMentions.none(),
                "wait": True,
                **send_options,
            }
            try:
                repost = await webhook.send(
                    files=files or None,
                    embeds=message.embeds or None,
                    **send_kwargs,
                )
            except Exception as exc:
                # Attachments/embeds can be rejected by Discord (size limits,
                # unsupported embed types). Fall back to the transformed text
                # so the message is still visibly uwu-ified.
                logging.warning(
                    "UwULock",
                    f"Full repost failed for message {message.id} ({exc}); retrying text only",
                )
                repost = await webhook.send(**send_kwargs)

            try:
                await _store_attribution(self.bot.cxn, repost.id, message)
            except Exception as exc:
                # Starboard attribution is a bonus; never let a DB hiccup hide
                # the reposted message from the channel.
                logging.warning(
                    "UwULock",
                    f"Could not store attribution for message {message.id}: {exc}",
                )
        except Exception as exc:
            if repost is not None:
                try:
                    await repost.delete()
                except discord.HTTPException:
                    pass
            logging.warning("UwULock", f"Could not repost message {message.id}: {exc}")
            return True
        finally:
            for file in files:
                file.close()

        try:
            await message.delete()
            logging.info("UwULock", f"Reposted and removed original message {message.id}")
        except discord.HTTPException as exc:
            # Keep the repost visible even if the original could not be deleted;
            # a visible duplicate is better than silently doing nothing.
            logging.warning(
                "UwULock",
                f"Could not delete original message {message.id}: {exc}",
            )

        return True

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        """Fallback listener alongside the explicit hook in events.on_message."""
        await self.process_message(message)

    # -----------------------------
    # uwuify helper
    # -----------------------------
    # Segments that must pass through the transformation untouched:
    #   • markdown links ``[label](https://…)`` — kept atomic so no random
    #     interjection can land between the URL and the closing paren
    #   • bare URLs ``https://…`` — no more ``https://discowd.com``
    #   • custom emojis ``<:name:123>`` / ``<a:name:123>`` (emoji names often
    #     contain r/l, which would break the emoji reference)
    #   • user/role mentions, channel mentions and timestamps
    _PRESERVE_PATTERN = re.compile(
        r"(\[[^\]]*\]\(https?://\S+\)"
        r"|<a?:[a-zA-Z0-9_]+:\d+>"
        r"|<@!?\d+>"
        r"|<#\d+>"
        r"|<t:\d+(?::\w+)?>"
        r"|https?://\S+)",
        re.IGNORECASE,
    )

    def uwuify(self, text: str) -> str:
        """Uwuify a message while preserving links and Discord markup.

        The text is split into preserved / transformable segments; only the
        transformable ones are uwuified, so URLs keep working. Markdown link
        labels are still uwuified, but their target URL stays byte-identical.
        Whitespace around preserved segments is restored, so the random
        interjections/emoji never glue themselves to a link or mention.
        """
        out: list[str] = []
        cursor = 0

        def transform(chunk: str) -> str:
            """Uwuify ``chunk`` while keeping its exact edge whitespace."""
            core = chunk
            lead_m = re.match(r"\s+", core)
            trail_m = re.search(r"\s+$", core)
            if lead_m:
                core = core[lead_m.end():]
            if trail_m:
                core = core[: trail_m.start()]
            if not core:
                return chunk
            piece = self._uwuify_text(core)
            lead = lead_m.group(0) if lead_m else ""
            trail = trail_m.group(0) if trail_m else ""
            return f"{lead}{piece}{trail}"

        for match in self._PRESERVE_PATTERN.finditer(text):
            before = text[cursor:match.start()]
            if before:
                out.append(transform(before))

            segment = match.group(0)
            md = re.fullmatch(r"\[([^\]]*)\]\((https?://\S+)\)", segment, re.IGNORECASE)
            if md:
                # Markdown link: transform only the visible label.
                out.append(f"[{self._uwuify_text(md.group(1))}]({md.group(2)})")
            else:
                out.append(segment)
            cursor = match.end()

        tail = text[cursor:]
        if tail:
            out.append(transform(tail))
        return "".join(out)

    def _uwuify_text(self, text: str) -> str:
        try:
            with BLOCKED_WORDS_FILE.open("r", encoding="utf-8") as f:
                filters = json.load(f)
        except Exception:
            filters = {"slurs": [], "threats": []}

        slur_replacements = ["sweetie", "snugglebun", "fluffball", "cutie‑pie", "honeybee"]
        threat_replacements = [
            "I need a hug…",
            "I should calm down…",
            "I’m feeling spicy but harmless…",
            "deep breaths…"
        ]

        for bad in filters.get("slurs", []):
            pattern = re.compile(rf"\b{re.escape(bad)}\b", re.IGNORECASE)
            text = pattern.sub(random.choice(slur_replacements), text)

        for bad in filters.get("threats", []):
            pattern = re.compile(rf"\b{re.escape(bad)}\b", re.IGNORECASE)
            text = pattern.sub(random.choice(threat_replacements), text)

        text = text.replace("r", "w").replace("l", "w")
        text = text.replace("R", "W").replace("L", "W")

        interjections = [
            "owo", "uwu", "x3", ">w<", "^w^", "rawr~",
            "nya~", "teehee~", "(≧◡≦)", "(⁄ ⁄>⁄ ▽ ⁄<⁄ ⁄)",
            "(｡♥‿♥｡)", "(ᵘʷᵘ)", "(๑˃ᴗ˂)ﻭ"
        ]

        prefixes = ["uhh", "umm", "ahh", "oh~", "hehe", "teehee", "h‑hewwo"]

        emojis = ["✨", "💖", "🥺", "👉👈", "🌸", "💞", "😳", "😼", "💗", "🌟"]

        words = text.split()
        uwu_words = []

        if random.random() < 0.35:
            uwu_words.append(random.choice(interjections))

        for w in words:
            base = w.lower()

            if random.random() < 0.20:
                uwu_words.append(random.choice(prefixes))

            if random.random() < 0.40:
                w = f"{w[0]}-{w}"

            if base in ["i", "to", "my", "we", "you"] and random.random() < 0.65:
                w = f"{w[0]}-{w}"

            if base == "to" and random.random() < 0.45:
                w = f"{w[0]}-{w[0]}-{w}"

            w = w.replace("no", "nyo")
            w = w.replace("has", "haz")
            w = w.replace("have", "haz")
            w = w.replace("you", "uu")
            w = w.replace("love", "wuv")

            uwu_words.append(w)

            if random.random() < 0.25:
                uwu_words.append(random.choice(interjections))

            if random.random() < 0.20:
                uwu_words.append(random.choice(emojis))

        return " ".join(uwu_words)

async def setup(bot: commands.Bot):
    await bot.add_cog(UwULock(bot))
