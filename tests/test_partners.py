"""Invite-only partners: slugs, links, ads, discounts, priority tickets, and portal API."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from database.documents import MongoDocuments  # noqa: E402
from mongo_fake import Collection  # noqa: E402
from utils import partners, premium  # noqa: E402
from webapp.routes import partner_routes, premium_routes  # noqa: E402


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


def _bot(pool, guild_id=42, guild_name="Partner Hub", owner_id=99):
    guild = SimpleNamespace(
        id=guild_id,
        name=guild_name,
        owner_id=owner_id,
        icon=None,
        get_member=lambda uid: None,
    )
    return SimpleNamespace(
        cxn=pool,
        guilds=[guild],
        get_guild=lambda gid: guild if int(gid) == guild_id else None,
        get_user=lambda uid: None,
    )


def _prepare_routes(monkeypatch, pool, *, role=None):
    bot = _bot(pool)
    monkeypatch.setattr(partner_routes, "_discord_bot", bot)
    monkeypatch.setattr(partner_routes, "_current_staff_role", lambda: role)
    monkeypatch.setattr(partner_routes, "_is_owner", lambda: role == "owner")
    monkeypatch.setattr(partner_routes, "_identity", lambda uid: {})
    monkeypatch.setattr(
        partner_routes, "run_on_bot_loop", lambda awaitable, timeout=8: asyncio.run(awaitable)
    )
    monkeypatch.setattr(partner_routes, "_publish", lambda row: (True, None))
    return bot


class FakeInvite:
    def __init__(self, guild, channel, code):
        self.guild = guild
        self.channel = channel
        self.code = code
        self.url = f"https://discord.gg/{code}"
        self.expires_at = None


class FakePartnerChannel:
    def __init__(self, guild, channel_id, name, position=0):
        self.guild = guild
        self.id = channel_id
        self.name = name
        self.position = position

    def permissions_for(self, member):
        return SimpleNamespace(create_instant_invite=True)

    async def create_invite(self, **kwargs):
        return await self.guild.create_invite(self)


class FakePartnerGuild:
    def __init__(self, guild_id=42, name="Partner Hub", owner_id=99):
        self.id = guild_id
        self.name = name
        self.owner_id = owner_id
        self.icon = None
        self.me = SimpleNamespace(guild_permissions=SimpleNamespace(create_instant_invite=True))
        self.invites = {}
        self.invite_counter = 0
        self.text_channels = []
        self.channel = self.add_channel(900, "invites")

    def add_channel(self, channel_id, name, position=0):
        channel = FakePartnerChannel(self, channel_id, name, position)
        self.text_channels.append(channel)
        return channel

    async def create_invite(self, channel):
        self.invite_counter += 1
        invite = FakeInvite(self, channel, f"cozy{self.invite_counter}")
        self.invites[invite.url] = invite
        return invite

    def get_channel(self, channel_id):
        channel_id = int(channel_id)
        for channel in self.text_channels:
            if channel.id == channel_id:
                return channel
        return None

    def get_member(self, user_id):
        return None


class FakeSupportPartial:
    def __init__(self, message):
        self.message = message
        self.deleted = False

    async def delete(self):
        self.deleted = True


class FakeSupportMessage:
    def __init__(self):
        self.id = 555
        self.view = None

    async def edit(self, *, view):
        self.view = view


class FakeSupportChannel:
    id = 444

    def __init__(self):
        self.sent = []
        self.message = None
        self.partial = None

    async def send(self, *, view):
        self.sent.append(view)
        self.message = FakeSupportMessage()
        self.message.view = view
        return self.message

    async def fetch_message(self, message_id):
        assert message_id == 555
        return self.message

    def get_partial_message(self, message_id):
        assert message_id == 555
        self.partial = FakeSupportPartial(self.message)
        return self.partial


def _invite_bot(pool, guild, support_channel=None):
    async def fetch_invite(url):
        invite = guild.invites.get(str(url))
        if invite is None:
            raise ValueError("Unknown invite")
        return invite

    def get_channel(channel_id):
        if support_channel is not None and int(channel_id) == support_channel.id:
            return support_channel
        return None

    return SimpleNamespace(
        cxn=pool,
        guilds=[guild],
        get_guild=lambda gid: guild if int(gid) == guild.id else None,
        get_channel=get_channel,
        fetch_invite=fetch_invite,
        get_user=lambda uid: None,
    )


def _session_user(user_id="99"):
    from flask import session

    session["user"] = {"id": user_id, "username": "Partner"}


def test_partner_slug_validation_and_url(monkeypatch):
    monkeypatch.setenv("PUBLIC_URL", "https://nikobot.cc")
    monkeypatch.delenv("PARTNER_ORIGIN", raising=False)
    monkeypatch.delenv("PARTNER_SUBDOMAIN", raising=False)
    assert partners.validate_slug("Cozy-Hub") == "cozy-hub"
    assert partners.partner_url("cozy-hub") == "https://partner.nikobot.cc/cozy-hub"
    for bad in ("a", "-bad", "bad-", "has_underscore", "has space", "x" * 33, ""):
        try:
            partners.validate_slug(bad)
        except ValueError:
            continue
        raise AssertionError(f"slug should be rejected: {bad!r}")


def test_partner_ad_copy_does_not_require_or_show_custom_link(monkeypatch):
    monkeypatch.setenv("PUBLIC_URL", "https://nikobot.cc")
    link = partners.partner_url("cozy-hub")
    assert partners.validate_ad_message("Come use Niko with us", "cozy-hub") == "Come use Niko with us"
    cleaned = partners.validate_ad_message(f"Come use Niko with us: {link}", "cozy-hub")
    assert cleaned == "Come use Niko with us"
    assert link not in cleaned
    for bad, message in (
        ("", "Write an ad"),
        (link, "Write an ad"),
        ("x" * (partners.MAX_AD_MESSAGE_LENGTH + 1), "characters or fewer"),
    ):
        try:
            partners.validate_ad_message(bad, "cozy-hub")
        except ValueError as error:
            assert message in str(error)
            continue
        raise AssertionError("invalid ad copy should be rejected")


def test_create_partner_issues_default_benefits_and_permanent_link(monkeypatch):
    monkeypatch.setenv("PUBLIC_URL", "https://nikobot.cc")
    pool = FakePool()

    async def run():
        row = await partners.create_partner(
            pool,
            guild_id=42,
            guild_name="Cozy Hub",
            guild_icon_url=None,
            owner_id=99,
            owner_name="Owner",
            slug="cozy-hub",
            created_by=1,
        )
        assert row["slug"] == "cozy-hub"
        assert row["status"] == "active"
        assert row["premium_discount_percent"] == 25
        assert row["priority_support"] == 1
        assert "https://partner.nikobot.cc/cozy-hub" not in row["ad_message"]
        assert await partners.discount_for_guild(pool, 42) == 25
        assert (await partners.partner_for_ticket(pool, 42, 1))["slug"] == "cozy-hub"
        assert (await partners.partner_for_ticket(pool, 7, 99))["slug"] == "cozy-hub"
        assert await partners.partner_for_ticket(pool, 7, 8) is None

        # Duplicate guild or slug is refused.
        for kwargs in (
            {"guild_id": 42, "slug": "other"},
            {"guild_id": 43, "slug": "cozy-hub"},
        ):
            try:
                await partners.create_partner(
                    pool,
                    guild_name="X",
                    guild_icon_url=None,
                    owner_id=1,
                    **kwargs,
                )
            except ValueError:
                continue
            raise AssertionError("duplicate partner should be rejected")

        updated = await partners.update_partner_ad(pool, 42, "Updated ad")
        assert updated["ad_message"] == "Updated ad"
        revoked = await partners.update_partner(pool, 42, status="revoked")
        assert revoked["status"] == "revoked"
        assert await partners.discount_for_guild(pool, 42) == 0
        assert await partners.get_partner_by_slug(pool, "cozy-hub") is None
        await partners.update_partner(pool, 42, status="active")
        assert (await partners.get_partner_by_slug(pool, "cozy-hub"))["guild_id"] == 42

    asyncio.run(run())


def test_partner_ad_card_carries_message_invite_and_one_partner_button(monkeypatch):
    monkeypatch.setenv("PUBLIC_URL", "https://nikobot.cc")
    link = partners.partner_url("cozy-hub")
    invite = "https://discord.gg/cozyhub"
    row = {
        "guild_id": 42,
        "slug": "cozy-hub",
        "guild_name": "Cozy Hub",
        "ad_message": f"Cozy Hub loves Niko! {link}",
        "invite_url": invite,
    }
    view = partners.partner_ad_view(row)
    texts = [child.content for child in view.walk_children() if isinstance(child, discord.ui.TextDisplay)]
    joined = "\n".join(texts)
    assert "Cozy Hub loves Niko!" in joined
    assert "Official Niko partner" in joined
    assert invite in joined
    assert link not in joined
    buttons = [child for child in view.walk_children() if isinstance(child, discord.ui.Button)]
    assert [button.label for button in buttons] == ["Add Niko", "Partner page"]
    assert buttons[1].url == link


def test_publish_partner_ad_creates_invite_posts_edits_and_removes(monkeypatch):
    import cogs.staff.support_server as support_server

    pool = FakePool()
    row = asyncio.run(partners.create_partner(
        pool,
        guild_id=42,
        guild_name="Cozy Hub",
        guild_icon_url=None,
        owner_id=99,
        slug="cozy-hub",
    ))
    guild = FakePartnerGuild()
    channel = FakeSupportChannel()
    bot = _invite_bot(pool, guild, channel)
    monkeypatch.setattr(
        support_server,
        "get_support_ids",
        AsyncMock(return_value={"roles": {}, "channels": {"partners": 444}}),
    )

    async def run():
        await partners.publish_partner_ad(bot, row)
        assert len(channel.sent) == 1
        stored = await partners.get_partner_by_guild(pool, 42)
        assert stored["support_channel_id"] == 444
        assert stored["support_message_id"] == 555
        assert stored["ad_message"] == row["ad_message"]
        assert stored["invite_url"] == "https://discord.gg/cozy1"
        assert stored["invite_code"] == "cozy1"
        assert stored["invite_channel_id"] == 900
        assert stored["ad_format_version"] == partners.PARTNER_AD_FORMAT_VERSION
        text = "\n".join(
            child.content
            for child in channel.message.view.walk_children()
            if isinstance(child, discord.ui.TextDisplay)
        )
        assert stored["invite_url"] in text
        assert partners.partner_url("cozy-hub") not in text

        row["ad_message"] = f"New ad: {partners.partner_url('cozy-hub')}"
        edited = await partners.publish_partner_ad(bot, row)
        assert len(channel.sent) == 1
        assert channel.message.view is not None
        assert edited["support_message_id"] == 555
        assert edited["ad_message"] == "New ad"
        edited_text = "\n".join(
            child.content
            for child in channel.message.view.walk_children()
            if isinstance(child, discord.ui.TextDisplay)
        )
        assert "New ad" in edited_text
        assert "https://discord.gg/cozy1" in edited_text
        assert partners.partner_url("cozy-hub") not in edited_text

        revoked = await partners.update_partner(pool, 42, status="revoked")
        await partners.publish_partner_ad(bot, revoked)
        assert channel.partial.deleted is True
        assert revoked["support_message_id"] is None

    asyncio.run(run())


def test_partner_invite_events_replace_deleted_invites_and_channels(monkeypatch):
    import cogs.staff.support_server as support_server
    from cogs.staff.partner_invites import PartnerInviteCog

    pool = FakePool()
    row = asyncio.run(partners.create_partner(
        pool,
        guild_id=42,
        guild_name="Cozy Hub",
        guild_icon_url=None,
        owner_id=99,
        slug="cozy-hub",
    ))
    guild = FakePartnerGuild()
    support_channel = FakeSupportChannel()
    bot = _invite_bot(pool, guild, support_channel)
    monkeypatch.setattr(
        support_server,
        "get_support_ids",
        AsyncMock(return_value={"roles": {}, "channels": {"partners": 444}}),
    )

    def ad_text():
        return "\n".join(
            child.content
            for child in support_channel.message.view.walk_children()
            if isinstance(child, discord.ui.TextDisplay)
        )

    async def run():
        await partners.publish_partner_ad(bot, row)
        stored = await partners.get_partner_by_guild(pool, 42)
        first_url = stored["invite_url"]
        first_code = stored["invite_code"]
        assert first_url == "https://discord.gg/cozy1"
        assert first_url in ad_text()

        cog = PartnerInviteCog(bot)
        guild.invites.pop(first_url)
        await cog.on_invite_delete(SimpleNamespace(code=first_code, url=first_url, guild=guild))

        stored = await partners.get_partner_by_guild(pool, 42)
        assert stored["invite_url"] == "https://discord.gg/cozy2"
        assert stored["invite_code"] == "cozy2"
        assert stored["invite_url"] in ad_text()
        assert first_url not in ad_text()

        old_channel_id = stored["invite_channel_id"]
        old_channel = guild.get_channel(old_channel_id)
        current_url = stored["invite_url"]
        replacement = guild.add_channel(901, "general", position=1)
        guild.text_channels.remove(old_channel)
        guild.invites.pop(current_url)
        await cog.on_guild_channel_delete(SimpleNamespace(id=old_channel_id, guild=guild))

        stored = await partners.get_partner_by_guild(pool, 42)
        assert stored["invite_channel_id"] == replacement.id
        assert stored["invite_url"] == "https://discord.gg/cozy3"
        assert stored["invite_url"] in ad_text()
        assert current_url not in ad_text()

    asyncio.run(run())


def test_partner_discount_applies_to_every_term_and_never_stacks(monkeypatch):
    monkeypatch.delenv(premium.SALE_ENV_VAR, raising=False)
    first = premium.quote(1, partner_percent=25)
    renewal = premium.quote(1, first_term=False, partner_percent=25)
    assert first["amount_cents"] == 1125
    assert first["discount_percent"] == 25
    assert first["partner_discount"] is True
    assert first["sale_label"] == "Partner discount"
    assert renewal["amount_cents"] == 1125

    # A smaller sale does not reduce the partner price further.
    monkeypatch.setenv(premium.SALE_ENV_VAR, '{"percent": 20, "label": "Sale"}')
    sale_vs_partner = premium.quote(6, first_term=True, partner_percent=25)
    assert sale_vs_partner["amount_cents"] == 5400
    assert sale_vs_partner["partner_discount"] is True

    # A bigger first-term sale wins, and a renewal falls back to the partner discount.
    monkeypatch.setenv(premium.SALE_ENV_VAR, '{"percent": 30, "label": "Big sale"}')
    sale_wins = premium.quote(6, first_term=True, partner_percent=25)
    assert sale_wins["amount_cents"] == 5040
    assert sale_wins["partner_discount"] is False
    assert sale_wins["sale_label"] == "Big sale"
    renewal_under_sale = premium.quote(6, first_term=False, partner_percent=25)
    assert renewal_under_sale["amount_cents"] == 5400
    assert renewal_under_sale["partner_discount"] is True


def test_checkout_charges_the_partner_discount(monkeypatch):
    import uuid

    monkeypatch.delenv(premium.SALE_ENV_VAR, raising=False)
    pool = FakePool()
    bot = _bot(pool)
    asyncio.run(partners.create_partner(
        pool,
        guild_id=42,
        guild_name="Partner Hub",
        guild_icon_url=None,
        owner_id=99,
        slug="partner-hub",
    ))
    captured = {}

    class FakeClient:
        def __init__(self, key):
            self.key = key

        async def create_white_label(self, **kwargs):
            captured.update(kwargs)
            return {
                "success": True,
                "trackId": f"track-{uuid.uuid4().hex[:8]}",
                "data": {
                    "address": "TAddress",
                    "pay_amount": 11.25,
                    "pay_currency": "usdt",
                    "expired_at": 1734514150,
                    "qr_code": "https://example.com/qr.png",
                },
            }

    monkeypatch.setattr(premium_routes, "_discord_bot", bot)
    monkeypatch.setattr(premium_routes, "_billing_bot", lambda: bot)
    monkeypatch.setattr(premium_routes, "OxaPayClient", FakeClient)
    monkeypatch.setattr(premium_routes, "public_base_url", lambda: "https://niko.test")

    payload = asyncio.run(premium_routes._create_checkout(
        kind=premium.KIND_PURCHASE,
        guild_id=42,
        payer_id=7,
        pay_currency="USDT",
        network="TRC20",
        months=1,
    ))
    assert captured["amount"] == 11.25
    assert payload["amount_cents"] == 1125
    assert payload["list_cents"] == 1500
    assert payload["discount_percent"] == 25
    assert payload["partner_discount"] is True


def test_partner_portal_api_is_invite_only_and_owner_scoped(monkeypatch):
    monkeypatch.setenv("PUBLIC_URL", "https://nikobot.cc")
    pool = FakePool()
    asyncio.run(partners.create_partner(
        pool,
        guild_id=42,
        guild_name="Cozy Hub",
        guild_icon_url=None,
        owner_id=99,
        owner_name="Owner",
        slug="cozy-hub",
        created_by=1,
    ))
    _prepare_routes(monkeypatch, pool, role=None)

    # A random signed-in user sees the restricted portal state, not the partner record.
    with partner_routes.app.test_request_context():
        _session_user("7")
        status, body = _response(partner_routes.api_partners_me.__wrapped__)
    assert status == 200
    assert body["partner"] is False
    assert body["partners"] == []

    # The owner can read their record and edit their own ad.
    with partner_routes.app.test_request_context():
        _session_user("99")
        status, body = _response(partner_routes.api_partners_me.__wrapped__)
    assert status == 200
    assert body["partner"] is True
    assert body["manager"] is False
    assert body["partner_origin"] == "https://partner.nikobot.cc"
    assert body["partners"][0]["partner_url"] == "https://partner.nikobot.cc/cozy-hub"

    with partner_routes.app.test_request_context(json={"ad_message": "No link needed"}):
        _session_user("99")
        status, body = _response(partner_routes.api_partner_update_ad.__wrapped__.__wrapped__, 42)
    assert status == 200
    assert body["partner"]["ad_message"] == "No link needed"

    with partner_routes.app.test_request_context(
        json={"ad_message": "Try Niko: https://partner.nikobot.cc/cozy-hub"}
    ):
        _session_user("99")
        status, body = _response(partner_routes.api_partner_update_ad.__wrapped__.__wrapped__, 42)
    assert status == 200
    assert body["partner"]["ad_message"] == "Try Niko"

    # Another member cannot edit the partner's ad or invite partners.
    with partner_routes.app.test_request_context(
        json={"ad_message": "Hijack: https://partner.nikobot.cc/cozy-hub"}
    ):
        _session_user("7")
        status, _ = _response(partner_routes.api_partner_update_ad.__wrapped__.__wrapped__, 42)
    assert status == 403
    with partner_routes.app.test_request_context(json={"guild_id": "42", "slug": "hijack"}):
        _session_user("7")
        status, _ = _response(partner_routes.api_partners_create.__wrapped__.__wrapped__)
    assert status == 403

    # The public landing endpoint returns active partners and hides revoked ones.
    client = partner_routes.app.test_client()
    response = client.get("/api/partners/public/cozy-hub")
    assert response.status_code == 200
    assert response.get_json()["partner"]["guild_name"] == "Cozy Hub"
    assert response.get_json()["partner"]["partner_url"] == "https://partner.nikobot.cc/cozy-hub"


def test_only_owner_and_head_admin_can_invite_and_revoke(monkeypatch):
    monkeypatch.setenv("PUBLIC_URL", "https://nikobot.cc")
    for role in ("owner", "head_admin"):
        pool = FakePool()
        _prepare_routes(monkeypatch, pool, role=role)

        with partner_routes.app.test_request_context(json={"guild_id": "42", "slug": "cozy-hub"}):
            _session_user("5")
            status, body = _response(partner_routes.api_partners_create.__wrapped__.__wrapped__)
        assert status == 201
        assert body["partner"]["slug"] == "cozy-hub"
        assert body["partner"]["owner_id"] == "99"

        with partner_routes.app.test_request_context():
            _session_user("5")
            status, body = _response(partner_routes.api_partners_me.__wrapped__)
            assert status == 200
            assert body["manager"] is True
            assert len(body["partners"]) >= 1

        with partner_routes.app.test_request_context(json={"status": "revoked"}):
            _session_user("5")
            status, body = _response(partner_routes.api_partners_update.__wrapped__.__wrapped__, 42)
        assert status == 200
        assert body["partner"]["status"] == "revoked"

        client = partner_routes.app.test_client()
        assert client.get("/api/partners/public/cozy-hub").status_code == 404


def test_removed_partnership_roles_cannot_manage_partners(monkeypatch):
    monkeypatch.setenv("PUBLIC_URL", "https://nikobot.cc")
    for role in ("partnership_manager", "partnerships_promotions_lead"):
        pool = FakePool()
        _prepare_routes(monkeypatch, pool, role=role)
        with partner_routes.app.test_request_context(json={"guild_id": "42", "slug": "cozy-hub"}):
            _session_user("5")
            status, _ = _response(partner_routes.api_partners_create.__wrapped__.__wrapped__)
        assert status == 403


def test_priority_partner_shows_on_ticket_header_and_staff_panel():
    from datetime import datetime, timezone

    from cogs.tickets import views as ticket_views
    from utils.tickets.config import TicketConfig

    guild = SimpleNamespace(id=1, preferred_locale="en", get_member=lambda uid: None)
    channel = SimpleNamespace(
        guild=guild,
        mention="#ticket-1",
        created_at=datetime.now(timezone.utc),
    )
    ctx = SimpleNamespace(guild=guild)

    header = ticket_views.build_ticket_header_view(
        ctx,
        category="Help",
        opener_id=7,
        channel=channel,
        priority_partner=True,
        partner_name="Cozy Hub",
    )
    texts = [child.content for child in header.walk_children() if isinstance(child, discord.ui.TextDisplay)]
    assert any("Priority partner: Cozy Hub" in text for text in texts)

    panel = ticket_views.build_staff_panel_view(
        ctx,
        channel,
        {"status": "open", "priority_partner": True, "partner_name": "Cozy Hub"},
        TicketConfig(guild_id=1),
    )
    panel_texts = [child.content for child in panel.walk_children() if isinstance(child, discord.ui.TextDisplay)]
    assert any("Priority partner: Cozy Hub" in text for text in panel_texts)


def test_partner_landing_routes_and_social_preview(monkeypatch):
    from webapp import app, config, social

    monkeypatch.setattr(config, "SUBDOMAIN_ROUTING", True)
    monkeypatch.setenv("PUBLIC_URL", "https://nikobot.cc")
    client = app.test_client()

    # The apex route serves the SPA shell with the partner page metadata.
    response = client.get("/partner/cozy-hub", headers={"Accept": "text/html"})
    assert response.status_code == 200
    assert "__NIKO_SHELL__" in response.get_data(as_text=True)

    # On partner.nikobot.cc the short slug is the same partner page.
    response = client.get("/cozy-hub", base_url="https://partner.nikobot.cc", headers={"Accept": "text/html"})
    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert '"prefix": "/partner"' in body
    assert "__NIKO_SHELL__" in body

    monkeypatch.setattr(
        social.runtime,
        "public_partner",
        lambda slug: {
            "slug": slug,
            "guild_name": "Cozy Hub",
            "guild_icon_url": None,
            "partner_url": f"https://partner.nikobot.cc/{slug}",
            "active": True,
        } if slug == "cozy-hub" else None,
    )
    social._social_context_cache.clear()
    context = social._social_context("/partner/cozy-hub")
    assert context["kind"] == "partner"
    assert "Cozy Hub" in context["title"]
    assert "official partner" in context["description"].lower()
    assert any("Cozy Hub" in line for line in context["lines"])
    social._social_context_cache.clear()
    missing = social._social_context("/partner/missing")
    assert missing == {"template": "/partner"}
