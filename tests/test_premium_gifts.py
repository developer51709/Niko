"""Gift links are server-free at purchase and claim once onto a chosen server."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from database.documents import MongoDocuments  # noqa: E402
from mongo_fake import Collection  # noqa: E402
from utils import premium  # noqa: E402
from webapp.routes import premium_routes  # noqa: E402


class FakePool:
    db_type = "mongodb"

    def __init__(self):
        self.collections = {}

    def documents(self, name):
        return MongoDocuments(name, self.collections.setdefault(name, Collection()))


def _response(view, *args):
    result = view(*args)
    if isinstance(result, tuple):
        return result[1], result[0].get_json()
    return result.status_code, result.get_json()


def _wallet(bot):
    return SimpleNamespace(cxn=bot.cxn, documents=bot.cxn.documents)


def _bot(pool, *, member=True, guild_id=42, guild_name="Gifted server"):
    guild = SimpleNamespace(
        id=guild_id,
        name=guild_name,
        owner_id=99,
        icon=None,
        member_count=10,
        get_member=lambda uid: SimpleNamespace(id=uid) if member else None,
        fetch_member=lambda uid: (_ for _ in ()).throw(LookupError("no member")),
    )
    return SimpleNamespace(
        cxn=pool,
        guilds=[guild],
        get_guild=lambda gid: guild if int(gid) == guild_id else None,
        get_user=lambda uid: SimpleNamespace(id=uid, display_name="Gifter"),
        get_cog=lambda name: None,
        _dm=None,
    )


def _prepare(monkeypatch, pool, *, member=True, role="owner"):
    bot = _bot(pool, member=member)
    monkeypatch.setattr(premium_routes, "_discord_bot", bot)
    monkeypatch.setattr(premium_routes, "_billing_bot", lambda: bot)
    monkeypatch.setattr(premium_routes, "_current_staff_role", lambda: role)
    monkeypatch.setattr(
        premium_routes, "run_on_bot_loop", lambda awaitable, timeout=8: asyncio.run(awaitable)
    )
    return bot


def _claim(gift_id, *, guild_id="42", user_id="7"):
    from flask import session

    with premium_routes.app.test_request_context(json={"guild_id": guild_id}):
        session["user"] = {"id": user_id, "username": "Winner"}
        return _response(premium_routes.api_premium_claim_gift.__wrapped__.__wrapped__, gift_id)


def test_gift_url_uses_the_gift_subdomain(monkeypatch):
    monkeypatch.setenv("PUBLIC_URL", "https://nikobot.cc")
    monkeypatch.delenv("GIFT_ORIGIN", raising=False)
    monkeypatch.delenv("GIFT_SUBDOMAIN", raising=False)
    assert premium.gift_origin() == "https://gift.nikobot.cc"
    assert premium.gift_url("abc123") == "https://gift.nikobot.cc/claim/abc123"


def test_paid_gift_creates_one_link_and_no_guild_subscription(monkeypatch):
    from cogs.premium import cog

    pool = FakePool()
    bot = _prepare(monkeypatch, pool)
    captured = {}

    async def notify_gift_purchase(_bot, **kwargs):
        captured.update(kwargs)

    monkeypatch.setattr(cog, "notify_gift_purchase", notify_gift_purchase)

    async def run():
        await premium.record_payment(
            pool,
            order_id="premium_gift_gift-order",
            track_id="track-gift",
            guild_id=0,
            payer_id=7,
            kind=premium.KIND_GIFT,
            months=3,
            amount_cents=premium.term_price_cents(3),
            currency="USD",
            pay_currency="USDT",
        )
        first = await premium_routes._confirm_payment("track-gift")
        second = await premium_routes._confirm_payment("track-gift")
        return first, second

    (first_payment, first_paid), (_, second_paid) = asyncio.run(run())
    assert first_paid is True
    assert second_paid is False
    assert captured["gift_url"].startswith("https://gift.")
    gift = pool.collections["premium_gifts"].documents
    assert len(gift) == 1
    only = next(iter(gift.values()))
    assert only["status"] == premium.GIFT_STATUS_AVAILABLE
    assert only["guild_id"] is None
    assert only["order_id"] == first_payment["order_id"]
    assert not pool.collections.get("premium_subscriptions", Collection()).documents


def test_claiming_a_gift_applies_premium_once_to_a_member_server(monkeypatch):
    pool = FakePool()
    _prepare(monkeypatch, pool)
    gift = asyncio.run(
        premium.create_gift(
            pool,
            months=3,
            source=premium.GIFT_SOURCE_STAFF,
            created_by=1,
            created_by_name="Owner",
            label="Christmas giveaway",
        )
    )

    status, body = _claim(gift["gift_id"])
    assert status == 200
    assert body["ok"] is True
    assert body["guild_id"] == "42"
    assert body["gift"]["status"] == "claimed"
    assert body["premium"]["active"] is True
    assert body["premium"]["source"] == premium.KIND_GIFT
    assert body["premium"]["gifted_by_name"] == "Owner"

    status, body = _claim(gift["gift_id"], user_id="8")
    assert status == 409
    assert "already been claimed" in body["error"].lower()
    assert len(pool.collections["premium_subscriptions"].documents) == 1


def test_a_public_read_does_not_reissue_the_session_cookie():
    """A read-only response must not race the CSRF token out of the cookie.

    The gift page loads a public gift GET beside the auth check. A permanent
    session used to be re-saved on every response, so the slower GET copied the
    session from before /auth/status stored its CSRF token and overwrote the
    newer cookie in the browser. Claim then answered 403 "Invalid request token".
    """
    client = premium_routes.app.test_client()
    with client.session_transaction() as session:
        session["user"] = {"id": "7", "username": "Winner"}
        session["csrf_token"] = "csrf-token"
        session.permanent = True

    client.get("/api/premium/plans")  # settles the once-a-day expiry refresh
    response = client.get("/api/premium/plans")

    assert response.status_code == 200
    assert not response.headers.getlist("Set-Cookie")


def test_claiming_needs_server_membership(monkeypatch):
    pool = FakePool()
    _prepare(monkeypatch, pool, member=False)
    gift = asyncio.run(premium.create_gift(pool, months=1))

    status, body = _claim(gift["gift_id"])
    assert status == 403
    assert "member" in body["error"].lower()
    still = asyncio.run(premium.get_gift(pool, gift["gift_id"]))
    assert still["status"] == premium.GIFT_STATUS_AVAILABLE
    assert not pool.collections.get("premium_subscriptions")


def test_owner_creates_and_revokes_giveaway_links_only_as_owner(monkeypatch):
    from flask import session

    pool = FakePool()
    _prepare(monkeypatch, pool, role="owner")

    with premium_routes.app.test_request_context(
        json={"months": 3, "label": "Christmas giveaway"}
    ):
        session["user"] = {"id": "1", "username": "Owner"}
        status, body = _response(
            premium_routes.api_staff_create_gift.__wrapped__.__wrapped__
        )
    assert status == 200
    created = body["gift"]
    assert created["available"] is True
    assert created["label"] == "Christmas giveaway"
    assert created["url"].startswith("https://gift.")
    assert "/claim/" in created["url"]

    monkeypatch.setattr(premium_routes, "_current_staff_role", lambda: "admin")
    with premium_routes.app.test_request_context(json={"months": 1}):
        session["user"] = {"id": "2", "username": "Admin"}
        status, _ = _response(
            premium_routes.api_staff_create_gift.__wrapped__.__wrapped__
        )
    assert status == 403

    monkeypatch.setattr(premium_routes, "_current_staff_role", lambda: "owner")
    with premium_routes.app.test_request_context():
        session["user"] = {"id": "1", "username": "Owner"}
        status, body = _response(
            premium_routes.api_staff_revoke_gift.__wrapped__.__wrapped__,
            created["id"],
        )
    assert status == 200
    assert body["gift"]["status"] == "revoked"
    assert body["gift"]["available"] is False
