"""Flask routes for team."""

from .. import server as _server
from ..staff_card import (
    CARD_STYLES,
    avatar_data_url,
    profile_banner_data_url,
    render_staff_card,
    validate_accent,
)

globals().update({
    name: value
    for name, value in vars(_server).items()
    if not name.startswith("__")
})

@app.route("/api/team")
def api_team():
    """The public team roster: active staff with a public profile.

    Deliberately unauthenticated. The team page is public, so a visitor's
    browser, a crawler and a README card all read the same roster, and the
    privacy guard lives in the rows: ``_load_staff_rows`` only returns staff who
    are active *and* have ``public_visible`` on, so a member who hides their
    profile never reaches this response. The website's other data routes keep
    the portal gate; this one must not borrow a developer key's authentication
    for data the site already shows to everyone.
    """
    return jsonify(_load_staff_rows())


@app.route("/api/team/<profile_key>")
def api_team_member(profile_key):
    # Accepts both `/team/<username>` and the permanent `/team/<user id>` link.
    member = _find_staff_member(profile_key)
    if not member:
        return jsonify({"error": "Team member not found."}), 404
    return jsonify(member)


@app.route("/staff/<profile_key>/card.svg")
def api_staff_card(profile_key):
    """Public SVG card a staff member can embed in a GitHub README.

    ``profile_key`` is the permanent user id or the ``/team/<handle>`` username —
    the same pair ``/team/<profile_key>`` and ``/api/team/<profile_key>`` accept.
    Matching only the id made a README that used the shareable handle draw the
    neutral "not public" card for a profile that was public all along.

    GitHub fetches this through its image proxy inside an ``<img>``, so the
    document must stand on its own: the avatar is inlined as a data URI and the
    markup uses presentation attributes instead of an external stylesheet. A
    hidden or unknown profile still answers with a neutral card so an embedded
    README image never breaks.
    """
    try:
        member = _find_staff_member(profile_key)
    except Exception:
        # A database hiccup must not turn every README into a broken image.
        member = None

    status_param = request.args.get("status")
    show_status = None if status_param is None else str(status_param).strip().lower() not in {"0", "false", "off", "no"}

    # Both images are inlined here: GitHub's proxy renders the card inside an
    # <img>, where the SVG cannot fetch them itself.
    avatar = avatar_data_url(member.get("avatar_url")) if member else None
    decoration = avatar_data_url(member.get("avatar_decoration_url")) if member else None

    svg = render_staff_card(
        member,
        theme=request.args.get("theme"),
        accent=request.args.get("accent"),
        show_status=show_status,
        style=request.args.get("style"),
        avatar_data_url=avatar,
        avatar_decoration_data_url=decoration,
        banner_data_url=(
            profile_banner_data_url(member.get("public_banner_url")) if member else None
        ),
    )
    response = Response(svg, mimetype="image/svg+xml")
    # Presence is live, so no layer may reuse a rendered card. GitHub's image
    # proxy and the browser both honour this and revalidate instead of serving
    # the status the player had when the image was first requested.
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@app.route("/api/team/profile-card")
def api_team_profile_card():
    """Resolve a staff member's public social link into a profile card.

    The lookup runs server-side because Twitch needs application credentials
    and the other platforms either block browser CORS or require a specific
    User-Agent. Only the platform's own hosts are ever contacted.
    """
    link_type = str(request.args.get("type") or "").strip().lower()
    url = str(request.args.get("url") or "").strip()
    if not link_type or not url:
        return jsonify({"error": "A platform and profile URL are required."}), 400
    if len(url) > 2048:
        return jsonify({"error": "That profile URL is too long."}), 400
    try:
        from utils.social.profiles import ProfileLookupError, fetch_public_profile
    except Exception:
        return jsonify({"error": "Profile cards are temporarily unavailable."}), 503
    try:
        card = fetch_public_profile(link_type, url)
    except ProfileLookupError as error:
        return jsonify({"error": str(error)}), 400
    except Exception:
        return jsonify({"error": "Profile cards are temporarily unavailable."}), 503
    if not card:
        return jsonify({"error": "That profile could not be loaded right now."}), 404
    return jsonify({"card": card})

@app.route("/api/staff/me")
@require_auth
def api_staff_me():
    role = _current_staff_role()
    if not role:
        return jsonify({"error": "This area is restricted to Niko staff."}), 403
    # Read the management roster so a member who hid their listing still gets
    # their own saved bio, links, and card settings back in the editor.
    member = next((item for item in _load_staff_management_rows() if item["id"] == str(session["user"]["id"])), None)
    return jsonify({"role": role, "role_label": "Owner" if role == "owner" else _staff_role_label(role), "profile": member or _staff_row({"user_id": session["user"]["id"], "role": role})})


@app.route("/api/staff/error-reports")
@require_auth
def api_staff_error_reports():
    role = _current_staff_role()
    if not role:
        return jsonify({"error": "This area is restricted to Niko staff."}), 403
    if _discord_bot is None:
        return jsonify({"error": "The Discord bot is not available."}), 503
    try:
        from utils.error_reports import list_error_reports
        reports = run_on_bot_loop(list_error_reports(_discord_bot, limit=100))
        return jsonify({"reports": reports, "count": len(reports)})
    except Exception:
        return jsonify({"error": "Error reports are temporarily unavailable."}), 503


#: Deleting a report destroys the only copy of a traceback, so it sits above
#: the staff roles that may change a report's review state.
_REPORT_DELETE_ROLES = {"owner", "head_admin"}


@app.route("/api/staff/error-reports/<code>", methods=["POST"])
@require_auth
@require_csrf
def api_staff_error_report_status(code):
    """Move a report to another review state. Any staff member may triage."""
    role = _current_staff_role()
    if not role:
        return jsonify({"error": "This area is restricted to Niko staff."}), 403
    if _discord_bot is None:
        return jsonify({"error": "The Discord bot is not available."}), 503
    try:
        from utils.error_reports import REPORT_STATUSES, set_error_report_status
    except Exception:
        return jsonify({"error": "Error reports are temporarily unavailable."}), 503
    body = request.get_json(silent=True) or {}
    status = str(body.get("status") or "").strip().lower()
    if status not in REPORT_STATUSES:
        return jsonify({"error": "Choose one of the report review states."}), 400
    user = session.get("user") or {}
    try:
        report = run_on_bot_loop(set_error_report_status(
            code, status, user.get("id"),
            user.get("global_name") or user.get("username"),
            _discord_bot,
        ))
    except Exception:
        return jsonify({"error": "Error reports are temporarily unavailable."}), 503
    if not report:
        return jsonify({"error": "That error report no longer exists."}), 404
    return jsonify({"report": report})


@app.route("/api/staff/error-reports/<code>/incident", methods=["POST"])
@require_auth
@require_csrf
def api_staff_error_report_incident(code):
    """Owner-only: publish a public incident and/or pause its affected target.

    A report is private by default.  Publishing is therefore an explicit owner
    decision, and enabling maintenance also publishes, because the status page
    must never show a paused API or command without its incident notice.
    """
    role = _current_staff_role()
    if role != "owner":
        return jsonify({"error": "Public incidents and maintenance are restricted to the bot owner."}), 403
    if _discord_bot is None:
        return jsonify({"error": "The Discord bot is not available."}), 503
    try:
        from utils import maintenance
        from utils.error_reports import (
            DEFAULT_REPORT_SEVERITY,
            REPORT_SEVERITIES,
            get_error_report_item,
            public_incident_label,
            set_error_report_incident,
        )
        from ..api_maintenance import api_targets
    except Exception:
        return jsonify({"error": "Error reports are temporarily unavailable."}), 503

    body = request.get_json(silent=True) or {}
    requested_public = body.get("public_notice")
    if requested_public is not None and not isinstance(requested_public, bool):
        return jsonify({"error": "The public notice flag must be true or false."}), 400
    severity = str(body.get("severity") or "").strip().lower()
    if severity and severity not in REPORT_SEVERITIES:
        return jsonify({"error": "Choose minor, major, or critical severity."}), 400
    raw_maintenance = body.get("maintenance")
    if raw_maintenance is not None and not isinstance(raw_maintenance, dict):
        return jsonify({"error": "The maintenance change is malformed."}), 400
    maintenance_change = raw_maintenance or {}
    maintenance_enabled = bool(maintenance_change.get("enabled"))
    kind = str(maintenance_change.get("kind") or "").strip().lower() if maintenance_change else ""
    key = str(maintenance_change.get("key") or "").strip() if maintenance_change else ""
    if maintenance_enabled and (kind not in {"api", "command"} or not key or len(key) > 160):
        return jsonify({"error": "Choose an API or command to pause."}), 400

    user = session.get("user") or {}
    actor = user.get("id")
    actor_name = user.get("global_name") or user.get("username")

    async def apply():
        item = await get_error_report_item(code, _discord_bot)
        if item is None:
            raise LookupError("That error report no longer exists.")
        if item["report"].get("classification") == "user_error" and (
            maintenance_enabled or requested_public
        ):
            raise ValueError(
                "This is a user error, so it is support context only and cannot be published or put into maintenance."
            )
        resuming = bool(maintenance_change) and not maintenance_enabled
        if (
            requested_public is False
            and not resuming
            and item.get("maintenance_kind")
            and item.get("maintenance_key")
        ):
            raise ValueError("Resume the linked maintenance target before removing the public notice.")

        target_kind = None
        target_key = None
        if maintenance_enabled:
            await maintenance.ensure_loaded(_discord_bot)
            snapshot = maintenance.snapshot(_discord_bot, api_targets(app))
            if kind == "command":
                if not any(row["name"] == key for row in snapshot["commands"]):
                    raise LookupError("That command does not exist on the bot.")
            else:
                if not any(row["endpoint"] == key for row in snapshot["apis"]):
                    raise LookupError("That API endpoint does not exist.")
            target_kind, target_key = kind, key
            exception = item["report"].get("exception") or {}
            summary = str(item["report"].get("summary") or "").strip()
            reason = summary or str(exception.get("name") or "Service incident")
            reason = reason[:maintenance.MAX_REASON]
            await maintenance.set_maintenance(
                kind, key, True, reason, actor, _discord_bot, report_code=item["code"],
            )
            try:
                item = await set_error_report_incident(
                    item["code"],
                    public_notice=True,
                    severity=severity or item.get("severity") or DEFAULT_REPORT_SEVERITY,
                    maintenance_enabled=True,
                    maintenance_kind=target_kind,
                    maintenance_key=target_key,
                    staff_id=actor,
                    staff_name=actor_name,
                    bot=_discord_bot,
                )
            except Exception:
                # Do not leave an API or command paused with no incident record.
                await maintenance.set_maintenance(kind, key, False, actor=actor, bot=_discord_bot)
                raise
        elif maintenance_change:
            # A disable request can name the target, but the report's stored
            # link is authoritative so a stale dashboard cannot unpause another
            # target by accident.
            target_kind = item.get("maintenance_kind") or (kind or None)
            target_key = item.get("maintenance_key") or (key or None)
            if target_kind and target_key:
                await maintenance.set_maintenance(
                    target_kind, target_key, False, actor=actor, bot=_discord_bot,
                )
            item = await set_error_report_incident(
                item["code"],
                public_notice=item.get("public_notice") if requested_public is None else requested_public,
                severity=severity or item.get("severity") or DEFAULT_REPORT_SEVERITY,
                maintenance_enabled=False,
                maintenance_kind=target_kind,
                maintenance_key=target_key,
                staff_id=actor,
                staff_name=actor_name,
                bot=_discord_bot,
            )
        else:
            item = await set_error_report_incident(
                item["code"],
                public_notice=requested_public if requested_public is not None else bool(item.get("public_notice")),
                severity=severity or item.get("severity") or DEFAULT_REPORT_SEVERITY,
                maintenance_enabled=None,
                staff_id=actor,
                staff_name=actor_name,
                bot=_discord_bot,
            )

        if item is None:
            raise LookupError("That error report no longer exists.")
        item["public_state"] = public_incident_label(item.get("status"))
        return item

    try:
        report = run_on_bot_loop(apply())
    except LookupError as exc:
        return jsonify({"error": str(exc)}), 404
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 409
    except Exception:
        return jsonify({"error": "The incident could not be updated."}), 502
    return jsonify({"report": report})


@app.route("/api/staff/error-reports/<code>", methods=["DELETE"])
@require_auth
@require_csrf
def api_staff_error_report_delete(code):
    role = _current_staff_role()
    if role not in _REPORT_DELETE_ROLES:
        return jsonify({"error": "Deleting an error report is restricted to the owner and Head Admins."}), 403
    if _discord_bot is None:
        return jsonify({"error": "The Discord bot is not available."}), 503
    try:
        from utils.error_reports import delete_error_report
    except Exception:
        return jsonify({"error": "Error reports are temporarily unavailable."}), 503
    try:
        deleted = run_on_bot_loop(delete_error_report(code, _discord_bot))
    except Exception:
        return jsonify({"error": "Error reports are temporarily unavailable."}), 503
    if not deleted:
        return jsonify({"error": "That error report no longer exists."}), 404
    return jsonify({"deleted": True, "code": str(code or "").strip().upper()})


_GUILD_MANAGEMENT_ROLES = {"owner", "head_admin"}


def _require_guild_management_role():
    role = _current_staff_role()
    if role not in _GUILD_MANAGEMENT_ROLES:
        return None, (jsonify({"error": "Guild management is restricted to the owner and Head Admins."}), 403)
    if _discord_bot is None:
        return None, (jsonify({"error": "The Discord bot is not available."}), 503)
    return role, None


@app.route("/api/staff/guilds")
@require_auth
def api_staff_guilds():
    role, error = _require_guild_management_role()
    if error:
        return error
    try:
        from utils.moderation.manager import BlacklistManager
        manager = BlacklistManager()
        if not manager._loaded:
            run_on_bot_loop(manager.load())
        blacklisted = {str(entry["id"]): entry for entry in manager.get_guild_entries()}
        result = []
        for guild in sorted(_discord_bot.guilds, key=lambda item: item.name.casefold()):
            owner_id = str(getattr(guild, "owner_id", "") or "")
            bot_member = getattr(guild, "me", None)
            avatar_asset = getattr(bot_member, "guild_avatar", None) if bot_member else None
            banner_asset = getattr(bot_member, "guild_banner", None) if bot_member else None
            entry = blacklisted.get(str(guild.id))
            icon = getattr(guild, "icon", None)
            result.append({
                "id": str(guild.id),
                "name": guild.name,
                "icon_url": str(icon.url) if icon else None,
                "owner_id": owner_id or None,
                "owner_name": (getattr(guild.owner, "global_name", None) or getattr(guild.owner, "name", None)) if getattr(guild, "owner", None) else f"User {owner_id}" if owner_id else "Unknown owner",
                "member_count": int(getattr(guild, "member_count", 0) or 0),
                "channel_count": len(getattr(guild, "channels", ()) or ()),
                "created_at": guild.created_at.isoformat() if getattr(guild, "created_at", None) else None,
                "bot_avatar_url": str(avatar_asset.url) if avatar_asset else None,
                "bot_banner_url": str(banner_asset.url) if banner_asset else None,
                "profile_name": getattr(bot_member, "display_name", None) if bot_member else None,
                "blacklisted": entry is not None,
                "blacklist_reason": entry.get("reason") if entry else None,
                "bot_permissions": [
                    {"name": flag, "label": flag.replace("_", " ").title(), "granted": bool(getattr(getattr(bot_member, "guild_permissions", None), flag, False))}
                    for flag in __import__("discord").Permissions.VALID_FLAGS
                ] if bot_member else [],
                "role_count": len(getattr(guild, "roles", ()) or ()),
                "category_count": sum(1 for channel in getattr(guild, "channels", ()) if getattr(channel, "type", None) == __import__("discord").ChannelType.category),
            })
        return jsonify({"guilds": result, "count": len(result), "role": role})
    except Exception:
        return jsonify({"error": "Guild information is temporarily unavailable."}), 503


@app.route("/api/staff/guilds/<guild_id>/blacklist", methods=["POST"])
@require_auth
@require_csrf
def api_staff_guild_blacklist(guild_id):
    role, error = _require_guild_management_role()
    if error:
        return error
    if not guild_id.isdigit() or _discord_bot.get_guild(int(guild_id)) is None:
        return jsonify({"error": "That guild is not currently available to the bot."}), 404
    body = request.get_json(silent=True) or {}
    action = body.get("action")
    reason = str(body.get("reason", "")).strip()
    if action not in {"add", "remove"}:
        return jsonify({"error": "Choose add or remove for the blacklist action."}), 400
    if action == "add" and not reason:
        return jsonify({"error": "Enter a reason before blacklisting this guild."}), 400
    if len(reason) > 1000:
        return jsonify({"error": "Blacklist reason must be 1,000 characters or fewer."}), 400
    try:
        from utils.moderation.manager import BlacklistManager
        manager = BlacklistManager()
        # Adding only writes the entry: the dashboard then pauses each feature one
        # request at a time through the lockdown route below, so the person doing
        # it sees progress and a summary. Removing gives the saved features back.
        changed = run_on_bot_loop(
            manager.add_guild(
                int(guild_id),
                reason=reason,
                added_by=int(session["user"]["id"]),
                bot=_discord_bot,
                lockdown=False,
            )
            if action == "add" else manager.remove_guild(int(guild_id), bot=_discord_bot)
        )
        if not changed:
            return jsonify({"error": "The guild blacklist could not be changed."}), 409
        return jsonify({"ok": True, "blacklisted": action == "add"})
    except Exception:
        return jsonify({"error": "The guild blacklist could not be changed."}), 503


@app.route("/api/staff/guilds/<guild_id>/blacklist/lockdown", methods=["POST"])
@require_auth
@require_csrf
def api_staff_guild_lockdown(guild_id):
    """Pause one feature of an already-blacklisted guild.

    The dashboard calls this once per step, in the order it shows them, so each
    request reports its own outcome. A step that fails is named in the summary
    instead of hiding behind one opaque success, and it never removes the
    blacklist entry: the server stays blocked either way.
    """
    role, error = _require_guild_management_role()
    if error:
        return error
    if not guild_id.isdigit() or _discord_bot.get_guild(int(guild_id)) is None:
        return jsonify({"error": "That guild is not currently available to the bot."}), 404
    body = request.get_json(silent=True) or {}
    step = str(body.get("step", "")).strip()
    try:
        from utils.moderation.manager import BlacklistManager
        from utils.guild_lockdown import FEATURE_STEPS
        if step not in FEATURE_STEPS:
            return jsonify({"error": "Choose a valid blacklist lockdown step."}), 400
        manager = BlacklistManager()
        if not manager._loaded:
            run_on_bot_loop(manager.load())
        if manager.get_guild_entry(int(guild_id)) is None:
            return jsonify({"error": "Blacklist this guild before pausing its features."}), 409
        report = run_on_bot_loop(
            manager.lockdown(int(guild_id), steps=[step], bot=_discord_bot)
        )
        if not report:
            return jsonify({"error": "That guild is not blacklisted, so nothing was paused."}), 409
        return jsonify({"ok": True, **report[0], "blacklisted": True})
    except Exception:
        return jsonify({"error": "That feature could not be paused."}), 503


@app.route("/api/staff/guilds/<guild_id>/profile/reset", methods=["POST"])
@require_auth
@require_csrf
def api_staff_reset_guild_profile(guild_id):
    role, error = _require_guild_management_role()
    if error:
        return error
    if not guild_id.isdigit() or _discord_bot.get_guild(int(guild_id)) is None:
        return jsonify({"error": "That guild is not currently available to the bot."}), 404
    if not DISCORD_BOT_TOKEN:
        return jsonify({"error": "The Discord bot token is not configured."}), 503
    response = discord_request(
        "PATCH",
        f"{DISCORD_API}/guilds/{int(guild_id)}/members/@me",
        headers={"Authorization": f"Bot {DISCORD_BOT_TOKEN}", "Content-Type": "application/json"},
        json={"nick": None, "bio": None, "avatar": None, "banner": None, "display_name_font_id": None, "display_name_effect_id": None, "display_name_colors": None},
        timeout=10,
    )
    if response.status_code not in (200, 204):
        return jsonify({"error": "Discord rejected the guild profile reset.", "details": response.text[:250]}), 502
    try:
        if getattr(_discord_bot, "cxn", None):
            run_on_bot_loop(_discord_bot.cxn.execute("DELETE FROM guild_profiles WHERE guild_id = $1", int(guild_id)))
        conn = sqlite_connect()
        try:
            if conn:
                conn.execute("DELETE FROM guild_profiles WHERE guild_id = ?", (int(guild_id),))
                conn.commit()
        finally:
            if conn:
                conn.close()
    except Exception:
        return jsonify({"error": "Discord profile was reset, but stored style settings could not be cleared."}), 503
    return jsonify({"ok": True})


@app.route("/api/staff/guilds/<guild_id>/moderation-notice", methods=["POST"])
@require_auth
@require_csrf
def api_staff_moderation_notice(guild_id):
    role, error = _require_guild_management_role()
    if error:
        return error
    if not guild_id.isdigit():
        return jsonify({"error": "Invalid guild ID."}), 400
    guild = _discord_bot.get_guild(int(guild_id))
    if guild is None:
        return jsonify({"error": "That guild is not currently available to the bot."}), 404
    body = request.get_json(silent=True) or {}
    notice = str(body.get("message", "")).strip()
    if not notice or len(notice) > 1500:
        return jsonify({"error": "A moderation notice is required (up to 1,500 characters)."}), 400
    async def send_notice():
        owner = guild.owner or await _discord_bot.fetch_user(int(guild.owner_id))
        view = discord.ui.LayoutView(timeout=None)
        container = discord.ui.Container(
            discord.ui.TextDisplay(content="# Official moderation notice\n**Niko Moderation Team** · Formal server communication"),
            discord.ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small),
            discord.ui.TextDisplay(content=f"### Server\n**{guild.name}** · `{guild.id}`"),
            discord.ui.TextDisplay(content=f"### Notice\n{notice}"),
            discord.ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small),
            discord.ui.TextDisplay(content="Please review this notice and contact the Niko support team if you need clarification."),
            accent_colour=discord.Colour(0xC8A882),
        )
        view.add_item(container)
        await owner.send(view=view, allowed_mentions=discord.AllowedMentions.none())
        return str(owner.id)
    try:
        import discord
        owner_id = run_on_bot_loop(send_notice())
        return jsonify({"ok": True, "recipient_id": owner_id})
    except Exception:
        return jsonify({"error": "The moderation notice could not be delivered to the guild owner."}), 502


@app.route("/api/staff/guilds/<guild_id>/invite", methods=["POST"])
@require_auth
@require_csrf
def api_staff_guild_invite(guild_id):
    role, error = _require_guild_management_role()
    if error:
        return error
    if not guild_id.isdigit():
        return jsonify({"error": "Invalid guild ID."}), 400
    guild = _discord_bot.get_guild(int(guild_id))
    if guild is None:
        return jsonify({"error": "That guild is not currently available to the bot."}), 404
    async def create_invite():
        channels = sorted(guild.text_channels, key=lambda channel: (not channel.permissions_for(guild.me).create_instant_invite, channel.position))
        channel = next((item for item in channels if item.permissions_for(guild.me).create_instant_invite), None)
        if channel is None:
            raise PermissionError("The bot does not have permission to create an invite in any text channel.")
        invite = await channel.create_invite(max_age=600, max_uses=1, unique=True, reason="Temporary staff operations invite")
        return {"url": invite.url, "channel": channel.name, "expires_in": 600, "max_uses": 1}
    try:
        return jsonify({"ok": True, **run_on_bot_loop(create_invite())})
    except PermissionError as error:
        return jsonify({"error": str(error)}), 403
    except Exception:
        return jsonify({"error": "Could not create a one-use invite for this guild."}), 502


@app.route("/api/staff/guilds/<guild_id>/leave", methods=["POST"])
@require_auth
@require_csrf
def api_staff_leave_guild(guild_id):
    role, error = _require_guild_management_role()
    if error:
        return error
    if not guild_id.isdigit():
        return jsonify({"error": "Invalid guild ID."}), 400
    guild = _discord_bot.get_guild(int(guild_id))
    if guild is None:
        return jsonify({"error": "That guild is not currently available to the bot."}), 404
    try:
        run_on_bot_loop(guild.leave())
        return jsonify({"ok": True})
    except Exception:
        return jsonify({"error": "The bot could not leave this guild."}), 502


@app.route("/api/staff/blacklist", methods=["GET", "POST"])
@require_auth
def api_staff_blacklist():
    if request.method == "POST":
        if not session.get("csrf_token") or request.headers.get("X-CSRF-Token") != session["csrf_token"]:
            return jsonify({"error": "Invalid request token. Refresh the dashboard and try again."}), 403
    role, error = _require_guild_management_role()
    if error:
        return error
    from utils.moderation.manager import BlacklistManager
    manager = BlacklistManager()
    if not manager._loaded:
        run_on_bot_loop(manager.load())
    if request.method == "GET":
        def serialize_entries(entries):
            return [
                {**entry, "id": str(entry["id"]), "added_by": str(entry["added_by"]) if entry.get("added_by") is not None else None}
                for entry in entries
            ]
        return jsonify({
            "users": serialize_entries(manager.get_user_entries()),
            "guilds": serialize_entries(manager.get_guild_entries()),
        })
    body = request.get_json(silent=True) or {}
    entry_type = body.get("type")
    action = body.get("action")
    raw_id = str(body.get("id", ""))
    reason = str(body.get("reason", "")).strip()
    if entry_type not in {"user", "guild"} or action not in {"add", "remove", "update"} or not raw_id.isdigit():
        return jsonify({"error": "Choose a valid user or guild, action, and numeric ID."}), 400
    if len(reason) > 1000 or (action in {"add", "update"} and not reason):
        return jsonify({"error": "A reason of 1,000 characters or fewer is required."}), 400
    if entry_type == "guild" and action in {"add", "update"} and _discord_bot.get_guild(int(raw_id)) is None:
        return jsonify({"error": "Guild entries can only target guilds currently connected to the bot."}), 404
    try:
        if entry_type == "user":
            changed = run_on_bot_loop(manager.add_user(int(raw_id), reason=reason, added_by=int(session["user"]["id"]))) if action == "add" else run_on_bot_loop(manager.remove_user(int(raw_id))) if action == "remove" else run_on_bot_loop(manager.update_user_reason(int(raw_id), reason))
        else:
            # A guild added here is paused by the dashboard's lockdown steps, so
            # the entry itself is written on its own; removing restores them.
            changed = run_on_bot_loop(manager.add_guild(int(raw_id), reason=reason, added_by=int(session["user"]["id"]), bot=_discord_bot, lockdown=False)) if action == "add" else run_on_bot_loop(manager.remove_guild(int(raw_id), bot=_discord_bot)) if action == "remove" else run_on_bot_loop(manager.update_guild_reason(int(raw_id), reason))
        if not changed:
            return jsonify({"error": "No blacklist change was made. Check whether the entry already exists."}), 409
        return jsonify({"ok": True})
    except Exception:
        return jsonify({"error": "The blacklist could not be updated."}), 503

@app.route("/api/staff/profile", methods=["POST"])
@require_auth
@require_csrf
def api_save_staff_profile():
    role = _current_staff_role()
    if not role:
        return jsonify({"error": "This area is restricted to Niko staff."}), 403
    body = request.get_json(silent=True) or {}
    allowed = {
        "public_bio", "public_banner_url", "public_links", "public_visible",
        "card_theme", "card_accent", "card_show_status", "card_style",
    }
    values = {key: body[key] for key in allowed if key in body}
    if "public_bio" in values and len(str(values["public_bio"] or "")) > 1200:
        return jsonify({"error": "Your public bio must be 1200 characters or fewer."}), 400
    if "card_theme" in values:
        theme = str(values["card_theme"] or "").strip().lower()
        if theme not in {"dark", "light"}:
            return jsonify({"error": "Choose the dark or light card theme."}), 400
        values["card_theme"] = theme
    if "card_accent" in values:
        accent = validate_accent(values["card_accent"])
        if accent is None:
            return jsonify({"error": "Card accent colors use six hex digits, for example C8A882."}), 400
        # An empty accent resets the card to the default brand colour.
        values["card_accent"] = accent or None
    if "card_show_status" in values:
        values["card_show_status"] = 1 if values["card_show_status"] else 0
    if "card_style" in values:
        card_style = str(values["card_style"] or "").strip().lower()
        if card_style not in CARD_STYLES:
            return jsonify({"error": "Choose the compact or full profile card style."}), 400
        values["card_style"] = card_style
    if "public_links" in values:
        raw_links = values["public_links"]
        if not isinstance(raw_links, list) or len(raw_links) > 10:
            return jsonify({"error": "Add no more than 10 profile links."}), 400
        allowed_link_types = {
            "website": "Website", "github": "GitHub", "instagram": "Instagram",
            "x": "X", "tiktok": "TikTok", "youtube": "YouTube",
            "twitch": "Twitch", "bluesky": "Bluesky", "linkedin": "LinkedIn",
            "reddit": "Reddit", "mastodon": "Mastodon", "facebook": "Facebook",
            "discord": "Discord", "other": "Other",
        }
        links = []
        for link in raw_links:
            if not isinstance(link, dict):
                return jsonify({"error": "Each profile link needs a type and URL."}), 400
            link_type = str(link.get("type", "")).strip()
            url = str(link.get("url", "")).strip()
            if link_type not in allowed_link_types:
                return jsonify({"error": "Choose a valid type for each profile link."}), 400
            parsed_url = urlparse(url)
            if not url or len(url) > 2048 or parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
                return jsonify({"error": f"Enter a valid http:// or https:// URL for your {allowed_link_types[link_type]} link."}), 400
            links.append({"type": link_type, "label": allowed_link_types[link_type], "url": url})
        values["public_links"] = json.dumps(links)
    user_id = int(session["user"]["id"])
    if values and _discord_bot is not None and getattr(_discord_bot, "cxn", None):
        async def save_to_bot():
            # Owners can be exposed through OWNER_IDS without having a row in
            # staff_members. Seed that row before applying the profile update.
            await _discord_bot.cxn.execute(
                "INSERT OR IGNORE INTO staff_members (user_id, role, assigned_by, assigned_at) VALUES ($1, $2, $3, $4)",
                user_id, role, user_id, int(time.time()),
            )
            assignments = ", ".join(f"{key} = ${index + 1}" for index, key in enumerate(values))
            params = [*values.values(), user_id]
            await _discord_bot.cxn.execute(
                f"UPDATE staff_members SET {assignments} WHERE user_id = ${len(params)}",
                *params,
            )
            try:
                from cogs.staff.records import sync_member_staff_roles
                guild = _discord_bot.get_guild(SUPPORT_GUILD)
                member = guild.get_member(user_id) if guild else None
                if member:
                    current_role = await _discord_bot.cxn.fetchrow("SELECT role FROM staff_members WHERE user_id = $1", user_id)
                    await sync_member_staff_roles(_discord_bot, member, str(current_role["role"]) if current_role else None)
            except Exception:
                pass
        try:
            run_on_bot_loop(save_to_bot())
            return jsonify({"ok": True})
        except Exception:
            pass

    conn = sqlite_connect()
    try:
        assignments = ", ".join(f"{key} = ?" for key in values)
        if assignments and conn:
            conn.execute(
                "INSERT OR IGNORE INTO staff_members (user_id, role, assigned_by, assigned_at) VALUES (?, ?, ?, ?)",
                (user_id, role, user_id, int(time.time())),
            )
            conn.execute(f"UPDATE staff_members SET {assignments} WHERE user_id = ?", (*values.values(), user_id))
            conn.commit()
    finally:
        if conn:
            conn.close()
    return jsonify({"ok": True})

@app.route("/api/staff/global-profile", methods=["POST"])
@require_auth
@require_csrf
def api_save_global_profile():
    role = _current_staff_role()
    if STAFF_PRIORITY.get(role or "", 0) < STAFF_PRIORITY["graphic_designer"]:
        return jsonify({"error": "Only the Graphic Designer, Head Admin, or owner can change Niko's global profile."}), 403
    body = request.get_json(silent=True) or {}
    avatar_url, banner_url = body.get("avatar_url"), body.get("banner_url")
    if not avatar_url and not banner_url:
        return jsonify({"error": "Provide an avatar or banner URL."}), 400
    pool = getattr(_discord_bot, "cxn", None) if _discord_bot is not None else None
    if pool is None:
        return jsonify({"error": "Niko's global profile needs the bot's database."}), 503
    updated_by = int(session["user"]["id"])

    async def save() -> None:
        # An omitted image keeps whatever is already stored, so the tab can
        # update one field without clearing the other.
        store = pool.documents("global_profile")
        current = await store.read_one({"id": 1}) or {}
        await store.write({
            "id": 1,
            "avatar_url": avatar_url or current.get("avatar_url"),
            "banner_url": banner_url or current.get("banner_url"),
            "updated_by": updated_by,
            "updated_at": time.time(),
        })

    try:
        run_on_bot_loop(save())
    except Exception:
        app.logger.exception("Saving Niko's global profile failed")
        return jsonify({"error": "Niko's global profile could not be saved."}), 503
    # Apply remote media to Discord when the live bot is available.
    if _discord_bot is not None and getattr(_discord_bot, "user", None) is not None:
        try:
            media = {}
            for field, url in (("avatar", avatar_url), ("banner", banner_url)):
                if url:
                    response = req.get(str(url), timeout=12)
                    response.raise_for_status()
                    media[field] = response.content
            awaitable = _discord_bot.user.edit(**media)
            run_on_bot_loop(awaitable)
        except Exception as error:
            return jsonify({"error": f"Profile saved, but Discord rejected the media: {error}"}), 502
    return jsonify({"ok": True})
