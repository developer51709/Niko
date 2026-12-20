"""Owner-only controls: the locale sync and the in-place restart.

* ``/api/owner/...`` — signed-in owner only. What the staff workspace's Locales
  tab reads and triggers.
* ``/api/updates/restart`` — loopback only, called by the supervisor when
  ``niko update`` asks for the pulled checkout to be loaded. Guarded by the
  supervisor's per-run token, so it cannot be reached from the public site.
"""

import hmac
import inspect
import logging
import os
import time

from flask import jsonify, request, session


from utils import site_appearance

from .. import locale_feed, updates
from .. import server as _server

app = _server.app
require_auth = _server.require_auth
require_csrf = _server.require_csrf
run_on_bot_loop = _server.run_on_bot_loop
_current_staff_role = _server._current_staff_role
_discord_bot = None
log = logging.getLogger(__name__)

#: Whether the loaded feed can count the bot's catalogues in the coverage rows.
#:
#: A zero-downtime update replaces files under a running process, and the feed is
#: reloaded in place there (see :func:`webapp.updates.reload_locale_feed`) so the
#: site keeps its caches. A process updated by an older reloader can therefore
#: still hold a feed older than this route, and asking it for merged rows would
#: 500 the page. This route is re-imported from disk on every rebuild, so looking
#: at the signature once here is enough; the numbers catch up with the next start.
_MERGED_COVERAGE = "include_bot" in inspect.signature(locale_feed.coverage_rows).parameters

#: Whether the loaded feed knows the owner's automatic-sync switch. A webapp
#: update can install this route before the feed has been reloaded, so the page
#: reports "automatic" rather than failing until the process restarts.
_AUTO_SYNC = hasattr(locale_feed, "auto_sync_enabled")


# ──────────────────────────────────────────────────────────────────────────────
# Site appearance
# ──────────────────────────────────────────────────────────────────────────────
@app.route("/api/site/appearance")
def api_site_appearance():
    """The palette the interface paints with.

    Public on purpose: every visitor needs it before the first paint, and a
    colour choice is not a secret. The defaults answer when nothing is stored.
    """
    async def read():
        return await site_appearance.read(_discord_bot)

    try:
        return jsonify({"appearance": run_on_bot_loop(read())})
    except Exception:
        log.exception("Could not read the site appearance")
        return jsonify({"appearance": dict(site_appearance.DEFAULTS)})


@app.route("/api/owner/appearance", methods=["POST"])
@require_auth
@require_csrf
def api_owner_appearance():
    """Save the site palette. The bot owner only."""
    if _current_staff_role() != "owner":
        return jsonify({"error": "The site appearance is restricted to the bot owner."}), 403

    body = request.get_json(silent=True) or {}
    supplied = body.get("appearance") if isinstance(body.get("appearance"), dict) else body
    document = site_appearance.normalize(supplied)
    actor = session["user"]["id"]

    async def save():
        return await site_appearance.write(_discord_bot, document, actor)

    try:
        saved = run_on_bot_loop(save())
    except Exception:
        log.exception("Could not save the site appearance")
        return jsonify({"error": "The site appearance could not be saved."}), 503
    return jsonify({"ok": True, "appearance": saved})


# ──────────────────────────────────────────────────────────────────────────────
# Locales
# ──────────────────────────────────────────────────────────────────────────────
def _locale_rows(entries: dict) -> list[dict]:
    """One row per page or bot catalogue, with the keys each language covers."""
    rows = []
    for name, entry in sorted(entries.items()):
        languages = entry.get("langs") or {}
        rows.append({
            "page": name,
            "keys": entry.get("keys", 0),
            "languages": {code: info.get("translated", 0) for code, info in languages.items()},
        })
    return rows


def _panel_settings():
    """``utils.panel_settings``, once this deployment has received it.

    The module is newer than the page that reads it and arrives with the
    Utilities area of an update. Importing it here rather than at the top of the
    file keeps a webapp-only update from failing to rebuild the dashboard on a
    deployment that has not taken that area yet — the switch just reports off.
    """
    try:
        from utils import panel_settings

        return panel_settings
    except Exception:
        return None


def _locale_payload() -> dict:
    settings = _panel_settings()
    document = locale_feed.manifest()
    pages = _locale_rows(document["pages"])
    # The bot keeps its wording in each cog's own ``locales`` folder, so it has
    # its own catalogue list. The page shows the two side by side because a
    # translation pass usually touches one and then the other.
    bot = _locale_rows(document.get("bot_pages") or {})
    return {
        "auto_sync": locale_feed.auto_sync_enabled() if _AUTO_SYNC else True,
        "source": document.get("source"),
        "generated_at": document.get("generated_at"),
        "languages": document.get("languages", []),
        # The owner's Coverage card reports one figure per language, so these
        # rows count the site's pages and the bot's cog catalogues together.
        "coverage": (
            locale_feed.coverage_rows(document, include_bot=True)
            if _MERGED_COVERAGE
            else locale_feed.coverage_rows(document)
        ),
        "pages": pages,
        "total_keys": sum(entry.get("keys", 0) for entry in document["pages"].values()),
        "bot": bot,
        "bot_total_keys": sum(entry.get("keys", 0) for entry in (document.get("bot_pages") or {}).values()),
        "bot_sync": locale_feed.bot_sync_state(),
        # The status panel posted in the support servers is drawn by the bot; its
        # translation card is the one display choice this page owns.
        "status_panel": {
            "translation_card": bool(settings.show_translation_card()) if settings else False
        },
    }


def _require_owner():
    if _current_staff_role() != "owner":
        return jsonify({"error": "Only the bot owner can use this page."}), 403
    if _discord_bot is None:
        return jsonify({"error": "The Discord bot is not available."}), 503
    return None


@app.route("/api/owner/locales")
@require_auth
def api_owner_locales():
    """Which languages the live site can render, and where they came from."""
    error = _require_owner()
    if error:
        return error
    return jsonify(_locale_payload())


@app.route("/api/owner/locales/detail")
@require_auth
def api_owner_locales_detail():
    """One catalogue in one language, with the English keys it still misses."""
    error = _require_owner()
    if error:
        return error
    detail = getattr(locale_feed, "catalogue_detail", None)
    if detail is None:
        return jsonify({"error": "This build cannot read catalogue details yet."}), 503
    kind = (request.args.get("kind") or "").strip()
    name = (request.args.get("name") or "").strip()
    language = (request.args.get("language") or "").strip()
    result = detail(kind, name, language)
    if result is None:
        return jsonify({"error": "That catalogue was not found."}), 404
    return jsonify({"detail": result})


@app.route("/api/owner/locales/panel", methods=["POST"])
@require_auth
@require_csrf
def api_owner_locales_panel():
    """Show or hide the translation card on the support servers' status panel.

    The panel redraws itself every ``STATUS_PANEL_INTERVAL`` seconds, so the
    change lands there on its next pass; the same in-process flag is what that
    pass reads, which is why this does not need to reach for the Discord API.
    """
    error = _require_owner()
    if error:
        return error
    body = request.get_json(silent=True) or {}
    if "translation_card" not in body:
        return jsonify({"error": "Choose whether the translation card is shown."}), 400
    settings = _panel_settings()
    if settings is None:
        return jsonify({"error": "This build has no panel settings module yet."}), 503
    enabled = bool(body.get("translation_card"))
    actor = session["user"]["id"]

    async def save():
        await settings.set_translation_card(enabled, actor, _discord_bot)

    try:
        run_on_bot_loop(save(), timeout=15)
    except RuntimeError as exc:
        return jsonify({"error": str(exc)}), 503
    except Exception:
        log.exception("Could not change the status panel translation card")
        return jsonify({"error": "The panel setting could not be saved."}), 502
    return jsonify(_locale_payload())


@app.route("/api/owner/locales/sync", methods=["POST"])
@require_auth
@require_csrf
def api_owner_locales_sync():
    """Read beta's catalogues now instead of waiting for the next poll."""
    error = _require_owner()
    if error:
        return error
    locale_feed.sync()
    payload = _locale_payload()
    payload["synced_at"] = int(time.time())
    return jsonify(payload)


@app.route("/api/owner/locales/auto-sync", methods=["POST"])
@require_auth
@require_csrf
def api_owner_locales_auto_sync():
    """Switch the background beta poll between automatic and manual.

    The poller is a daemon thread in this process and reads the same cached
    flag, so the choice applies on its next pass without a restart.
    """
    error = _require_owner()
    if error:
        return error
    if not hasattr(locale_feed, "set_auto_sync"):
        return jsonify({"error": "This build cannot change the sync mode yet."}), 503
    body = request.get_json(silent=True) or {}
    if "enabled" not in body:
        return jsonify({"error": "Choose whether automatic syncing is enabled."}), 400
    enabled = bool(body.get("enabled"))
    actor = session["user"]["id"]

    async def save():
        await locale_feed.set_auto_sync(enabled, actor, _discord_bot)

    try:
        run_on_bot_loop(save(), timeout=15)
    except RuntimeError as exc:
        return jsonify({"error": str(exc)}), 503
    except Exception:
        log.exception("Could not change automatic locale syncing")
        return jsonify({"error": "The sync setting could not be saved."}), 502
    return jsonify(_locale_payload())


@app.route("/api/updates/restart", methods=["POST"])
def api_updates_restart():
    """Restart this child in place so it loads the pulled checkout.

    ``niko update`` runs ``git pull`` and then asks the supervisor for an
    update; the supervisor calls this route on the bot child.  No file comes
    over the wire: the pull already wrote them, and this only replaces the
    image.  The handoff gives the open listening socket to the new image, so
    the port never closes and HTTP is never refused.

    The route exists only in the bot child, and only with the supervisor's
    per-run token, so it cannot be reached from the public site.
    """
    internal = (os.environ.get("NIKO_INTERNAL_TOKEN") or "").strip()
    supplied = request.headers.get("X-Supervisor-Token", "")
    if (
        not internal
        or os.environ.get("NIKO_WEB_ROLE") == "1"
        or not hmac.compare_digest(
            supplied.encode("utf-8", "replace"), internal.encode("utf-8", "replace")
        )
    ):
        return jsonify({"error": "Not found"}), 404
    if _discord_bot is None:
        return jsonify({"error": "The bot is not ready.", "retry_after": 5}), 503

    body = request.get_json(silent=True) or {}
    try:
        delay = max(0.0, float(body.get("delay", 2.0) or 0.0))
    except (TypeError, ValueError):
        return jsonify({"error": "delay must be a number."}), 400

    # The copy on disk is the one the pull just wrote, not the module this
    # process imported at boot: the new image runs what the pull delivered.
    updates.restart_in_place(delay)
    log.warning("Restarting in place for a pulled update in %.1fs.", delay)
    return jsonify({"ok": True, "accepted": True, "delay": delay, "pid": os.getpid()})


