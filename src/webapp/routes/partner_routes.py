"""Partner portal API: invite-only partners, custom links, ads, and public landing."""

from __future__ import annotations

from flask import jsonify, request

from .. import server as _server
from ..developer import portal

globals().update({
    name: value
    for name, value in vars(_server).items()
    if not name.startswith("__")
})

from utils import partners
from utils import logging


def _user_id() -> str:
    return portal.session_user_id()


def _partner_bot():
    bot = _discord_bot
    if bot is None or not getattr(bot, "cxn", None):
        raise RuntimeError("The bot database is unavailable.")
    return bot


def _manager() -> bool:
    if _is_owner():
        return True
    return (_current_staff_role() or "") in partners.STAFF_ROLES


def _identity(user_id: str | int | None) -> dict:
    if not user_id:
        return {}
    try:
        return portal.resolve_identity(str(user_id)) or {}
    except Exception:
        return {}


def _guild_icon(guild) -> str | None:
    icon = getattr(guild, "icon", None)
    if not icon:
        return None
    try:
        return str(icon.url)
    except Exception:
        return None


def _publish(row: dict) -> tuple[bool, str | None]:
    """Post or edit the support-server ad, returning a warning if it failed."""
    bot = _discord_bot
    if bot is None or not getattr(bot, "cxn", None):
        return False, "The Discord bot is not available; the support-server ad was not published."
    try:
        run_on_bot_loop(partners.publish_partner_ad(bot, row), timeout=15)
        return True, None
    except Exception as error:
        logging.warning("Partners", f"Could not publish partner ad for {row.get('slug')}: {error}")
        return False, f"The ad was saved, but the support-server post failed: {error}"


def _ad_response(row: dict, *, published: bool, warning: str | None, status: int = 200):
    body = {"partner": partners.partner_view(row), "published": published}
    if warning:
        body["warning"] = warning
    return jsonify(body), status


@app.route("/api/partners/public/<slug>")
def api_partner_public(slug):
    """Public details shown on the partner landing page."""
    clean = partners.normalize_slug(slug)
    if not partners._SLUG_RE.fullmatch(clean):
        return jsonify({"error": "Partner not found."}), 404
    try:
        bot = _partner_bot()
        row = run_on_bot_loop(partners.get_partner_by_slug(bot.cxn, clean))
    except Exception:
        return jsonify({"error": "Partner details are temporarily unavailable."}), 503
    if row is None:
        return jsonify({"error": "Partner not found."}), 404
    return jsonify({"partner": partners.partner_view(row, public=True)})


@app.route("/api/partners/me")
@require_auth
def api_partners_me():
    """The hidden partner portal: a partner owner's own records, or staff tools."""
    user_id = _user_id()
    if not user_id:
        return jsonify({"error": "Not authenticated"}), 401
    manager = _manager()
    try:
        bot = _partner_bot()
        if manager:
            rows = run_on_bot_loop(partners.list_partners(bot.cxn))
        else:
            rows = run_on_bot_loop(partners.list_partners_for_owner(bot.cxn, int(user_id) if str(user_id).isdigit() else None))
    except ValueError:
        rows = []
    except Exception:
        return jsonify({"error": "Partner details are temporarily unavailable."}), 503
    return jsonify({
        "partner": manager or bool(rows),
        "manager": manager,
        "partners": [partners.partner_view(row) for row in rows],
        "discount_percent": partners.PARTNER_DISCOUNT_PERCENT,
        "partner_origin": partners.partner_website(),
        "max_ad_length": partners.MAX_AD_MESSAGE_LENGTH,
    })


@app.route("/api/partners/me/<int:guild_id>/ad", methods=["POST"])
@require_auth
@require_csrf
def api_partner_update_ad(guild_id):
    """Save a partner owner's ad copy and update their support-server post."""
    user_id = _user_id()
    if not user_id:
        return jsonify({"error": "Not authenticated"}), 401
    body = request.get_json(silent=True) or {}
    try:
        bot = _partner_bot()
        row = run_on_bot_loop(partners.get_partner_by_guild(bot.cxn, guild_id))
        if row is None:
            return jsonify({"error": "Partner not found."}), 404
        if not _manager() and str(row.get("owner_id") or "") != str(user_id):
            return jsonify({"error": "Only the partner server owner can edit this ad."}), 403
        row = run_on_bot_loop(partners.update_partner_ad(bot.cxn, guild_id, body.get("ad_message")))
    except LookupError:
        return jsonify({"error": "Partner not found."}), 404
    except ValueError as error:
        return jsonify({"error": str(error)}), 400
    except Exception:
        return jsonify({"error": "The partner ad could not be saved."}), 503
    published, warning = _publish(row)
    logging.info("Partners", f"Partner ad updated for guild {guild_id} by {user_id}")
    return _ad_response(row, published=published, warning=warning)


@app.route("/api/partners/me/<int:guild_id>/publish", methods=["POST"])
@require_auth
@require_csrf
def api_partner_republish_ad(guild_id):
    """Retry posting an approved partner's ad to the support server."""
    user_id = _user_id()
    if not user_id:
        return jsonify({"error": "Not authenticated"}), 401
    try:
        bot = _partner_bot()
        row = run_on_bot_loop(partners.get_partner_by_guild(bot.cxn, guild_id))
    except Exception:
        return jsonify({"error": "Partner details are temporarily unavailable."}), 503
    if row is None:
        return jsonify({"error": "Partner not found."}), 404
    if not _manager() and str(row.get("owner_id") or "") != str(user_id):
        return jsonify({"error": "Only the partner server owner can publish this ad."}), 403
    if str(row.get("status") or "") != "active":
        return jsonify({"error": "Only active partners can publish their ad."}), 409
    published, warning = _publish(row)
    return _ad_response(row, published=published, warning=warning, status=200 if published else 503)


@app.route("/api/partners", methods=["GET"])
@require_auth
def api_partners_list():
    """Staff partner manager: every partner record."""
    if not _manager():
        return jsonify({"error": "Partner management access is required."}), 403
    try:
        bot = _partner_bot()
        rows = run_on_bot_loop(partners.list_partners(bot.cxn))
    except Exception:
        return jsonify({"error": "Partner details are temporarily unavailable."}), 503
    return jsonify({
        "partners": [partners.partner_view(row) for row in rows],
        "discount_percent": partners.PARTNER_DISCOUNT_PERCENT,
        "partner_origin": partners.partner_website(),
        "max_ad_length": partners.MAX_AD_MESSAGE_LENGTH,
    })


@app.route("/api/partners", methods=["POST"])
@require_auth
@require_csrf
def api_partners_create():
    """Approve a server as an official partner and issue its permanent slug."""
    if not _manager():
        return jsonify({"error": "Partner management access is required."}), 403
    body = request.get_json(silent=True) or {}
    raw_guild = str(body.get("guild_id") or "").strip()
    if not raw_guild.isdigit():
        return jsonify({"error": "Enter the partner server ID."}), 400
    guild_id = int(raw_guild)
    slug = body.get("slug") or ""
    try:
        partners.validate_slug(slug)
    except ValueError as error:
        return jsonify({"error": str(error)}), 400
    try:
        bot = _partner_bot()
    except Exception:
        return jsonify({"error": "The Discord bot is not available."}), 503
    guild = None
    try:
        guild = bot.get_guild(guild_id)
    except Exception:
        guild = None
    if guild is None:
        return jsonify({"error": "Niko is not in that server."}), 404
    owner_id = int(body.get("owner_id") or getattr(guild, "owner_id", 0) or 0)
    if not owner_id:
        return jsonify({"error": "Could not find the server owner."}), 400
    identity = _identity(owner_id)
    owner_name = identity.get("display_name") or identity.get("username") or body.get("owner_name")
    owner_avatar = identity.get("avatar_url")
    try:
        row = run_on_bot_loop(partners.create_partner(
            bot.cxn,
            guild_id=guild_id,
            guild_name=getattr(guild, "name", None) or f"Server {guild_id}",
            guild_icon_url=_guild_icon(guild),
            owner_id=owner_id,
            owner_name=owner_name,
            owner_avatar_url=owner_avatar,
            slug=slug,
            created_by=int(_user_id()) if str(_user_id()).isdigit() else None,
            ad_message=body.get("ad_message"),
            notes=body.get("notes") or "",
        ))
    except ValueError as error:
        return jsonify({"error": str(error)}), 400
    except Exception:
        return jsonify({"error": "The partner could not be created."}), 503
    published, warning = _publish(row)
    logging.success("Partners", f"{row['slug']} approved for guild {guild_id} by {_user_id()}")
    return _ad_response(row, published=published, warning=warning, status=201)


@app.route("/api/partners/<int:guild_id>", methods=["PATCH"])
@require_auth
@require_csrf
def api_partners_update(guild_id):
    """Staff partner manager: revoke, restore, transfer ownership, or update notes."""
    if not _manager():
        return jsonify({"error": "Partner management access is required."}), 403
    body = request.get_json(silent=True) or {}
    owner_name = None
    owner_avatar = None
    owner_id = None
    if body.get("owner_id") not in (None, ""):
        raw_owner = str(body.get("owner_id")).strip()
        if not raw_owner.isdigit():
            return jsonify({"error": "Owner ID must be a number."}), 400
        owner_id = int(raw_owner)
        identity = _identity(owner_id)
        owner_name = identity.get("display_name") or identity.get("username")
        owner_avatar = identity.get("avatar_url")
    try:
        bot = _partner_bot()
        row = run_on_bot_loop(partners.update_partner(
            bot.cxn,
            guild_id,
            status=body.get("status"),
            notes=body.get("notes"),
            owner_id=owner_id,
            owner_name=owner_name,
            owner_avatar_url=owner_avatar,
            premium_discount_percent=body.get("premium_discount_percent"),
        ))
    except LookupError:
        return jsonify({"error": "Partner not found."}), 404
    except ValueError as error:
        return jsonify({"error": str(error)}), 400
    except Exception:
        return jsonify({"error": "The partner could not be updated."}), 503
    published, warning = _publish(row)
    return _ad_response(row, published=published, warning=warning)
