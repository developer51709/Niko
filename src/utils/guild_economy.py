"""Per-server custom economy for Niko Premium.

A premium server can switch on its own economy. When it is active, the
economy commands read and write ``guild_economy_users`` and
``guild_economy_lottery`` for that server instead of the global
``economy_users`` and ``economy_lottery`` stores. Nothing about the global
economy changes, and a server that never enables this sees no difference.

The settings and every member's progress stay in the database when premium
lapses. ``active_guild_economy()`` is what decides whether the custom economy
is used right now: it requires both ``enabled`` and an active premium
subscription. Renewing brings the same currency and balances back with no
migration.
"""

from __future__ import annotations

import functools
import re
from contextvars import ContextVar

from utils.premium import is_premium, now_iso

CONFIG_COLLECTION = "guild_economy_config"
USERS_COLLECTION = "guild_economy_users"
LOTTERY_COLLECTION = "guild_economy_lottery"

DEFAULT_CURRENCY_NAME = "Coins"
DEFAULT_CURRENCY_SYMBOL = "🪙"
DEFAULT_STARTING_BALANCE = 100
DEFAULT_CARD_ACCENT = "#c8a882"

MIN_STARTING_BALANCE = 0
MAX_STARTING_BALANCE = 1_000_000_000

_HEX_COLOUR = re.compile(r"^#[0-9a-fA-F]{6}$")

DEFAULT_SETTINGS: dict = {
    "enabled": False,
    "currency_name": DEFAULT_CURRENCY_NAME,
    "currency_symbol": DEFAULT_CURRENCY_SYMBOL,
    "starting_balance": DEFAULT_STARTING_BALANCE,
    "card_accent": DEFAULT_CARD_ACCENT,
    "lottery_channel_id": None,
}

#: The guild economy that the current command belongs to, if any.
#:
#: A value of ``None`` means the global economy. A dict holds the guild id and
#: the normalised settings for the active custom economy.
ACTIVE_GUILD_ECONOMY: ContextVar[dict | None] = ContextVar(
    "active_guild_economy", default=None
)


def current_guild_economy() -> dict | None:
    """The guild economy bound to this task, or ``None`` for the global one."""
    return ACTIVE_GUILD_ECONOMY.get()


#: The default currency word each shipped economy catalogue uses. Replies swap
#: it for the server's currency name while a custom economy is active.
_CURRENCY_WORDS = {
    "en": re.compile(r"\bcoins\b", re.IGNORECASE),
    "de": re.compile(r"\bMünzen\b", re.IGNORECASE),
    "es": re.compile(r"\bmonedas\b", re.IGNORECASE),
    "fr": re.compile(r"\bpièces\b", re.IGNORECASE),
    "ru": re.compile(r"\bмонет(?:ы|у|а|ами|ах)?\b", re.IGNORECASE),
}


def apply_custom_currency(text: str, language: str = "") -> str:
    """Show the active server economy's currency name and symbol in *text*.

    Called by the economy and casino message helpers after formatting. When no
    custom economy is active the text is returned unchanged, so the global
    economy keeps its usual wording. The default coin glyph and the localized
    word for coins are replaced; the glyph is kept everywhere else (for
    example the slot machine's jackpot symbol is handled by its own reel, not
    through message helpers).
    """
    if not isinstance(text, str):
        return text
    active = current_guild_economy()
    if not active:
        return text
    settings = active.get("settings") or {}
    name = str(settings.get("currency_name") or DEFAULT_CURRENCY_NAME).strip() or DEFAULT_CURRENCY_NAME
    symbol = str(settings.get("currency_symbol") or DEFAULT_CURRENCY_SYMBOL).strip() or DEFAULT_CURRENCY_SYMBOL
    if symbol != DEFAULT_CURRENCY_SYMBOL:
        text = text.replace(DEFAULT_CURRENCY_SYMBOL, symbol)
    code = str(language or "").lower().split("-")[0]
    pattern = _CURRENCY_WORDS.get(code)
    if pattern is not None:
        def _replace(match: re.Match) -> str:
            word = match.group(0)
            # A server that kept the catalogue's own word keeps its casing.
            if word.casefold() == name.casefold():
                return word
            return name[:1].upper() + name[1:] if word[:1].isupper() else name
        text = pattern.sub(_replace, text)
    return text


def accent_rgb(settings: dict | None) -> tuple[int, int, int] | None:
    """The settings' card accent as an RGB tuple, or ``None`` if unreadable."""
    colour = str((settings or {}).get("card_accent") or "").strip()
    if not _HEX_COLOUR.match(colour):
        return None
    return (int(colour[1:3], 16), int(colour[3:5], 16), int(colour[5:7], 16))


def _as_bool(value) -> bool:
    """Read a toggle without treating the string "false" as true."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "on"}:
        return True
    if text in {"0", "false", "no", "off", ""}:
        return False
    raise ValueError("Enabled must be true or false.")


def normalize_settings(raw, *, base: dict | None = None) -> dict:
    """Validate and normalise a settings payload.

    Raises ``ValueError`` with a message that can be shown to the server
    manager when a field is not acceptable. Missing fields keep the value from
    *base* (or the default) so a partial update never resets other fields.
    """
    settings = dict(DEFAULT_SETTINGS)
    if isinstance(base, dict):
        for key in DEFAULT_SETTINGS:
            if key in base:
                settings[key] = base[key]
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ValueError("Economy settings must be an object.")

    if "enabled" in raw:
        settings["enabled"] = _as_bool(raw["enabled"])

    if "currency_name" in raw:
        name = str(raw.get("currency_name") or "").strip()
        if not 1 <= len(name) <= 24:
            raise ValueError("Currency name must be 1 to 24 characters.")
        settings["currency_name"] = name

    if "currency_symbol" in raw:
        symbol = str(raw.get("currency_symbol") or "").strip()
        if not 1 <= len(symbol) <= 8:
            raise ValueError("Currency symbol must be 1 to 8 characters.")
        settings["currency_symbol"] = symbol

    if "starting_balance" in raw:
        try:
            starting = int(raw.get("starting_balance"))
        except (TypeError, ValueError):
            raise ValueError("Starting balance must be a whole number.") from None
        if not MIN_STARTING_BALANCE <= starting <= MAX_STARTING_BALANCE:
            raise ValueError(
                f"Starting balance must be between {MIN_STARTING_BALANCE:,} "
                f"and {MAX_STARTING_BALANCE:,}."
            )
        settings["starting_balance"] = starting

    if "card_accent" in raw:
        colour = str(raw.get("card_accent") or "").strip()
        if not _HEX_COLOUR.match(colour):
            raise ValueError("Card accent must be a hex colour like #c8a882.")
        settings["card_accent"] = colour.lower()

    if "lottery_channel_id" in raw:
        value = raw.get("lottery_channel_id")
        if value in (None, ""):
            settings["lottery_channel_id"] = None
        else:
            try:
                channel_id = int(value)
            except (TypeError, ValueError):
                raise ValueError("Lottery channel must be a channel id.") from None
            if channel_id <= 0:
                raise ValueError("Lottery channel must be a channel id.")
            settings["lottery_channel_id"] = channel_id

    return settings


def _row_to_settings(row: dict | None) -> dict:
    settings = dict(DEFAULT_SETTINGS)
    if row:
        for key in DEFAULT_SETTINGS:
            if key in row and row[key] is not None:
                settings[key] = row[key]
    settings["enabled"] = bool(settings["enabled"])
    settings["starting_balance"] = int(settings["starting_balance"])
    if settings.get("lottery_channel_id") is not None:
        try:
            settings["lottery_channel_id"] = int(settings["lottery_channel_id"])
        except (TypeError, ValueError):
            settings["lottery_channel_id"] = None
    return settings


async def get_settings(pool, guild_id: int) -> dict:
    """Read a server's economy settings, falling back to the defaults."""
    row = await pool.documents(CONFIG_COLLECTION).read_one({"guild_id": int(guild_id)})
    return _row_to_settings(row)


async def save_settings(pool, guild_id: int, settings: dict, *, now: str | None = None) -> dict:
    """Write a full settings document for one server."""
    cleaned = normalize_settings(settings)
    document = {"guild_id": int(guild_id), **cleaned}
    document["updated_at"] = now or now_iso()
    await pool.documents(CONFIG_COLLECTION).write(document)
    return cleaned


async def active_guild_economy(pool, guild_id: int | None) -> dict | None:
    """The settings to use for this server's custom economy, or ``None``.

    ``None`` means the global economy applies: the server never enabled one,
    the bot is not in a server, or premium is not active right now. The stored
    settings and member progress are kept either way.
    """
    if guild_id is None or pool is None:
        return None
    try:
        settings = await get_settings(pool, int(guild_id))
    except Exception:
        return None
    if not settings.get("enabled"):
        return None
    try:
        premium = await is_premium(pool, int(guild_id))
    except Exception:
        premium = False
    if not premium:
        return None
    return {"guild_id": int(guild_id), "settings": settings}


#: Cogs whose commands read or write economy accounts. Only these need the
#: per-command database read; every other command pays nothing.
ECONOMY_COGS = frozenset({"EconomyCog", "GamblingCog", "Blackjack", "Roulette", "Slots"})


async def bind_guild_economy(bot, ctx) -> dict | None:
    """Bind the contextvar for one command invocation and return its value."""
    command = getattr(ctx, "command", None)
    cog = getattr(command, "cog", None)
    if cog is not None and cog.__class__.__name__ not in ECONOMY_COGS:
        ACTIVE_GUILD_ECONOMY.set(None)
        return None
    guild = getattr(ctx, "guild", None)
    pool = getattr(bot, "cxn", None)
    active = await active_guild_economy(pool, getattr(guild, "id", None))
    ACTIVE_GUILD_ECONOMY.set(active)
    return active


def with_guild_economy(callback):
    """Bind the invoking server's economy around an interaction callback.

    Commands get their binding from the bot's before_invoke hook, but button,
    select, and context-menu callbacks run in their own task without that hook.
    The callback's view carries a cog or bot, and the interaction carries the
    client, so the server binding is restored for the callback.
    """
    @functools.wraps(callback)
    async def wrapper(self, interaction, *args, **kwargs):
        bot = getattr(self, "bot", None)
        if bot is None:
            bot = getattr(getattr(self, "cog", None), "bot", None)
        if bot is None:
            bot = getattr(interaction, "client", None)
        pool = getattr(bot, "cxn", None)
        guild = getattr(interaction, "guild", None)
        token = ACTIVE_GUILD_ECONOMY.set(
            await active_guild_economy(pool, getattr(guild, "id", None))
        )
        try:
            return await callback(self, interaction, *args, **kwargs)
        finally:
            ACTIVE_GUILD_ECONOMY.reset(token)

    return wrapper
