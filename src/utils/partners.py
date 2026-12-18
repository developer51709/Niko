"""Invite-only Niko server partners: records, links, discounts, and support ads."""

from __future__ import annotations

import os
import re
from datetime import datetime, timezone

from config.links import partner_website
from utils import logging

PARTNER_DISCOUNT_PERCENT = 25
MAX_AD_MESSAGE_LENGTH = 1500
PARTNER_AD_FORMAT_VERSION = 2
VALID_STATUSES = ("active", "pending", "revoked")
STAFF_ROLES = {"owner", "partnerships_promotions_lead", "partnership_manager"}
_SLUG_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,30}[a-z0-9])?$")


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def normalize_slug(slug: str | None) -> str:
    """Fold a proposed partner slug into the form links use."""
    return str(slug or "").strip().lower()


def validate_slug(slug: str | None) -> str:
    """Return a valid, link-safe partner slug or raise ``ValueError``."""
    value = normalize_slug(slug)
    if len(value) < 2 or len(value) > 32 or not _SLUG_RE.fullmatch(value):
        raise ValueError(
            "The partner slug must be 2-32 lowercase letters, numbers, or hyphens, "
            "with no hyphen at either end."
        )
    return value


def partner_url(slug: str) -> str:
    """The public partner landing link issued to an approved partner."""
    clean = normalize_slug(slug)
    return f"{partner_website().rstrip('/')}/{clean}"


def default_ad_message(guild_name: str | None, slug: str, *, link: str | None = None) -> str:
    """The starting text a partner can edit in their portal."""
    name = str(guild_name or "Our community").strip() or "Our community"
    return (
        f"**{name} is an official Niko partner!**\n"
        "Niko brings moderation, tickets, levels, giveaways, and more to our community. "
        "Add Niko to your server and see what it can do."
    )


def strip_partner_link(message: str | None, slug: str | None) -> str:
    """Remove the partner-page URL from ad text; the button already links there."""
    value = str(message or "").strip()
    if not value or not slug:
        return value
    link = partner_url(slug)
    if link not in value:
        return value
    cleaned = re.sub(rf"\s*{re.escape(link)}/?\s*", " ", value)
    cleaned = re.sub(r"\s+([,.;!?])", r"\1", cleaned)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    cleaned = cleaned.strip()
    cleaned = re.sub(r"[\s:–—-]+$", "", cleaned)
    return cleaned


def validate_ad_message(message: str | None, slug: str | None = None) -> str:
    """Check a partner's support-server ad copy."""
    value = str(message or "").strip()
    if not value:
        raise ValueError("Write an ad message before saving.")
    if len(value) > MAX_AD_MESSAGE_LENGTH:
        raise ValueError(f"The ad message must be {MAX_AD_MESSAGE_LENGTH} characters or fewer.")
    value = strip_partner_link(value, slug)
    if not value:
        raise ValueError("Write an ad message before saving.")
    return value


def _clamp_discount(value) -> int:
    try:
        percent = int(value)
    except (TypeError, ValueError):
        percent = PARTNER_DISCOUNT_PERCENT
    return max(0, min(90, percent))


def _row_link(row: dict) -> str:
    return partner_url(row.get("slug", ""))


def partner_view(row: dict | None, *, public: bool = False) -> dict | None:
    """Shape a partners row for the portal, staff tools, or public landing page."""
    if not row:
        return None
    active = str(row.get("status") or "active") == "active"
    view = {
        "guild_id": str(row.get("guild_id", "")),
        "slug": row.get("slug"),
        "guild_name": row.get("guild_name") or "Partner server",
        "guild_icon_url": row.get("guild_icon_url"),
        "partner_url": _row_link(row),
        "status": row.get("status") or "active",
        "active": active,
        "premium_discount_percent": _clamp_discount(row.get("premium_discount_percent")),
        "priority_support": bool(row.get("priority_support", 1)),
        "invite_url": row.get("invite_url"),
    }
    if public:
        return view
    view.update({
        "owner_id": str(row["owner_id"]) if row.get("owner_id") is not None else None,
        "owner_name": row.get("owner_name"),
        "owner_avatar_url": row.get("owner_avatar_url"),
        "ad_message": row.get("ad_message") or "",
        "support_channel_id": str(row["support_channel_id"]) if row.get("support_channel_id") else None,
        "support_message_id": str(row["support_message_id"]) if row.get("support_message_id") else None,
        "published": bool(row.get("support_message_id")),
        "notes": row.get("notes") or "",
        "created_by": str(row["created_by"]) if row.get("created_by") is not None else None,
        "created_at": row.get("created_at"),
        "updated_at": row.get("updated_at"),
        "revoked_at": row.get("revoked_at"),
    })
    return view


def _require_pool(pool):
    if pool is None:
        raise RuntimeError("The primary database is not available.")
    return pool


async def get_partner_by_guild(pool, guild_id: int) -> dict | None:
    pool = _require_pool(pool)
    return await pool.documents("partners").read_one({"guild_id": int(guild_id)})


async def get_partner_by_slug(pool, slug: str, *, active_only: bool = True) -> dict | None:
    pool = _require_pool(pool)
    clean = normalize_slug(slug)
    if not clean:
        return None
    row = await pool.documents("partners").read_one({"slug": clean})
    if row and active_only and str(row.get("status") or "") != "active":
        return None
    return row


async def list_partners(pool) -> list[dict]:
    pool = _require_pool(pool)
    rows = await pool.documents("partners").read({})
    rows.sort(key=lambda row: str(row.get("guild_name") or "").casefold())
    return rows


async def list_partners_for_owner(pool, owner_id: int | None) -> list[dict]:
    if not owner_id:
        return []
    rows = await list_partners(pool)
    return [row for row in rows if str(row.get("owner_id") or "") == str(owner_id)]


async def create_partner(
    pool,
    *,
    guild_id: int,
    guild_name: str,
    guild_icon_url: str | None,
    owner_id: int,
    owner_name: str | None = None,
    owner_avatar_url: str | None = None,
    slug: str,
    created_by: int | None = None,
    ad_message: str | None = None,
    notes: str = "",
) -> dict:
    """Approve a server as an official partner and issue its permanent link."""
    pool = _require_pool(pool)
    guild_id = int(guild_id)
    clean_slug = validate_slug(slug)
    store = pool.documents("partners")
    if await store.read_one({"guild_id": guild_id}) is not None:
        raise ValueError("That server is already a partner.")
    if await store.read_one({"slug": clean_slug}) is not None:
        raise ValueError("That partner slug is already in use.")
    message = (
        validate_ad_message(ad_message, clean_slug)
        if ad_message is not None and str(ad_message).strip()
        else default_ad_message(guild_name, clean_slug)
    )
    now = _now()
    row = {
        "guild_id": guild_id,
        "slug": clean_slug,
        "guild_name": str(guild_name or "Partner server")[:100],
        "guild_icon_url": guild_icon_url,
        "owner_id": int(owner_id) if owner_id else None,
        "owner_name": owner_name,
        "owner_avatar_url": owner_avatar_url,
        "status": "active",
        "ad_message": message,
        "invite_url": None,
        "invite_code": None,
        "invite_channel_id": None,
        "ad_format_version": PARTNER_AD_FORMAT_VERSION,
        "support_channel_id": None,
        "support_message_id": None,
        "premium_discount_percent": PARTNER_DISCOUNT_PERCENT,
        "priority_support": 1,
        "notes": str(notes or "")[:1000],
        "created_by": int(created_by) if created_by else None,
        "created_at": now,
        "updated_at": now,
        "revoked_at": None,
    }
    await store.write(row)
    return row


async def update_partner_ad(pool, guild_id: int, message: str) -> dict:
    """Change the ad a partner displays in the Niko support server."""
    pool = _require_pool(pool)
    store = pool.documents("partners")
    row = await store.read_one({"guild_id": int(guild_id)})
    if row is None:
        raise LookupError("Partner not found.")
    if str(row.get("status") or "") != "active":
        raise ValueError("Only active partners can edit their ad.")
    value = validate_ad_message(message, row["slug"])
    await store.update(
        {"guild_id": int(guild_id)},
        {"$set": {"ad_message": value, "updated_at": _now()}},
    )
    row["ad_message"] = value
    row["updated_at"] = _now()
    return row


async def update_partner(
    pool,
    guild_id: int,
    *,
    status: str | None = None,
    notes: str | None = None,
    owner_id: int | None = None,
    owner_name: str | None = None,
    owner_avatar_url: str | None = None,
    premium_discount_percent=None,
) -> dict:
    """Staff updates to a partner: status, owner transfer, notes, or discount."""
    pool = _require_pool(pool)
    store = pool.documents("partners")
    row = await store.read_one({"guild_id": int(guild_id)})
    if row is None:
        raise LookupError("Partner not found.")
    updates: dict = {}
    if status is not None:
        clean_status = str(status).strip().lower()
        if clean_status not in VALID_STATUSES:
            raise ValueError("Partner status must be active, pending, or revoked.")
        updates["status"] = clean_status
        updates["revoked_at"] = _now() if clean_status == "revoked" else None
    if notes is not None:
        updates["notes"] = str(notes).strip()[:1000]
    if owner_id is not None:
        updates["owner_id"] = int(owner_id)
        if owner_name is not None:
            updates["owner_name"] = owner_name
        if owner_avatar_url is not None:
            updates["owner_avatar_url"] = owner_avatar_url
    if premium_discount_percent is not None:
        updates["premium_discount_percent"] = _clamp_discount(premium_discount_percent)
    if updates:
        updates["updated_at"] = _now()
        await store.update({"guild_id": int(guild_id)}, {"$set": updates})
        row.update(updates)
    return row


async def discount_for_guild(pool, guild_id: int) -> int:
    """The active partner premium discount for a guild, or zero."""
    if pool is None:
        return 0
    try:
        row = await get_partner_by_guild(pool, guild_id)
    except Exception:
        return 0
    if not row or str(row.get("status") or "") != "active":
        return 0
    return _clamp_discount(row.get("premium_discount_percent"))


async def partner_for_ticket(pool, guild_id: int | None, opener_id: int | None = None) -> dict | None:
    """Find the active partner that gives a ticket priority support."""
    if pool is None:
        return None
    try:
        rows = await pool.documents("partners").read({"status": "active"})
    except Exception:
        return None
    for row in rows:
        if guild_id is not None and str(row.get("guild_id")) == str(guild_id):
            return row
    if opener_id is not None:
        for row in rows:
            if str(row.get("owner_id") or "") == str(opener_id):
                return row
    return None


def invite_code(value: str | None) -> str:
    """Extract the code from a Discord invite URL."""
    match = re.search(r"(?:discord\.gg|discord(?:app)?\.com/invite)/([A-Za-z0-9-]+)", str(value or ""))
    return match.group(1) if match else ""


async def partner_invite_is_valid(bot, row: dict) -> bool:
    """Whether the stored partner invite is still live and permanent."""
    url = str(row.get("invite_url") or "").strip()
    if not url or bot is None:
        return False
    fetch_invite = getattr(bot, "fetch_invite", None)
    if not callable(fetch_invite):
        return False
    try:
        invite = await fetch_invite(url)
    except Exception:
        return False
    guild = getattr(invite, "guild", None)
    guild_id = getattr(guild, "id", None)
    if guild_id is not None and str(guild_id) != str(row.get("guild_id")):
        return False
    return getattr(invite, "expires_at", None) is None


def _partner_invite_channel(guild, row: dict):
    """Pick a text channel where Niko can maintain the partner invite."""
    channels = list(getattr(guild, "text_channels", ()) or ())
    me = getattr(guild, "me", None)

    def can_create(channel) -> bool:
        permissions_for = getattr(channel, "permissions_for", None)
        if not callable(permissions_for) or me is None:
            return True
        try:
            return bool(permissions_for(me).create_instant_invite)
        except Exception:
            return False

    stored_id = row.get("invite_channel_id")
    if stored_id:
        stored = None
        for channel in channels:
            if str(getattr(channel, "id", "")) == str(stored_id):
                stored = channel
                break
        if stored is None and callable(getattr(guild, "get_channel", None)):
            try:
                stored = guild.get_channel(int(stored_id))
            except (TypeError, ValueError):
                stored = None
        if stored is not None and can_create(stored):
            return stored

    eligible = [channel for channel in channels if can_create(channel)]
    if not eligible:
        return None
    preferred = ("invites", "invite", "partner-invites", "welcome", "general")

    def order(channel):
        name = str(getattr(channel, "name", "")).casefold()
        rank = preferred.index(name) if name in preferred else len(preferred)
        position = getattr(channel, "position", 9999)
        return (rank, position if isinstance(position, int) else 9999, int(getattr(channel, "id", 0) or 0))

    eligible.sort(key=order)
    return eligible[0]


async def ensure_partner_invite(bot, row: dict, *, guild=None) -> bool:
    """Create and save a permanent invite when the partner's stored invite is gone."""
    if str(row.get("status") or "active") != "active":
        return False
    if await partner_invite_is_valid(bot, row):
        return False
    if guild is None:
        getter = getattr(bot, "get_guild", None)
        if callable(getter):
            guild = getter(int(row["guild_id"]))
    if guild is None:
        fetcher = getattr(bot, "fetch_guild", None)
        if callable(fetcher):
            try:
                guild = await fetcher(int(row["guild_id"]))
            except Exception:
                guild = None
    if guild is None:
        raise RuntimeError("Niko is not in that server, so it cannot create the partner invite.")
    channel = _partner_invite_channel(guild, row)
    if channel is None:
        raise RuntimeError("Niko needs Create Invite in a text channel of the partner server.")
    try:
        invite = await channel.create_invite(
            max_age=0, max_uses=0, unique=True,
            reason="Maintain official Niko partner server invite",
        )
    except Exception as error:
        raise RuntimeError(f"Could not create the partner server invite: {error}") from error
    url = str(getattr(invite, "url", None) or f"https://discord.gg/{getattr(invite, 'code', '')}")
    code = str(getattr(invite, "code", None) or invite_code(url))
    invite_channel = getattr(invite, "channel", None) or channel
    updates = {
        "invite_url": url,
        "invite_code": code,
        "invite_channel_id": int(getattr(invite_channel, "id", getattr(channel, "id"))),
        "updated_at": _now(),
    }
    await bot.cxn.documents("partners").update(
        {"guild_id": int(row["guild_id"])}, {"$set": updates}
    )
    row.update(updates)
    return True


def partner_ad_view(row: dict):
    """Build the Components V2 support-server card for one partner ad."""
    import discord

    from config.links import invite_url

    link = _row_link(row)
    guild_name = row.get("guild_name") or "Partner server"
    message = strip_partner_link(
        str(row.get("ad_message") or default_ad_message(guild_name, row.get("slug"))),
        row.get("slug"),
    )
    partner_invite = str(row.get("invite_url") or "").strip()
    invite_line = f"\n\n**Partner server invite:** {partner_invite}" if partner_invite else ""
    client_id = os.environ.get("DISCORD_CLIENT_ID", "1520558530472448170")
    container = discord.ui.Container(
        discord.ui.TextDisplay(
            content=f"# Official Niko partner\n**{guild_name}**\n\n{message}{invite_line}"
        ),
        discord.ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small),
        discord.ui.ActionRow(
            discord.ui.Button(label="Add Niko", style=discord.ButtonStyle.link, url=invite_url(client_id)),
            discord.ui.Button(label="Partner page", style=discord.ButtonStyle.link, url=link),
        ),
        accent_colour=0x8BD5B1,
    )
    view = discord.ui.LayoutView(timeout=None)
    view.add_item(container)
    return view


async def publish_partner_ad(bot, row: dict) -> dict:
    """Post or edit a partner's ad in the support server's partners channel."""
    if bot is None or not getattr(bot, "cxn", None):
        raise RuntimeError("The bot database is unavailable.")
    if str(row.get("status") or "") != "active":
        return await remove_partner_ad(bot, row)
    await ensure_partner_invite(bot, row)
    from cogs.staff.support_server import get_support_ids

    ids = await get_support_ids(bot)
    channels = ids.get("channels") or {}
    channel_id = channels.get("partners")
    if not channel_id:
        raise RuntimeError("The support server has no partners channel configured.")
    channel = bot.get_channel(int(channel_id))
    if channel is None:
        try:
            channel = await bot.fetch_channel(int(channel_id))
        except Exception as error:
            raise RuntimeError(f"The support server partners channel is unavailable: {error}") from error
    view = partner_ad_view(row)
    message_id = row.get("support_message_id")
    message = None
    if message_id:
        try:
            message = await channel.fetch_message(int(message_id))
        except Exception:
            message = None
        if message is not None:
            await message.edit(view=view)
    if message is None:
        message = await channel.send(view=view)
    updates = {
        "support_channel_id": int(channel.id),
        "support_message_id": int(message.id),
        "ad_format_version": PARTNER_AD_FORMAT_VERSION,
        "updated_at": _now(),
    }
    raw_message = str(row.get("ad_message") or "").strip()
    if raw_message:
        cleaned = strip_partner_link(raw_message, row.get("slug")) or default_ad_message(row.get("guild_name"), row.get("slug"))
        if cleaned != row.get("ad_message"):
            updates["ad_message"] = cleaned
            row["ad_message"] = cleaned
    await bot.cxn.documents("partners").update({"guild_id": int(row["guild_id"])}, {"$set": updates})
    row.update(updates)
    return row


async def repair_partner_invite(bot, row: dict, *, guild=None) -> dict:
    """Recreate a deleted partner invite and update the support-server ad."""
    if row is None or str(row.get("status") or "") != "active":
        return row
    if bot is None or not getattr(bot, "cxn", None):
        return row
    try:
        changed = await ensure_partner_invite(bot, row, guild=guild)
    except Exception as error:
        logging.warning("Partners", f"Could not refresh invite for partner {row.get('slug')}: {error}")
        return row
    needs_publish = (
        changed
        or int(row.get("ad_format_version") or 1) != PARTNER_AD_FORMAT_VERSION
        or not row.get("support_message_id")
    )
    if needs_publish:
        try:
            await publish_partner_ad(bot, row)
        except Exception as error:
            logging.warning("Partners", f"Could not update partner ad for {row.get('slug')}: {error}")
    return row


async def remove_partner_ad(bot, row: dict) -> dict:
    """Delete the support-server ad for a revoked partner, best effort."""
    if bot is None:
        return row
    channel_id = row.get("support_channel_id")
    message_id = row.get("support_message_id")
    if channel_id and message_id:
        channel = bot.get_channel(int(channel_id))
        if channel is not None:
            try:
                await channel.get_partial_message(int(message_id)).delete()
            except Exception:
                pass
    updates = {
        "support_channel_id": None,
        "support_message_id": None,
        "updated_at": _now(),
    }
    if getattr(bot, "cxn", None):
        try:
            await bot.cxn.documents("partners").update(
                {"guild_id": int(row["guild_id"])}, {"$set": updates}
            )
        except Exception:
            pass
    row.update(updates)
    return row
