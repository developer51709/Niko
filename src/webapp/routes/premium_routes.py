"""Flask routes for premium subscriptions and billing."""

from .. import server as _server

globals().update({
    name: value
    for name, value in vars(_server).items()
    if not name.startswith("__")
})

import hmac
import hashlib
import json
import os

from flask import jsonify, request, Response, session

from cogs.donations.oxapay import (
    OxaPayClient,
    build_order_id,
    network_options,
    resolve_network,
)
from utils import logging
import utils.premium as billing

# Currencies offered by the white-label checkout. OxaPay settles the USD price
# into the chosen asset; the payer sends exactly the quoted amount.
CRYPTO_CURRENCIES = ("USDT", "ETH", "BTC", "BNB", "LTC", "DOGE", "TRX", "XMR")
PAYMENT_LIFETIME_MINUTES = 60
MAX_STAFF_GRANT_MONTHS = 12

#: Terms a page may ask for. The amount is always derived from these, never
#: from the request, so a browser cannot buy a year for the price of a month.
GIFT_MONTH_OPTIONS = billing.TERM_MONTHS
SUBSCRIBE_MONTH_OPTIONS = billing.TERM_MONTHS


def merchant_key() -> str:
    return (os.getenv("OXAPAY_API_KEY") or "").strip()


def payment_configured() -> bool:
    return bool(merchant_key())


def _user_id() -> int | None:
    raw = str(session.get("user", {}).get("id", "")).strip()
    return int(raw) if raw.isdigit() else None


def _display_name() -> str | None:
    user = session.get("user") or {}
    return user.get("global_name") or user.get("username")


def _billing_bot():
    if _discord_bot is None or not getattr(_discord_bot, "cxn", None):
        raise RuntimeError("The bot database is unavailable.")
    return _discord_bot


def _crypto_valid(value: str) -> bool:
    return str(value or "").upper() in CRYPTO_CURRENCIES


def _offered_months(value, offered=GIFT_MONTH_OPTIONS) -> int | None:
    """One of the offered terms, or None for anything else."""
    try:
        months = int(value)
    except (TypeError, ValueError):
        return None
    return months if months in offered else None


def _is_member(guild_id: int, user_id: int) -> bool:
    """Whether *user_id* is a member of *guild_id* according to the gateway."""
    bot = _discord_bot
    if bot is None:
        return False
    guild = bot.get_guild(int(guild_id))
    if guild is None:
        return False

    async def check():
        member = guild.get_member(int(user_id))
        if member is not None:
            return True
        try:
            await guild.fetch_member(int(user_id))
            return True
        except Exception:
            return False

    try:
        return bool(run_on_bot_loop(check()))
    except Exception:
        return False


def _checkout_payload(result: dict, *, order_id: str, price: dict) -> dict:
    data = result.get("data") or {}
    return {
        "ok": True,
        "order_id": order_id,
        "track_id": result.get("trackId"),
        "amount_cents": price["amount_cents"],
        "amount_label": billing.price_label(price["amount_cents"]),
        "list_cents": price["list_cents"],
        "list_label": billing.price_label(price["list_cents"]),
        "discount_cents": price["discount_cents"],
        "discount_percent": price["discount_percent"],
        "months": price["months"],
        "pay_currency": str(data.get("pay_currency") or "").upper() or None,
        "network": data.get("network"),
        "pay_amount": data.get("pay_amount"),
        "address": data.get("address"),
        "memo": data.get("memo") or None,
        "qr_code": data.get("qr_code"),
        "expires_at": data.get("expired_at"),
        "status_url": f"/api/premium/orders/{order_id}",
    }


# ── Public plan information ──────────────────────────────────────────────────

@app.route("/api/premium/plans")
def api_premium_plans():
    return jsonify({
        "plan": billing.PREMIUM_PLAN,
        "title": "Niko Premium",
        "price_cents": billing.PREMIUM_PRICE_CENTS,
        "price_label": billing.price_label(),
        "currency": billing.PREMIUM_CURRENCY,
        "months": 1,
        "perks": billing.PERKS,
        # Every term with its list price, and the one running sale (if any), so
        # both checkout pages render prices the server will actually charge.
        "terms": billing.terms_payload(),
        "discount": billing.sale_view(),
        "renewal_notice_days": billing.PREMIUM_REMINDER_DAYS,
        "currencies": list(CRYPTO_CURRENCIES),
        # The chains each currency can be paid on, so the page can let the
        # payer choose one instead of guessing on their behalf.
        "networks": network_options(),
        "gift": {
            "enabled": payment_configured(),
            "months": list(GIFT_MONTH_OPTIONS),
            "price_cents_per_month": billing.PREMIUM_PRICE_CENTS,
        },
        "methods": {
            "crypto": {"enabled": payment_configured()},
            "card": {"enabled": False, "message": "Card payments are coming soon."},
        },
    })


@app.route("/api/premium/gift-targets")
@require_auth
def api_premium_gift_targets():
    """Every mutual server the signed-in member belongs to, with premium state.

    Gifting needs membership rather than Manage Server, so the manage list is
    the wrong source. The gateway's member cache is the wrong source too: it
    only holds the members a guild has been chunked with, so a large server the
    member is in silently vanished from the gift page. The member's own OAuth
    guild list covers every server they are in, and intersecting it with the
    guilds Niko is in gives exactly the mutual servers a gift can be bought
    for.
    """
    user_id = _user_id()
    if user_id is None:
        return jsonify({"error": "Not authenticated"}), 401
    if _discord_bot is None:
        return jsonify({"error": "The Discord bot is not available."}), 503
    try:
        joined = member_guilds(session.get("access_token", ""))
    except Exception as exc:
        if getattr(exc, "status", 0) == 401:
            return jsonify({
                "error": "Your Discord session expired. Sign in again to load your servers.",
                "login_url": "/auth/login",
            }), 401
        return jsonify({"error": "Your servers could not be loaded right now."}), 503

    mutual_ids = {
        str(guild["id"]) for guild in joined if guild.get("id")
    } & {str(guild_id) for guild_id in bot_guild_ids()}

    async def collect():
        bot = _billing_bot()
        rows = []
        for guild_id in mutual_ids:
            guild = bot.get_guild(int(guild_id))
            if guild is None:
                continue
            sub = await billing.get_subscription(bot.cxn, guild.id)
            rows.append({
                "id": str(guild.id),
                "name": guild.name,
                "icon_url": str(guild.icon.url) if getattr(guild, "icon", None) else None,
                "member_count": int(getattr(guild, "member_count", 0) or 0),
                "premium": billing.subscription_view(sub),
            })
        rows.sort(key=lambda item: item["name"].casefold())
        return rows

    try:
        return jsonify({"guilds": run_on_bot_loop(collect())})
    except Exception:
        return jsonify({"error": "Your servers could not be loaded right now."}), 503


@app.route("/api/premium/guilds")
@require_auth
def api_premium_guilds():
    """Servers the member can upgrade, with their current premium state.

    Buying needs Manage Server, so this reads the same OAuth manage list the
    purchase route checks against; the gift page uses ``/gift-targets`` instead.
    """
    if _user_id() is None:
        return jsonify({"error": "Not authenticated"}), 401
    if _discord_bot is None:
        return jsonify({"error": "The Discord bot is not available."}), 503
    managed = managed_guild_ids()

    async def collect():
        bot = _billing_bot()
        rows = []
        for guild_id in managed:
            guild = _discord_bot.get_guild(int(guild_id))
            if guild is None:
                continue
            sub = await billing.get_subscription(bot.cxn, guild.id)
            rows.append({
                "id": str(guild.id),
                "name": guild.name,
                "icon_url": str(guild.icon.url) if getattr(guild, "icon", None) else None,
                "member_count": int(getattr(guild, "member_count", 0) or 0),
                "premium": billing.subscription_view(sub),
            })
        rows.sort(key=lambda item: (not (item["premium"] or {}).get("active"), item["name"].casefold()))
        return rows

    try:
        return jsonify({"guilds": run_on_bot_loop(collect())})
    except Exception:
        return jsonify({"error": "Your servers could not be loaded right now."}), 503


# ── Checkout ────────────────────────────────────────────────────────────────

async def _create_checkout(
    *,
    kind: str,
    guild_id: int,
    payer_id: int,
    pay_currency: str,
    network: str,
    months: int,
) -> dict:
    """Quote one OxaPay payment and record it before the payer sees an address.

    The amount is always the price of a whitelisted term (less the active sale,
    for a server's first term), never a value from the request body, so the
    browser cannot choose what it pays.
    """
    bot = _billing_bot()
    first_term = await billing.get_subscription(bot.cxn, guild_id) is None
    price = billing.quote(months, first_term=first_term)
    amount_cents = price["amount_cents"]
    # OxaPay rejects order ids over 50 characters, so the id is built to fit
    # rather than assembled by hand (the old form was 69 for a purchase).
    order_id = build_order_id("premium", kind, guild_id)
    guild = _discord_bot.get_guild(guild_id) if _discord_bot is not None else None
    label = "gift" if kind == billing.KIND_GIFT else "subscription"
    description = (
        f"Niko Premium {label} - {guild.name if guild else guild_id} - "
        f"{billing.price_label(amount_cents)}"
    )
    if price["months"] > 1:
        description += f" ({price['months']} months)"
    if price["discount_percent"]:
        description += f" ({price['discount_percent']}% {price['sale_label'] or 'sale'})"

    client = OxaPayClient(merchant_key())
    result = await client.create_white_label(
        amount=amount_cents / 100,
        currency=billing.PREMIUM_CURRENCY,
        pay_currency=pay_currency,
        network=network,
        lifetime=PAYMENT_LIFETIME_MINUTES,
        description=description,
        callback_url=f"{public_base_url()}/api/premium/webhook",
        order_id=order_id,
    )
    if not result.get("success"):
        raise RuntimeError(result.get("message", "OxaPay could not start the payment."))

    data = result.get("data") or {}
    await billing.record_payment(
        bot.cxn,
        order_id=order_id,
        track_id=result["trackId"],
        guild_id=guild_id,
        payer_id=payer_id,
        kind=kind,
        months=price["months"],
        amount_cents=amount_cents,
        currency=billing.PREMIUM_CURRENCY,
        pay_currency=pay_currency,
        address=data.get("address"),
        pay_amount=data.get("pay_amount"),
        qr_code=data.get("qr_code"),
        expires_at=data.get("expired_at"),
        list_cents=price["list_cents"],
        promo=price["sale_label"],
    )
    payload = _checkout_payload(result, order_id=order_id, price=price)
    payload["guild_id"] = str(guild_id)
    return payload


@app.route("/api/premium/checkout", methods=["POST"])
@require_auth
@require_csrf
def api_premium_checkout():
    """Start an upgrade for a server the member manages.

    Gifts do not come through here; ``/api/premium/gift/checkout`` owns that
    flow so the membership rule and term options cannot drift apart.
    """
    if not payment_configured():
        return jsonify({"error": "Payments are not configured yet."}), 503
    body = request.get_json(silent=True) or {}
    kind = str(body.get("kind") or billing.KIND_PURCHASE).strip().lower()
    if kind == billing.KIND_GIFT:
        return jsonify({"error": "Gifts are checked out from /billing/gift."}), 400
    if kind != billing.KIND_PURCHASE:
        return jsonify({"error": "Choose a valid premium purchase type."}), 400
    months = _offered_months(body.get("months", 1), SUBSCRIBE_MONTH_OPTIONS)
    if months is None:
        offered = ", ".join(str(option) for option in SUBSCRIBE_MONTH_OPTIONS)
        return jsonify({"error": f"Choose one of these subscription lengths: {offered} months."}), 400
    pay_currency = str(body.get("pay_currency") or "").upper()
    if not _crypto_valid(pay_currency):
        return jsonify({"error": "That cryptocurrency is not available."}), 400
    raw_guild = str(body.get("guild_id") or "").strip()
    if not raw_guild.isdigit():
        return jsonify({"error": "Choose a server first."}), 400
    guild_id = int(raw_guild)
    if _discord_bot is None or _discord_bot.get_guild(guild_id) is None:
        return jsonify({"error": "Niko is not in that server."}), 404

    user_id = _user_id()
    if user_id is None:
        return jsonify({"error": "Not authenticated"}), 401
    if raw_guild not in managed_guild_ids():
        return jsonify({"error": "You need Manage Server access to upgrade that server."}), 403

    # Every white-label payment needs a chain, and the payer picks it: the same
    # coin on the wrong chain is unrecoverable.
    network = resolve_network(pay_currency, body.get("network"))
    if network is None:
        return jsonify({"error": "That payment network is not available for this coin."}), 400

    try:
        payload = run_on_bot_loop(_create_checkout(
            kind=billing.KIND_PURCHASE,
            guild_id=guild_id,
            payer_id=user_id,
            pay_currency=pay_currency,
            network=network,
            months=months,
        ))
    except Exception as error:
        return jsonify({"error": f"Could not start the payment: {error}"}), 503
    return jsonify(payload)


@app.route("/api/premium/gift/checkout", methods=["POST"])
@require_auth
@require_csrf
def api_premium_gift_checkout():
    """Buy premium for a server the payer belongs to.

    Gifting needs membership rather than Manage Server, and the term is one of
    ``GIFT_MONTH_OPTIONS`` — both rules live here and nowhere else.
    """
    if not payment_configured():
        return jsonify({"error": "Payments are not configured yet."}), 503
    body = request.get_json(silent=True) or {}
    months = _offered_months(body.get("months", 1), GIFT_MONTH_OPTIONS)
    if months is None:
        offered = ", ".join(str(month) for month in GIFT_MONTH_OPTIONS)
        return jsonify({"error": f"Choose one of these gift lengths: {offered} months."}), 400
    pay_currency = str(body.get("pay_currency") or "").upper()
    if not _crypto_valid(pay_currency):
        return jsonify({"error": "That cryptocurrency is not available."}), 400
    raw_guild = str(body.get("guild_id") or "").strip()
    if not raw_guild.isdigit():
        return jsonify({"error": "Choose a server first."}), 400
    guild_id = int(raw_guild)
    if _discord_bot is None or _discord_bot.get_guild(guild_id) is None:
        return jsonify({"error": "Niko is not in that server."}), 404

    user_id = _user_id()
    if user_id is None:
        return jsonify({"error": "Not authenticated"}), 401
    if not _is_member(guild_id, user_id):
        return jsonify({"error": "You have to be a member of that server to gift it premium."}), 403

    network = resolve_network(pay_currency, body.get("network"))
    if network is None:
        return jsonify({"error": "That payment network is not available for this coin."}), 400

    try:
        payload = run_on_bot_loop(_create_checkout(
            kind=billing.KIND_GIFT,
            guild_id=guild_id,
            payer_id=user_id,
            pay_currency=pay_currency,
            network=network,
            months=months,
        ))
    except Exception as error:
        return jsonify({"error": f"Could not start the payment: {error}"}), 503
    payload["status_url"] = f"/api/premium/gift/orders/{payload['order_id']}"
    return jsonify(payload)


@app.route("/api/premium/gift/orders/<order_id>")
@require_auth
def api_premium_gift_order(order_id):
    """Poll a gift: its payment state and the recipient's resulting term."""
    try:
        bot = _billing_bot()
        payment = run_on_bot_loop(billing.get_payment(bot.cxn, order_id=order_id))
        if payment is None or payment.get("kind") != billing.KIND_GIFT:
            return jsonify({"error": "Gift not found."}), 404
        if int(payment["payer_id"]) != (_user_id() or 0):
            return jsonify({"error": "Gift not found."}), 404
        subscription = run_on_bot_loop(
            billing.get_subscription(bot.cxn, int(payment["guild_id"]))
        )
    except Exception:
        return jsonify({"error": "Gift status is temporarily unavailable."}), 503

    return jsonify({
        "order_id": payment["order_id"],
        "track_id": payment.get("track_id"),
        "status": payment.get("status"),
        "paid": str(payment.get("status", "")).lower() in billing.PAID_STATUSES,
        "months": int(payment.get("months") or 1),
        "guild_id": str(payment.get("guild_id")),
        "amount_cents": payment.get("amount_cents"),
        "amount_label": billing.price_label(int(payment.get("amount_cents") or 0)),
        "address": payment.get("address"),
        "pay_amount": payment.get("pay_amount"),
        "pay_currency": payment.get("pay_currency"),
        "qr_code": payment.get("qr_code"),
        "expires_at": payment.get("expires_at"),
        "subscription": billing.subscription_view(subscription),
    })


@app.route("/api/premium/orders/<order_id>")
@require_auth
def api_premium_order(order_id):
    """Poll one checkout: payment status plus the guild's current term."""
    try:
        bot = _billing_bot()
        payment = run_on_bot_loop(billing.get_payment(bot.cxn, order_id=order_id))
        if payment is None:
            return jsonify({"error": "Payment not found."}), 404
        if int(payment["payer_id"]) != (_user_id() or 0) and _current_staff_role() != "owner":
            return jsonify({"error": "Payment not found."}), 404
        subscription = run_on_bot_loop(
            billing.get_subscription(bot.cxn, int(payment["guild_id"]))
        )
    except Exception:
        return jsonify({"error": "Payment status is temporarily unavailable."}), 503

    paid = str(payment.get("status", "")).lower() in billing.PAID_STATUSES
    return jsonify({
        "order_id": payment["order_id"],
        "track_id": payment.get("track_id"),
        "status": payment.get("status"),
        "paid": paid,
        "kind": payment.get("kind"),
        "amount_cents": payment.get("amount_cents"),
        "amount_label": billing.price_label(int(payment.get("amount_cents") or 0)),
        "address": payment.get("address"),
        "pay_amount": payment.get("pay_amount"),
        "pay_currency": payment.get("pay_currency"),
        "qr_code": payment.get("qr_code"),
        "expires_at": payment.get("expires_at"),
        "guild_id": str(payment.get("guild_id")),
        "subscription": billing.subscription_view(subscription),
    })


@app.route("/api/premium/guild/<guild_id>")
@require_auth
@require_guild_access
def api_premium_guild(guild_id):
    try:
        bot = _billing_bot()
        row = run_on_bot_loop(billing.get_subscription(bot.cxn, int(guild_id)))
    except Exception:
        return jsonify({"error": "Premium status is temporarily unavailable."}), 503
    return jsonify({
        "premium": billing.subscription_view(row),
        "perks": billing.PERKS,
        "price_cents": billing.PREMIUM_PRICE_CENTS,
        "price_label": billing.price_label(),
        "payment_configured": payment_configured(),
    })


# ── Payment confirmation ────────────────────────────────────────────────────

async def _confirm_payment(track_id: str):
    """Apply a paid checkout exactly once and notify the people involved."""
    from cogs.premium.cog import notify_purchase

    bot = _billing_bot()
    payment, newly_paid = await billing.confirm_payment(bot.cxn, track_id)
    if payment is None:
        return payment, False
    if not newly_paid and not payment.get("grant_pending"):
        return payment, False
    # The months are granted under the same per-track lock that marks the row
    # paid. A crash or a database error between the two leaves
    # ``grant_pending`` set, and the provider's next retry grants them instead
    # of returning an unpaid nothing.
    async with billing.confirm_lock(track_id):
        payment = await billing.get_payment(bot.cxn, track_id=track_id) or payment
        if not payment.get("grant_pending"):
            return payment, False
        guild_id = int(payment["guild_id"])
        guild = bot.get_guild(guild_id)
        subscription = await billing.activate_subscription(
            bot.cxn,
            guild_id=guild_id,
            months=int(payment.get("months") or 1),
            source=payment.get("kind") or billing.KIND_PURCHASE,
            payer_id=int(payment["payer_id"]),
            gifted_by=int(payment["payer_id"]) if payment.get("kind") == billing.KIND_GIFT else None,
            owner_id=int(getattr(guild, "owner_id", 0) or 0) or None,
        )
        await billing.mark_grant_done(bot.cxn, track_id)
    await notify_purchase(
        bot,
        guild_id=guild_id,
        payer_id=int(payment["payer_id"]),
        kind=payment.get("kind") or billing.KIND_PURCHASE,
        months=int(payment.get("months") or 1),
        expires_at=subscription.get("expires_at"),
        amount_cents=int(payment.get("amount_cents") or billing.PREMIUM_PRICE_CENTS),
    )
    logging.success(
        "Billing",
        f"Premium {payment.get('kind')} confirmed for guild {guild_id} "
        f"({payment.get('order_id')})",
    )
    return payment, True


@app.route("/api/premium/webhook", methods=["POST"])
def api_premium_webhook():
    """OxaPay white-label callback, signed with the merchant API key."""
    raw_body = request.get_data()
    signature = (
        request.headers.get("HMAC")
        or request.headers.get("Hmac")
        or request.headers.get("X-HMAC")
    )
    key = merchant_key()
    if not key or not signature:
        return Response("invalid", status=401, mimetype="text/plain")
    expected = hmac.new(key.encode("utf-8"), raw_body, hashlib.sha512).hexdigest()
    if not hmac.compare_digest(signature.strip(), expected):
        return Response("invalid", status=401, mimetype="text/plain")
    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return Response("invalid", status=400, mimetype="text/plain")

    status = str(payload.get("status", "")).lower()
    track_id = str(payload.get("track_id") or payload.get("trackId") or "")
    if not track_id:
        return Response("ok", status=200, mimetype="text/plain")
    try:
        if status == "paid":
            run_on_bot_loop(_confirm_payment(track_id))
        else:
            run_on_bot_loop(billing.update_payment_status(
                _billing_bot().cxn, track_id, str(payload.get("status") or "Waiting")
            ))
    except Exception as error:
        logging.warning("Billing", f"OxaPay callback for {track_id} failed: {error}")
        return Response("retry", status=503, mimetype="text/plain")
    return Response("ok", status=200, mimetype="text/plain")


# ── Owner billing tab ───────────────────────────────────────────────────────

def _require_owner():
    if _current_staff_role() != "owner":
        return jsonify({"error": "Billing is restricted to the bot owner."}), 403
    return None


def _guild_label(guild_id) -> str | None:
    guild = _discord_bot.get_guild(int(guild_id)) if _discord_bot is not None else None
    return guild.name if guild else None


@app.route("/api/staff/billing")
@require_auth
def api_staff_billing():
    error = _require_owner()
    if error:
        return error
    try:
        bot = _billing_bot()
        payments = run_on_bot_loop(billing.recent_payments(bot.cxn, limit=60))
        subscriptions = run_on_bot_loop(billing.list_subscriptions(bot.cxn, limit=100))
        totals = run_on_bot_loop(billing.billing_totals(bot.cxn))
    except Exception:
        return jsonify({"error": "Billing data is temporarily unavailable."}), 503

    for payment in payments:
        payment["guild_name"] = _guild_label(payment.get("guild_id"))
        payment["amount_label"] = billing.price_label(int(payment.get("amount_cents") or 0))
        payment["list_label"] = billing.price_label(
            int(payment.get("list_cents") or payment.get("amount_cents") or 0)
        )
        user = _discord_bot.get_user(int(payment["payer_id"])) if _discord_bot else None
        payment["payer_name"] = (
            getattr(user, "global_name", None) or getattr(user, "name", None) if user else None
        )
        payment["paid"] = str(payment.get("status", "")).lower() in billing.PAID_STATUSES

    views = []
    for row in subscriptions:
        view = billing.subscription_view(row) or {}
        view["owner_id"] = str(row["owner_id"]) if row.get("owner_id") else None
        view["guild_name"] = _guild_label(row.get("guild_id"))
        views.append(view)

    return jsonify({
        "payments": payments,
        "subscriptions": views,
        "totals": {
            **totals,
            "paid_label": billing.price_label(int(totals.get("paid_cents") or 0)),
            "active_count": sum(1 for view in views if view.get("active")),
            "expiring_soon": sum(
                1 for view in views if view.get("active") and int(view.get("days_remaining") or 0) <= billing.PREMIUM_REMINDER_DAYS
            ),
        },
        "gateway": {
            "configured": payment_configured(),
            "model": "fal-ai/imageutils/nsfw",
        },
    })


@app.route("/api/staff/billing/payments/<order_id>/resolve", methods=["POST"])
@require_auth
@require_csrf
def api_staff_resolve_payment(order_id):
    error = _require_owner()
    if error:
        return error
    body = request.get_json(silent=True) or {}
    # Three different jobs share this endpoint:
    #   no status      — save the note and leave the decision alone
    #   open/resolved  — flag it for follow-up, or close it
    #   clear          — undo whichever decision is on record
    raw_status = body.get("status")
    status = None if raw_status is None else str(raw_status).strip().lower()
    if status is not None and status not in {"open", "resolved", "clear"}:
        return jsonify({"error": "Choose open, resolved, or clear."}), 400
    note = str(body.get("note") or "").strip()[:1000]
    try:
        bot = _billing_bot()
        payment = run_on_bot_loop(billing.get_payment(bot.cxn, order_id=order_id))
        if payment is None:
            return jsonify({"error": "Payment not found."}), 404
        if status is None:
            run_on_bot_loop(billing.save_payment_note(bot.cxn, order_id=order_id, note=note))
        else:
            run_on_bot_loop(billing.resolve_payment(
                bot.cxn,
                order_id=order_id,
                status=None if status == "clear" else status,
                note=note,
                staff_id=_user_id(),
            ))
    except Exception:
        return jsonify({"error": "The billing note could not be saved."}), 503
    logging.info("Billing", f"{order_id} billing decision set to {status or 'unchanged'} by {_user_id()}")
    return jsonify({
        "ok": True,
        "issue_status": None if status == "clear" else status,
        "issue_note": note,
    })


@app.route("/api/staff/billing/subscriptions/<guild_id>", methods=["POST"])
@require_auth
@require_csrf
def api_staff_subscription(guild_id):
    error = _require_owner()
    if error:
        return error
    if not str(guild_id).isdigit():
        return jsonify({"error": "Invalid guild ID."}), 400
    body = request.get_json(silent=True) or {}
    action = str(body.get("action") or "grant").strip().lower()
    try:
        bot = _billing_bot()
        if action == "cancel":
            run_on_bot_loop(billing.set_subscription_status(bot.cxn, int(guild_id), billing.STATUS_CANCELLED))
            row = run_on_bot_loop(billing.get_subscription(bot.cxn, int(guild_id)))
        elif action in {"grant", "extend"}:
            try:
                months = max(1, min(MAX_STAFF_GRANT_MONTHS, int(body.get("months") or 1)))
            except (TypeError, ValueError):
                return jsonify({"error": "Months must be a number."}), 400
            guild = _discord_bot.get_guild(int(guild_id))
            row = run_on_bot_loop(billing.activate_subscription(
                bot.cxn,
                guild_id=int(guild_id),
                months=months,
                source=billing.KIND_STAFF,
                owner_id=int(getattr(guild, "owner_id", 0) or 0) or None,
            ))
        else:
            return jsonify({"error": "Choose grant or cancel."}), 400
    except Exception:
        return jsonify({"error": "The subscription could not be changed."}), 503
    logging.info("Billing", f"Staff {_user_id()} set {guild_id} to {action}")
    return jsonify({"ok": True, "premium": billing.subscription_view(row)})
