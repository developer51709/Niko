"""Niko Dashboard — Flask application.

This module is the composition root of the web application. It owns the Flask
instance, the request hooks shared by every route, and the serving of the built
SPA shell.

Everything else lives in a sibling module:

* ``config``       — environment, paths, and permission bits
* ``runtime``      — the live bot reference and the bot-loop bridge
* ``auth``         — session and OAuth guards, member guild list
* ``discord_api``  — Discord REST over the bot's own egress
* ``database``     — economy, leveling, and member identity reads
* ``staff``        — staff presence, identity, and roster rows
* ``guilds``       — guild profiles, dashboard config, Discord panel refreshes
* ``commands``     — the bot's command registry
* ``donations``    — donation webhook helpers
* ``social``       — landing-page counts and link-preview contexts
* ``routes/``      — the Flask route modules

The block after the application is a deliberate re-export surface: every module
in ``routes/`` imports this module and then copies its namespace with
``globals().update(vars(_server))``. A name dropped from there breaks a route
module with a NameError at call time, so names a route reaches for are kept even
though this file no longer uses them itself. This module's own code reads the
bot through ``runtime`` instead, like every other module does.
"""

import os
import secrets
import time

from datetime import timedelta

from flask import Flask, jsonify, request, send_from_directory
from flask.sessions import SecureCookieSessionInterface

from utils import logging as app_logging

from . import config, runtime, social
from .api_errors import error_response

# ── Shared namespace ──────────────────────────────────────────────────────────
# Re-exported for the route modules' snapshot (see the module docstring),
# grouped by the module that owns each name. Keep this list complete when a
# helper moves out of this file.
from urllib.parse import quote, urlencode, urlparse
import base64
import glob
import hashlib
import hmac
import json
import sqlite3
import uuid
import requests as req
from cogs.donations.oxapay import OxaPayClient
from config import links as bot_links
from cogs.staff.records import STAFF_ROLES
from utils.ai.config import cached_config as cached_ai_config
from utils.ai.config import save_config as save_ai_config
from utils.donations import get_invoice, save_invoice, update_invoice_status, verify_donation_token
from .config import ADMINISTRATOR_PERM, BOT_STATS, DISCORD_API, DISCORD_BOT_TOKEN, DISCORD_CLIENT_ID, DISCORD_CLIENT_SECRET, ECONOMY_DIR, MANAGE_GUILD_PERM, OXAPAY_KEY, WEB_DIST_DIR
from flask import Response, redirect, session
from .auth import _current_user_blacklist_entry, _load_blacklist_manager, ensure_access_token, get_mutual_leaderboard_identity_ids, managed_guild_ids, member_guilds, require_auth, require_csrf, require_dashboard_auth, require_guild_access
from .commands import _LEGACY_INTERNAL_COMMAND_NAMES, _description_value, _is_internal_command, _live_internal_command_names
from .database import _get_levels, _normalize_economy_row, _serialize_level_config, get_runtime_economy_rows, get_runtime_guild_level_page, get_runtime_leaderboard_page, get_runtime_level_config, get_runtime_member_metadata, level_xp_for_next, sqlite_connect
from .discord_api import discord_get, discord_request
from .donations import _confirm_donation_from_webhook, _donation_bot
from .guilds import _discord_guild_profile_assets, _get_runtime_guild_profile, _get_runtime_server_config, _guild_resource_ids, _read_moderation_config_sync, _refresh_captcha_panel, _refresh_ticket_panel, _save_runtime_guild_profile, _serialize_ticket_config, get_runtime_moderation_config
from .runtime import _discord_bot, bot_guild_ids, configure_bot, load_json, oauth_enabled, public_base_url, redirect_uri, run_on_bot_loop, save_json, schedule_on_bot_loop
from .security_guard import banned_response
from .social import render_site_shell
from .staff import STAFF_PRIORITY, _current_staff_role, _find_staff_member, _is_owner, _load_staff_management_rows, _load_staff_rows, _presence_member, _staff_role_label, _staff_row, custom_status_text

# ── Flask application ─────────────────────────────────────────────────────────

app = Flask(__name__, static_folder=WEB_DIST_DIR, static_url_path="")
# A blank SESSION_SECRET used to be handed to Flask as-is, which cannot sign a
# cookie: the OAuth callback raised while saving the session and the visitor got
# a 500 instead of the sign-in they had just completed. The fallback keeps the
# application importable (and a signed-out site working) while
# ``require_session_configuration`` answers the signed-in pages with the real
# problem, which a deployment cannot fix by itself.
app.secret_key = config.SESSION_SECRET or secrets.token_hex(32)
if not config.session_secret_configured():
    app_logging.warning(
        "Config",
        "SESSION_SECRET is blank: dashboard sign-ins cannot be kept. "
        "Set SESSION_SECRET to a long random value and restart the site.",
    )
# A new name for the session cookie, deliberately. The cookie used to be called
# "session" and was host-only; when the site started sharing it on the whole
# domain, browsers kept *both* — the old host-only one and the new domain one —
# and sent them together (`session=old; session=new`). Werkzeug reads the first,
# so the server saw an old session forever: sign-in stored its OAuth state in the
# domain cookie and every callback then read the stale one and answered
# "the sign-in link expired". A fresh name has no stale twin, and the old cookie
# is deleted on the way through auth (``auth_routes._drop_legacy_session_cookie``).
app.config["SESSION_COOKIE_NAME"]     = "niko_session"
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
# A Secure cookie is never sent back over plain HTTP, so an http deployment
# would sign in and lose the session on the very next request — the OAuth state
# included, which is what makes that failure read as "the link expired". The
# flag follows the site's own address: https, or nothing configured at all (the
# safe default), keeps it on; an explicitly http PUBLIC_URL turns it off.
app.config["SESSION_COOKIE_SECURE"]   = not config.canonical_origin().startswith("http://")
app.config["SESSION_COOKIE_HTTPONLY"] = True
# Sharing the cookie on the whole domain is what keeps a sign-in alive across
# the apex and a section subdomain. It is fixed at import from PUBLIC_URL — the
# canonical apex — because a cookie domain cannot depend on the host that
# happens to be answering; "" leaves cookies host-only.
# ``None`` rather than "" when the site shares no domain: Flask passes the value
# straight to ``dump_cookie``, which emits an empty ``Domain=`` attribute for an
# empty string. Browsers drop a cookie whose domain is empty, so a deployment
# without subdomain routing would finish the sign-in and lose the session on the
# very next request.
app.config["SESSION_COOKIE_DOMAIN"] = config.session_cookie_domain() or None
# A sign-in has to survive a closed browser. Without a permanent session Flask
# emits a browser-session cookie, which the browser drops when it quits, so every
# visit started the whole Discord round trip again. The window slides, but the
# session is saved only when a request changed it: reissuing the cookie on every
# read lets parallel responses race, and the slower read carries the session as
# it was before an earlier response stored a new value (such as the CSRF token).
# ``_RefreshingSessionInterface`` slides the expiry once a day instead; the
# sign-in route is what marks a real user's session permanent, leaving the
# short-lived test links as browser-session cookies.
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=30)
app.config["SESSION_REFRESH_EACH_REQUEST"] = False


class _RefreshingSessionInterface(SecureCookieSessionInterface):
    """Save a permanent session only when it changed or its day has passed."""

    _REFRESH_INTERVAL = 86400

    def open_session(self, app, request):
        session = super().open_session(app, request)
        if session is None or not session.permanent:
            return session
        now = int(time.time())
        refreshed = session.get("_cookie_refreshed")
        if not isinstance(refreshed, (int, float)) or now - refreshed >= self._REFRESH_INTERVAL:
            session["_cookie_refreshed"] = now
        return session


app.session_interface = _RefreshingSessionInterface()

# ── Instance state ────────────────────────────────────────────────────────────

_WEB_STARTED_AT = time.time()

@app.route("/health")
def api_health_local():
    """Report this instance's liveness."""
    return jsonify({
        "ok": True,
        "service": "niko-backend",
        "gateway": "active",
        "uptime_seconds": max(0, int(time.time() - _WEB_STARTED_AT)),
    })


@app.before_request
def route_section_subdomain():
    """Serve a section subdomain from the apex path it stands in for.

    On ``dash.example.com`` the visitor's ``/staff`` is the dashboard's
    ``/dashboard/staff``: the shell is told the prefix (see
    ``social.render_site_shell``) and the client applies it to every path it
    reads, so one build serves both the long and the short form. Anything under
    the long form is sent to the short one, which is what keeps old links, the
    dashboard's own ``/dashboard/...`` URLs and a visitor who types the prefix
    on a subdomain on the page they meant.

    A host the site does not serve at all (``foo.example.com`` under the site's
    own domain) is answered with the subdomain variant of the 404 page, and
    answered as a real 404 — there is no page behind it to come back to. Its
    API and sign-in endpoints keep working: the shell only needs them to render,
    and refusing them would turn a wrong host into a broken one.
    """
    denied = banned_response()
    if denied is not None:
        return denied

    host = runtime.request_host()
    prefix = config.subdomain_prefix(host)
    if prefix:
        if request.path == prefix or request.path.startswith(prefix + "/"):
            target = request.path[len(prefix):] or "/"
            if request.query_string:
                target = f"{target}?{request.query_string.decode('utf-8', 'replace')}"
            return redirect(target, code=301)
        # A one-page section has no second page on its host. A path that is not a
        # file, an API path or the health probe is the site's 404 — answered as
        # one, not as a ``200`` that shows a page this host does not have.
        if prefix in config.SINGLE_PAGE_SECTIONS and request.path != "/":
            served = request.path == "/health" or request.path.startswith(("/api/", "/auth/", "/bot/"))
            shipped = os.path.isfile(os.path.join(WEB_DIST_DIR, request.path.lstrip("/")))
            if not served and not shipped:
                response = social.render_site_shell()
                response.status_code = 404
                return response
        return None
    # The developer API has a host of its own. It serves the API paths — the
    # versioned form ``/v1/...`` the docs advertise, and the apex form
    # ``/api/v1/...`` — plus the sign-in and bot paths every host keeps. The
    # root answers with the host's own page, which lists what it serves; any
    # other page path is a 404, because the site stays on its own host.
    if config.is_api_host(host):
        # ``/health`` is the JSON liveness probe every host answers, so it is
        # something this host serves rather than a page it does not have.
        if request.path == "/health" or request.path.startswith(("/api/", "/v1/", "/auth/", "/bot/")):
            return None
        shipped = os.path.isfile(os.path.join(WEB_DIST_DIR, request.path.lstrip("/")))
        # An HTML document is a page of the site, not an asset of this host:
        # answering ``/index.html`` here would boot the whole website on the
        # API's address.
        if not shipped or request.path.lower().endswith((".html", ".htm")):
            response = social.render_site_shell()
            response.status_code = 200 if request.path == "/" else 404
            return response
        return None

    # The bot's own assets (its README card and the favicon drawn by
    # `/bot/favicon.svg`) answer on every host, like the API and sign-in do.
    if (
        config.unknown_subdomain(host)
        and request.path != "/health"
        and not request.path.startswith(("/api/", "/auth/", "/bot/"))
    ):
        # The 404 page is still a page: its stylesheet, script and icons are
        # files this host ships, and only a path that is not one of them is the
        # page itself. The static route answers every single-segment path, so
        # existence — not the matched rule — is what tells the two apart.
        shipped = os.path.isfile(os.path.join(WEB_DIST_DIR, request.path.lstrip("/")))
        if not shipped:
            response = social.render_site_shell()
            response.status_code = 404
            return response
    return None


#: Shown when a sign-in cannot be kept because the deployment has no session
#: secret. Written for the person who just signed in, not for the server log.
#: ``/auth/callback`` answers with this instead of writing a session it cannot
#: sign, which is where a blank secret used to turn a completed sign-in into a
#: 500 from inside Flask.
_SESSION_SECRET_MESSAGE = (
    "The website cannot keep you signed in because <code>SESSION_SECRET</code> "
    "is blank on this deployment. An administrator has to set it to a long "
    "random value and restart the site. Your Discord account is fine — this is "
    "a server configuration problem."
)


def session_configuration_response():
    """The configuration error screen for a signed-in visitor."""
    from .verification_page import notice_page

    body, status = notice_page(
        "Configuration required",
        _SESSION_SECRET_MESSAGE + ' <a class="guild" href="/auth/logout">Sign out</a>',
        tone="blocked",
        ad=False,
        status=503,
    )
    response = Response(body, status=status, mimetype="text/html")
    response.headers["Cache-Control"] = "no-store"
    return response


@app.after_request
def prevent_dynamic_cache(response):
    """Never let auth or dashboard API responses become stale in production.

    Translation catalogues are the one exception: they are public, carry an ETag
    per file, and are meant to be cached for a couple of minutes so a page does
    not re-download its strings on every navigation.
    """
    if request.path.startswith("/api/locales/"):
        return response
    if request.path.startswith("/api/") or request.path.startswith("/auth/"):
        response.headers["Cache-Control"] = "no-store, max-age=0"
        response.headers["Pragma"] = "no-cache"
    return response


def serve_spa_shell():
    """Every public SPA route is the same shell with its own metadata."""
    return social.render_site_shell()


def static_proxy(path):
    requested = os.path.join(WEB_DIST_DIR, path)
    if os.path.isfile(requested):
        return send_from_directory(WEB_DIST_DIR, path)
    return send_from_directory(WEB_DIST_DIR, "index.html")


@app.errorhandler(404)
def spa_not_found(error):
    """Keep browser navigations inside the SPA while preserving API 404s."""
    if request.path.startswith(("/api/", "/v1/")):
        return error_response("NOT_FOUND", "The requested API endpoint does not exist.", 404)
    if request.path.startswith("/auth/"):
        return jsonify({"error": "Not found", "code": "NOT_FOUND"}), 404
    if request.accept_mimetypes.accept_html:
        return social.render_site_shell()
    return error


@app.errorhandler(405)
def method_not_allowed(error):
    if request.path.startswith(("/api/", "/v1/")):
        return error_response(
            "METHOD_NOT_ALLOWED",
            "That HTTP method is not supported by this API endpoint.",
            405,
        )
    return error


# Unhandled website and API exceptions become staff-retrievable JSON reports.
from .error_reporting import register_error_reporting  # noqa: E402
from .api_maintenance import register_api_maintenance  # noqa: E402
from . import request_records  # noqa: E402

register_error_reporting(app)
register_api_maintenance(app)
# One line per visit, for the timeline on the honeypot page. The owner can
# pause it there, and the file it writes is the retention policy.
request_records.install(app)
