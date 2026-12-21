"""Dashboard API for a premium server's custom economy.

``GET  /api/guild/<id>/economy`` returns the saved settings, the server's
premium state, and whether the custom economy is in use right now.
``POST /api/guild/<id>/economy`` saves settings. Saving needs an active
premium subscription; reading stays available after premium lapses so the
owner can see that the settings are still kept and will return on renewal.
"""

from .. import server as _server

globals().update({
    name: value
    for name, value in vars(_server).items()
    if not name.startswith("__")
})

from flask import jsonify, request

from utils import guild_economy
from utils.premium import get_subscription, subscription_view


def _pool():
    if _discord_bot is None or not getattr(_discord_bot, "cxn", None):
        return None
    return _discord_bot.cxn


def _premium_view(guild_id) -> dict:
    fallback = {"active": False, "status": "expired"}
    try:
        pool = _pool()
        if pool is None:
            return fallback
        row = run_on_bot_loop(get_subscription(pool, int(guild_id)))
        return subscription_view(row) or fallback
    except Exception:
        return fallback


def _channel_in_guild(channel_id: int, guild_id: int) -> bool:
    if _discord_bot is None:
        return True
    channel = _discord_bot.get_channel(int(channel_id))
    if channel is None:
        try:
            channel = run_on_bot_loop(_discord_bot.fetch_channel(int(channel_id)))
        except Exception:
            return False
    guild = getattr(channel, "guild", None)
    return int(getattr(guild, "id", 0) or 0) == int(guild_id)


@app.route("/api/guild/<guild_id>/economy")
@require_auth
@require_guild_access
def api_guild_economy(guild_id):
    pool = _pool()
    if pool is None:
        return jsonify({"error": "The bot database is unavailable."}), 503
    try:
        guild_number = int(guild_id)
    except (TypeError, ValueError):
        return jsonify({"error": "Invalid guild ID."}), 400
    try:
        settings = run_on_bot_loop(guild_economy.get_settings(pool, guild_number))
    except Exception:
        return jsonify({"error": "Economy settings are unavailable."}), 503
    premium = _premium_view(guild_number)
    active = bool(premium.get("active")) and bool(settings.get("enabled"))
    return jsonify({"settings": settings, "premium": premium, "active": active})


@app.route("/api/guild/<guild_id>/economy", methods=["POST"])
@require_auth
@require_guild_access
@require_csrf
def api_save_guild_economy(guild_id):
    pool = _pool()
    if pool is None:
        return jsonify({"error": "The bot database is unavailable."}), 503
    try:
        guild_number = int(guild_id)
    except (TypeError, ValueError):
        return jsonify({"error": "Invalid guild ID."}), 400

    premium = _premium_view(guild_number)
    if not premium.get("active"):
        return jsonify({
            "error": "A custom server economy is a Niko Premium perk. Upgrade this server to change its economy.",
            "premium_required": True,
            "upgrade_url": f"/billing?guild={guild_id}",
        }), 402

    body = request.get_json(silent=True) or {}
    try:
        current = run_on_bot_loop(guild_economy.get_settings(pool, guild_number))
        cleaned = guild_economy.normalize_settings(body, base=current)
    except ValueError as error:
        return jsonify({"error": str(error)}), 400

    channel_id = cleaned.get("lottery_channel_id")
    if channel_id is not None and not _channel_in_guild(int(channel_id), guild_number):
        return jsonify({"error": "The lottery channel must be a channel in this server."}), 400

    try:
        saved = run_on_bot_loop(guild_economy.save_settings(pool, guild_number, cleaned))
    except Exception:
        return jsonify({"error": "Economy settings could not be saved."}), 503

    # The cog caches the active economy per command; the next command reads the
    # new settings from the database, so there is nothing stale to clear here.
    return jsonify({
        "ok": True,
        "settings": saved,
        "active": bool(premium.get("active")) and bool(saved.get("enabled")),
    })
