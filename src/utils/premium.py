"""
Premium server subscriptions.

A subscription belongs to a guild, renews monthly, and unlocks the perks listed
in ``PERKS``: AI image moderation (see ``utils.safety.nsfw_api``), a custom
server economy, server backups, and early access to new features. Payments are stored
separately from the subscription so the owner billing tab keeps a full history
even after a subscription expires or is gifted.

All timestamps are stored as ``YYYY-MM-DD HH:MM:SS`` in UTC, matching
``datetime('now')`` in SQLite, so string comparison and ordering stay correct
on both the SQLite and MongoDB backends.
"""

from __future__ import annotations

import json
import os
import secrets
from datetime import datetime, timedelta, timezone
from urllib.parse import quote as _url_quote

from config.links import gift_website

# ── Plan ─────────────────────────────────────────────────────────────────────

PREMIUM_PLAN = "premium_monthly"
PREMIUM_PRICE_CENTS = 1500          # $15.00 USD, monthly
PREMIUM_CURRENCY = "USD"
PREMIUM_MONTH_DAYS = 30
PREMIUM_REMINDER_DAYS = 3           # DM the owner this long before expiry
PREMIUM_GRACE_DAYS = 0              # expires_at is authoritative

PERKS = [
    {
        "key": "ai_image_moderation",
        "title": "AI image moderation",
        "description": "Every image posted in your server is scored by fal.ai's NSFW model and removed automatically.",
    },
    {
        "key": "custom_server_economy",
        "title": "Custom server economy",
        "description": "Give your server its own economy with a custom currency, starting balance, card colour, and lottery channel, separate from the global economy. Progress is kept if premium lapses.",
    },
    {
        "key": "server_backups",
        "title": "Server backups",
        "description": "Save snapshots of your server's roles, channels, permissions, emojis, stickers, Niko settings, and moderation records. Restoring a backup is always allowed, even without premium.",
    },
    {
        "key": "early_access",
        "title": "Early access to new features",
        "description": "Try new and experimental features in your server before they are released to everyone. Today this includes the local autoplay music algorithm.",
    },
]

# ── Terms and pricing ────────────────────────────────────────────────────────

#: Every term a subscription or a gift can be bought for, shortest first.
TERM_MONTHS = (1, 3, 6, 12)

#: List price of each term. The monthly price stays the anchor, so a longer
#: term is cheaper per month rather than merely longer.
TERM_PRICES_CENTS = {
    1: PREMIUM_PRICE_CENTS,   # $15.00 / month
    3: 3900,                  # $13.00 / month
    6: 7200,                  # $12.00 / month
    12: 13200,                # $11.00 / month
}

#: Optional seasonal sale. Configured rather than coded so a campaign needs no
#: deploy: PREMIUM_SALE={"percent":25,"starts_at":"2026-12-20","ends_at":"2027-01-03","label":"Winter sale"}
SALE_ENV_VAR = "PREMIUM_SALE"

STATUS_ACTIVE = "active"
STATUS_EXPIRED = "expired"
STATUS_CANCELLED = "cancelled"

KIND_PURCHASE = "purchase"
KIND_RENEWAL = "renewal"
KIND_GIFT = "gift"
KIND_STAFF = "staff"

GIFT_SOURCE_PURCHASE = "purchase"
GIFT_SOURCE_STAFF = "staff"
GIFT_STATUS_AVAILABLE = "available"
GIFT_STATUS_CLAIMED = "claimed"
GIFT_STATUS_REVOKED = "revoked"

PAID_STATUSES = {"paid", "confirmed"}
OPEN_STATUSES = {"waiting", "paying", "confirming"}


# ── Pure date and plan helpers (unit tested without a database) ──────────────

def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def to_iso(moment: datetime) -> str:
    return moment.replace(microsecond=0).isoformat(sep=" ")


def now_iso() -> str:
    return to_iso(utcnow())


def parse_ts(value) -> datetime | None:
    """Parse a stored timestamp; unreadable values mean "never"."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.replace(tzinfo=None) if value.tzinfo else value
    text = str(value).strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(text[:19], fmt)
        except ValueError:
            continue
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.replace(tzinfo=None) if parsed.tzinfo else parsed


def next_expiry(current_expires_at, months: int = 1, now: datetime | None = None) -> str:
    """Extend a live subscription, or start a fresh term once it has lapsed.

    Renewing early must never delete paid days, so the new term starts where the
    old one ends. Renewing a lapsed subscription starts from now.
    """
    moment = now or utcnow()
    months = max(1, int(months))
    current = parse_ts(current_expires_at)
    start = current if current and current > moment else moment
    return to_iso(start + timedelta(days=PREMIUM_MONTH_DAYS * months))


def subscription_is_active(row, now: datetime | None = None) -> bool:
    """True while a subscription row is paid up and inside its term."""
    if not row:
        return False
    if str(row.get("status", "")).lower() != STATUS_ACTIVE:
        return False
    expires = parse_ts(row.get("expires_at"))
    return bool(expires and expires > (now or utcnow()))


def days_remaining(row, now: datetime | None = None) -> int:
    """Whole days left in the current term (0 when expired)."""
    expires = parse_ts((row or {}).get("expires_at"))
    if expires is None:
        return 0
    delta = expires - (now or utcnow())
    return max(0, int(delta.total_seconds() // 86400))


def reminder_due(row, now: datetime | None = None, days: int = PREMIUM_REMINDER_DAYS) -> bool:
    """True when the owner should be warned before the term runs out.

    A reminder is sent once per term: ``reminder_sent_at`` is cleared whenever
    the subscription is renewed or granted again.
    """
    if not subscription_is_active(row, now):
        return False
    if (row or {}).get("reminder_sent_at"):
        return False
    expires = parse_ts((row or {}).get("expires_at"))
    if expires is None:
        return False
    return expires - (now or utcnow()) <= timedelta(days=days)


def price_label(cents: int = PREMIUM_PRICE_CENTS, currency: str = PREMIUM_CURRENCY) -> str:
    return f"${cents / 100:,.2f} {currency}"


def term_months(value) -> int | None:
    """One of the offered terms from arbitrary input, or None."""
    try:
        months = int(value)
    except (TypeError, ValueError):
        return None
    return months if months in TERM_MONTHS else None


def term_price_cents(months: int) -> int:
    """List price of one term; an unsupported term is refused, never guessed."""
    try:
        return TERM_PRICES_CENTS[int(months)]
    except (KeyError, TypeError, ValueError):
        raise ValueError("That subscription length is not available.") from None


def term_per_month_cents(months: int) -> int:
    """Whole cents per month for a term, for display next to the total."""
    months = int(months)
    return term_price_cents(months) // months


def term_saving_cents(months: int) -> int:
    """What a term saves against paying the monthly price every month."""
    return max(0, PREMIUM_PRICE_CENTS * int(months) - term_price_cents(months))


def terms_payload() -> list[dict]:
    """Every term for the checkout pages, priced from this one place."""
    return [
        {
            "months": months,
            "price_cents": TERM_PRICES_CENTS[months],
            "price_label": price_label(TERM_PRICES_CENTS[months]),
            "per_month_cents": term_per_month_cents(months),
            "saving_cents": term_saving_cents(months),
        }
        for months in TERM_MONTHS
    ]


def parse_sale(raw) -> dict | None:
    """Read a sale window; anything unreadable means "no sale", never an error."""
    if not raw:
        return None
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (TypeError, ValueError):
            return None
    if not isinstance(raw, dict):
        return None
    try:
        percent = int(raw.get("percent") or 0)
    except (TypeError, ValueError):
        return None
    if not 0 < percent < 100:
        return None
    starts = parse_ts(raw.get("starts_at"))
    ends = parse_ts(raw.get("ends_at"))
    if starts and ends and ends <= starts:
        return None
    label = str(raw.get("label") or "Sale").strip() or "Sale"
    return {"percent": percent, "label": label, "starts_at": starts, "ends_at": ends}


def sale_is_active(sale, now: datetime | None = None) -> bool:
    """True inside the sale's own window; a missing date means open-ended."""
    if not sale:
        return False
    moment = now or utcnow()
    if sale.get("starts_at") and moment < sale["starts_at"]:
        return False
    if sale.get("ends_at") and moment >= sale["ends_at"]:
        return False
    return True


def active_sale(now: datetime | None = None, raw=None) -> dict | None:
    """The configured sale, but only while it is actually running."""
    sale = parse_sale(os.getenv(SALE_ENV_VAR) if raw is None else raw)
    return sale if sale_is_active(sale, now) else None


def sale_view(now: datetime | None = None) -> dict | None:
    """The sale as the checkout pages need it, or None when none is running."""
    sale = active_sale(now)
    if sale is None:
        return None
    return {
        "label": sale["label"],
        "percent": sale["percent"],
        "ends_at": to_iso(sale["ends_at"]) if sale.get("ends_at") else None,
        "first_term_only": True,
    }


def quote(
    months: int,
    *,
    first_term: bool = True,
    now: datetime | None = None,
    partner_percent: int = 0,
) -> dict:
    """Price one term. The browser may choose a term, never an amount.

    A sale applies to a server's first term only, so a campaign cannot turn
    into a permanent discount on renewals. Active partners get their own
    discount on every term; when a sale is also running, the better of the two
    applies once (discounts do not stack).
    """
    months = int(months)
    list_cents = term_price_cents(months)
    sale = active_sale(now) if first_term else None
    sale_percent = int(sale["percent"]) if sale else 0
    try:
        partner_percent = max(0, min(90, int(partner_percent or 0)))
    except (TypeError, ValueError):
        partner_percent = 0
    use_partner = partner_percent > 0 and partner_percent >= sale_percent
    percent = partner_percent if use_partner else sale_percent
    discount_cents = list_cents * percent // 100
    amount_cents = list_cents - discount_cents
    label = "Partner discount" if use_partner else (sale["label"] if sale else None)
    return {
        "months": months,
        "list_cents": list_cents,
        "amount_cents": amount_cents,
        "discount_cents": discount_cents,
        "discount_percent": percent,
        "per_month_cents": amount_cents // months,
        "sale_label": label,
        "sale_ends_at": to_iso(sale["ends_at"]) if sale and sale.get("ends_at") else None,
        "partner_discount": use_partner,
        "partner_discount_percent": partner_percent if use_partner else 0,
    }


def subscription_view(row) -> dict | None:
    """Shape a subscription row for the dashboard and bot embeds."""
    if not row:
        return None
    active = subscription_is_active(row)
    return {
        "guild_id": str(row.get("guild_id", "")),
        "plan": row.get("plan", PREMIUM_PLAN),
        "status": STATUS_ACTIVE if active else str(row.get("status", STATUS_EXPIRED)),
        "active": active,
        "price_cents": int(row.get("price_cents", PREMIUM_PRICE_CENTS) or 0),
        "currency": row.get("currency", PREMIUM_CURRENCY),
        "started_at": row.get("started_at"),
        "expires_at": row.get("expires_at"),
        "days_remaining": days_remaining(row),
        "source": row.get("source", KIND_PURCHASE),
        "gifted_by": str(row["gifted_by"]) if row.get("gifted_by") else None,
        "gifted_by_name": row.get("gifted_by_name"),
    }


# ── Database helpers ─────────────────────────────────────────────────────────

def _require_pool(pool):
    if pool is None:
        raise RuntimeError("The primary database is not available")
    return pool


async def get_subscription(pool, guild_id: int) -> dict | None:
    pool = _require_pool(pool)
    return await pool.documents("premium_subscriptions").read_one({"guild_id": int(guild_id)})


async def is_premium(pool, guild_id: int) -> bool:
    """Whether a guild may use premium perks right now."""
    try:
        return subscription_is_active(await get_subscription(pool, guild_id))
    except Exception:
        return False


async def activate_subscription(
    pool,
    *,
    guild_id: int,
    months: int = 1,
    source: str = KIND_PURCHASE,
    payer_id: int | None = None,
    gifted_by: int | None = None,
    gifted_by_name: str | None = None,
    owner_id: int | None = None,
    now: datetime | None = None,
) -> dict:
    """Grant or extend premium for a guild and return the stored row."""
    pool = _require_pool(pool)
    guild_id = int(guild_id)
    current = await get_subscription(pool, guild_id)
    moment = now or utcnow()
    expires_at = next_expiry((current or {}).get("expires_at"), months, now=moment)
    started_at = (current or {}).get("started_at") or to_iso(moment)

    # Mongo omits SQL expressions in SET clauses, so merge the carried-over
    # fields here instead of relying on COALESCE.
    keep_gifted_by = (current or {}).get("gifted_by")
    keep_gifted_by_name = (current or {}).get("gifted_by_name")
    keep_owner = (current or {}).get("owner_id")
    if payer_id is not None and source in {KIND_PURCHASE, KIND_RENEWAL}:
        # The latest payer is the fallback the renewal reminder reaches back to
        # if the server has no recorded owner.
        keep_owner = keep_owner or int(payer_id)

    store = pool.documents("premium_subscriptions")
    if current is None:
        await store.write({
            "guild_id": guild_id,
            "plan": PREMIUM_PLAN,
            "status": STATUS_ACTIVE,
            "price_cents": PREMIUM_PRICE_CENTS,
            "currency": PREMIUM_CURRENCY,
            "started_at": started_at,
            "expires_at": expires_at,
            "source": source,
            "gifted_by": gifted_by,
            "gifted_by_name": gifted_by_name,
            "owner_id": owner_id if owner_id is not None else keep_owner,
            "reminder_sent_at": None,
            "updated_at": to_iso(moment),
        })
    else:
        await store.update(
            {"guild_id": guild_id},
            {"$set": {
                "status": STATUS_ACTIVE,
                "expires_at": expires_at,
                "source": source,
                "gifted_by": gifted_by if gifted_by is not None else keep_gifted_by,
                "gifted_by_name": gifted_by_name if gifted_by_name is not None else keep_gifted_by_name,
                "owner_id": owner_id if owner_id is not None else keep_owner,
                "reminder_sent_at": None,
                "updated_at": to_iso(moment),
            }},
        )

    return await get_subscription(pool, guild_id) or {}


async def set_subscription_status(pool, guild_id: int, status: str, now: datetime | None = None) -> bool:
    pool = _require_pool(pool)
    await pool.documents("premium_subscriptions").update(
        {"guild_id": int(guild_id)},
        {"$set": {"status": status, "updated_at": to_iso(now or utcnow())}},
    )
    return True


async def expire_lapsed(pool, now: datetime | None = None) -> list[dict]:
    """Mark subscriptions past their term as expired; return those that changed."""
    pool = _require_pool(pool)
    moment = now or utcnow()
    store = pool.documents("premium_subscriptions")
    rows = await store.read({"status": STATUS_ACTIVE})
    changed = []
    for row in rows:
        expires = parse_ts(row.get("expires_at"))
        if expires is not None and expires <= moment:
            await store.update(
                {"guild_id": int(row["guild_id"])},
                {"$set": {"status": STATUS_EXPIRED, "updated_at": to_iso(moment)}},
            )
            changed.append(dict(row))
    return changed


async def subscriptions_due_for_reminder(pool, now: datetime | None = None, days: int = PREMIUM_REMINDER_DAYS) -> list[dict]:
    pool = _require_pool(pool)
    rows = await pool.documents("premium_subscriptions").read({"status": STATUS_ACTIVE})
    return [dict(row) for row in rows if reminder_due(dict(row), now=now, days=days)]


async def mark_reminder_sent(pool, guild_id: int, now: datetime | None = None) -> None:
    pool = _require_pool(pool)
    await pool.documents("premium_subscriptions").update(
        {"guild_id": int(guild_id)},
        {"$set": {"reminder_sent_at": to_iso(now or utcnow())}},
    )


async def record_payment(
    pool,
    *,
    order_id: str,
    track_id: str,
    guild_id: int,
    payer_id: int,
    kind: str = KIND_PURCHASE,
    months: int = 1,
    amount_cents: int = PREMIUM_PRICE_CENTS,
    currency: str = PREMIUM_CURRENCY,
    pay_currency: str | None = None,
    address: str | None = None,
    pay_amount: float | None = None,
    qr_code: str | None = None,
    expires_at: int | None = None,
    status: str = "Waiting",
    list_cents: int | None = None,
    promo: str | None = None,
) -> None:
    """Persist a checkout before the payer is sent to their wallet."""
    pool = _require_pool(pool)
    await pool.documents("premium_payments").write({
        "order_id": str(order_id),
        "track_id": str(track_id),
        "guild_id": int(guild_id),
        "payer_id": int(payer_id),
        "kind": kind,
        "months": int(months),
        "amount_cents": int(amount_cents),
        "currency": currency,
        "pay_currency": pay_currency,
        "address": address,
        "pay_amount": pay_amount,
        "qr_code": qr_code,
        "status": status,
        "created_at": now_iso(),
        "paid_at": None,
        "expires_at": expires_at,
        "list_cents": int(list_cents if list_cents is not None else amount_cents),
        "promo": promo or None,
    })


async def get_payment(pool, *, order_id: str | None = None, track_id: str | None = None) -> dict | None:
    pool = _require_pool(pool)
    store = pool.documents("premium_payments")
    if order_id:
        return await store.read_one({"order_id": str(order_id)})
    if track_id:
        return await store.read_one({"track_id": str(track_id)})
    return None


# ── Gift links ───────────────────────────────────────────────────────────────


def gift_origin() -> str:
    """The public origin of the gift site, e.g. ``https://gift.nikobot.cc``."""
    return gift_website()


def gift_url(gift_id: str) -> str:
    """The shareable gift link on the gift subdomain."""
    return f"{gift_origin()}/claim/{_url_quote(str(gift_id), safe='')}"


def gift_view(row) -> dict | None:
    """Shape a gift record for the website without exposing account ids."""
    if not row:
        return None
    gift_id = str(row.get("gift_id") or "")
    status = str(row.get("status") or GIFT_STATUS_AVAILABLE).lower()
    return {
        "id": gift_id,
        "gift_id": gift_id,
        "url": gift_url(gift_id) if gift_id else "",
        "months": int(row.get("months") or 1),
        "status": status,
        "available": status == GIFT_STATUS_AVAILABLE,
        "claimed": status == GIFT_STATUS_CLAIMED,
        "source": row.get("source") or GIFT_SOURCE_PURCHASE,
        "label": row.get("label") or None,
        "gifter_name": row.get("gifter_name") or row.get("created_by_name") or None,
        "guild_id": str(row["guild_id"]) if row.get("guild_id") not in (None, "", 0, "0") else None,
        "guild_name": row.get("guild_name") or None,
        "claimed_by_name": row.get("claimed_by_name") or None,
        "claimed_at": row.get("claimed_at"),
        "created_at": row.get("created_at"),
    }


async def get_gift(pool, gift_id: str) -> dict | None:
    pool = _require_pool(pool)
    return await pool.documents("premium_gifts").read_one({"gift_id": str(gift_id)})


async def get_gift_by_order(pool, order_id: str) -> dict | None:
    pool = _require_pool(pool)
    return await pool.documents("premium_gifts").read_one({"order_id": str(order_id)})


async def create_gift(
    pool,
    *,
    months: int,
    source: str = GIFT_SOURCE_PURCHASE,
    order_id: str | None = None,
    payer_id: int | None = None,
    gifter_name: str | None = None,
    created_by: int | None = None,
    created_by_name: str | None = None,
    label: str | None = None,
    now: datetime | None = None,
) -> dict:
    """Store a new single-use gift link."""
    pool = _require_pool(pool)
    store = pool.documents("premium_gifts")
    gift_id = secrets.token_urlsafe(18)
    for _ in range(5):
        if await store.read_one({"gift_id": gift_id}) is None:
            break
        gift_id = secrets.token_urlsafe(18)
    moment = now or utcnow()
    row = {
        "gift_id": gift_id,
        "order_id": str(order_id) if order_id else None,
        "payer_id": int(payer_id) if payer_id else None,
        "created_by": int(created_by) if created_by else None,
        "gifter_name": gifter_name or created_by_name or None,
        "created_by_name": created_by_name or None,
        "label": (label or "").strip()[:120] or None,
        "source": source,
        "months": max(1, int(months)),
        "status": GIFT_STATUS_AVAILABLE,
        "guild_id": None,
        "guild_name": None,
        "claimed_by": None,
        "claimed_by_name": None,
        "claimed_at": None,
        "created_at": to_iso(moment),
        "updated_at": to_iso(moment),
    }
    await store.write(row)
    return await get_gift(pool, gift_id) or row


async def ensure_gift_for_payment(
    pool,
    payment: dict,
    *,
    gifter_name: str | None = None,
) -> dict:
    """Return the gift link for a paid gift payment, creating it once."""
    order_id = str(payment.get("order_id") or "")
    if order_id:
        existing = await get_gift_by_order(pool, order_id)
        if existing is not None:
            return existing
    return await create_gift(
        pool,
        months=int(payment.get("months") or 1),
        source=GIFT_SOURCE_PURCHASE,
        order_id=order_id or None,
        payer_id=int(payment.get("payer_id") or 0) or None,
        gifter_name=gifter_name,
    )


async def claim_gift(
    pool,
    gift_id: str,
    *,
    guild_id: int,
    user_id: int,
    user_name: str | None = None,
    guild_name: str | None = None,
    now: datetime | None = None,
) -> dict:
    """Claim one available gift for a guild exactly once."""
    pool = _require_pool(pool)
    store = pool.documents("premium_gifts")
    gift = await store.read_one({"gift_id": str(gift_id)})
    if gift is None:
        raise LookupError("Gift not found.")
    status = str(gift.get("status") or GIFT_STATUS_AVAILABLE).lower()
    if status == GIFT_STATUS_REVOKED:
        raise ValueError("This gift link was revoked.")
    if status == GIFT_STATUS_CLAIMED:
        raise ValueError("This gift has already been claimed.")
    moment = now or utcnow()
    result = await store.update(
        {"gift_id": str(gift_id), "status": GIFT_STATUS_AVAILABLE},
        {"$set": {
            "status": GIFT_STATUS_CLAIMED,
            "guild_id": int(guild_id),
            "guild_name": guild_name,
            "claimed_by": int(user_id),
            "claimed_by_name": user_name,
            "claimed_at": to_iso(moment),
            "updated_at": to_iso(moment),
        }},
    )
    if not int(result.get("matched_count") or 0):
        latest = await store.read_one({"gift_id": str(gift_id)})
        if latest is None:
            raise LookupError("Gift not found.")
        if str(latest.get("status") or "").lower() == GIFT_STATUS_REVOKED:
            raise ValueError("This gift link was revoked.")
        raise ValueError("This gift has already been claimed.")
    return await get_gift(pool, gift_id) or {}


async def release_gift(pool, gift_id: str) -> None:
    """Put a claimed gift back on the shelf if activation fails."""
    pool = _require_pool(pool)
    await pool.documents("premium_gifts").update(
        {"gift_id": str(gift_id), "status": GIFT_STATUS_CLAIMED},
        {"$set": {
            "status": GIFT_STATUS_AVAILABLE,
            "guild_id": None,
            "guild_name": None,
            "claimed_by": None,
            "claimed_by_name": None,
            "claimed_at": None,
            "updated_at": now_iso(),
        }},
    )


async def revoke_gift(pool, gift_id: str) -> bool:
    """Revoke an unclaimed gift link; claimed or missing returns False."""
    pool = _require_pool(pool)
    result = await pool.documents("premium_gifts").update(
        {"gift_id": str(gift_id), "status": GIFT_STATUS_AVAILABLE},
        {"$set": {"status": GIFT_STATUS_REVOKED, "updated_at": now_iso()}},
    )
    return bool(int(result.get("matched_count") or 0))


async def list_gifts(pool, limit: int = 100) -> list[dict]:
    pool = _require_pool(pool)
    return await pool.documents("premium_gifts").read(
        sort=[("created_at", -1), ("gift_id", -1)], limit=int(limit)
    )


async def update_payment_status(pool, track_id: str, status: str) -> None:
    pool = _require_pool(pool)
    await pool.documents("premium_payments").update(
        {"track_id": str(track_id)}, {"$set": {"status": status}}
    )


async def confirm_payment(pool, track_id: str) -> tuple[dict | None, bool]:
    """Mark a premium payment paid exactly once.

    ``newly_paid`` gates the subscription grant and the notification DMs, so a
    provider that retries its callback cannot extend a term twice.
    """
    pool = _require_pool(pool)
    payment = await get_payment(pool, track_id=track_id)
    if payment is None:
        return None, False
    if str(payment.get("status", "")).lower() in PAID_STATUSES:
        return payment, False
    await pool.documents("premium_payments").update(
        {"track_id": str(track_id)},
        {"$set": {"status": "Paid", "paid_at": now_iso()}},
    )
    refreshed = await get_payment(pool, track_id=track_id) or payment
    return refreshed, True


async def recent_payments(pool, limit: int = 50) -> list[dict]:
    pool = _require_pool(pool)
    return await pool.documents("premium_payments").read(
        sort=[("created_at", -1), ("order_id", -1)], limit=int(limit)
    )


async def save_payment_note(pool, *, order_id: str, note: str) -> None:
    """Save a billing note on its own, leaving the decision untouched.

    Notes are written as the owner types them, not as a side effect of flagging
    or resolving, so a note is never lost by not pressing a decision button.
    """
    pool = _require_pool(pool)
    await pool.documents("premium_payments").update(
        {"order_id": str(order_id)}, {"$set": {"issue_note": note}}
    )


async def resolve_payment(
    pool,
    *,
    order_id: str,
    status: str | None,
    note: str = "",
    staff_id: int | None = None,
) -> bool:
    """Record, change, or clear the billing decision for one payment.

    ``status`` is ``"open"`` (needs attention) or ``"resolved"``; ``None``
    clears the decision so a misclick can be undone. ``resolved_by`` and
    ``resolved_at`` are the stamp of the *current* decision, so clearing them
    is what makes an undo real. Nothing here touches the payment itself.
    """
    pool = _require_pool(pool)
    store = pool.documents("premium_payments")
    if status is None:
        await store.update(
            {"order_id": str(order_id)},
            {"$set": {
                "issue_status": None,
                "issue_note": note,
                "resolved_by": None,
                "resolved_at": None,
            }},
        )
        return True
    await store.update(
        {"order_id": str(order_id)},
        {"$set": {
            "issue_status": status,
            "issue_note": note,
            "resolved_by": staff_id,
            "resolved_at": now_iso(),
        }},
    )
    return True


async def list_subscriptions(pool, limit: int = 100) -> list[dict]:
    pool = _require_pool(pool)
    return await pool.documents("premium_subscriptions").read(
        sort=[("expires_at", -1)], limit=int(limit)
    )


async def billing_totals(pool) -> dict:
    """Small revenue summary for the owner billing tab."""
    pool = _require_pool(pool)
    # Filtered in Python: a null comparison is not portable across the document
    # backends, and a null ``paid_at`` simply means the payment never landed.
    rows = [
        row
        for row in await pool.documents("premium_payments").read()
        if row.get("paid_at") is not None
    ]
    total = sum(int(row.get("amount_cents", 0) or 0) for row in rows)
    return {"paid_count": len(rows), "paid_cents": total}


# ── Bot-wide beta access ────────────────────────────────────────────────────
#
# A per-user grant that has nothing to do with the paid server subscription
# above. It is deliberately named for what it is (staff-granted access) so the
# two concepts cannot be confused in support, and the table keeps its old name
# because renaming it would mean migrating every existing deployment.

class BetaAccess:
    """Read and update bot-wide beta-access grants (table ``premium_users``)."""

    @classmethod
    async def is_granted(cls, pool, user_id: int) -> bool:
        """Return whether *user_id* has been granted beta access."""
        pool = _require_pool(pool)
        return await pool.documents("premium_users").read_one(
            {"user_id": int(user_id)}
        ) is not None

    @classmethod
    async def add(cls, pool, user_id: int) -> bool:
        """Grant beta access; return False when the user already has it."""
        pool = _require_pool(pool)
        user_id = int(user_id)
        if await cls.is_granted(pool, user_id):
            return False
        await pool.documents("premium_users").write({"user_id": user_id})
        return True

    @classmethod
    async def remove(cls, pool, user_id: int) -> bool:
        """Revoke beta access; return False when the user had no grant."""
        pool = _require_pool(pool)
        user_id = int(user_id)
        if not await cls.is_granted(pool, user_id):
            return False
        await pool.documents("premium_users").delete({"user_id": user_id})
        return True

    @classmethod
    async def list_users(cls, pool) -> list[int]:
        """Return every granted user ID."""
        pool = _require_pool(pool)
        rows = await pool.documents("premium_users").read(sort=[("user_id", 1)])
        return [int(row["user_id"]) for row in rows]

    @classmethod
    async def mode_enabled(cls, pool, user_id: int) -> bool:
        """Whether a granted member has switched beta mode on.

        The switch is stored on the same row as the grant. Losing the grant
        therefore loses the mode with it, and a member who never opted in
        keeps the normal commands.
        """
        pool = _require_pool(pool)
        row = await pool.documents("premium_users").read_one({"user_id": int(user_id)})
        value = (row or {}).get("beta_mode")
        try:
            return int(value or 0) == 1
        except (TypeError, ValueError):
            return False

    @classmethod
    async def set_mode(cls, pool, user_id: int, enabled: bool) -> bool:
        """Switch beta mode; returns False when the member has no grant."""
        pool = _require_pool(pool)
        user_id = int(user_id)
        if not await cls.is_granted(pool, user_id):
            return False
        await pool.documents("premium_users").update(
            {"user_id": user_id}, {"$set": {"beta_mode": 1 if enabled else 0}}
        )
        return True


async def has_early_access(pool, guild_id: int | None, user_id: int | None = None) -> bool:
    """Whether someone may use new and experimental features early.

    A server with active premium gets early access. A member with staff-granted
    beta mode keeps it too, so the existing beta testers lose nothing.
    """
    if guild_id is not None and await is_premium(pool, guild_id):
        return True
    if user_id is not None:
        try:
            return await BetaAccess.mode_enabled(pool, int(user_id))
        except Exception:
            return False
    return False
