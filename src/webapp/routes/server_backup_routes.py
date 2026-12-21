"""Dashboard API for Niko Premium server backups.

Creating and updating a backup needs an active premium subscription for the
server the snapshot is taken from. Listing, restoring, and deleting a backup
never check premium: an owner whose server was deleted, nuked, or taken over
must be able to rebuild from the last backup without buying a new term.
"""

from .. import server as _server

globals().update({
    name: value
    for name, value in vars(_server).items()
    if not name.startswith("__")
})

import inspect

from flask import jsonify, request, session

from utils import server_backups as backups
from utils.premium import is_premium

RESTORE_TIMEOUT_SECONDS = 180
CAPTURE_TIMEOUT_SECONDS = 60


def _user_id() -> int | None:
    raw = str(session.get("user", {}).get("id", "")).strip()
    return int(raw) if raw.isdigit() else None


def _pool():
    if _discord_bot is None or not getattr(_discord_bot, "cxn", None):
        return None
    return _discord_bot.cxn


async def _read_recorded_owner(pool, guild_number: int):
    documents = pool.documents("guild_ownership")
    if inspect.isawaitable(documents):
        documents = await documents
    row = documents.read_one({"guild_id": guild_number})
    if inspect.isawaitable(row):
        row = await row
    return row


def _can_access_backup(backup: dict, user_id: int) -> bool:
    """The member who created the backup, or the server's owner.

    When Niko is still in the server, the live owner is authoritative, so a
    former owner loses access after a transfer. When Niko has left, the owner
    recorded at the time of removal keeps the recovery access.
    """
    if int(backup.get("owner_id") or 0) == int(user_id):
        return True
    guild_id = backup.get("guild_id")
    try:
        guild_number = int(guild_id)
    except (TypeError, ValueError):
        return False
    if _discord_bot is not None:
        guild = _discord_bot.get_guild(guild_number)
        if guild is not None:
            return int(getattr(guild, "owner_id", 0) or 0) == int(user_id)
    pool = _pool()
    if pool is not None:
        try:
            row = run_on_bot_loop(_read_recorded_owner(pool, guild_number))
            if row and int(row.get("owner_id") or 0) == int(user_id):
                return True
        except Exception:
            pass
    return False


def _premium_guild_ids(owned_guild_ids: set[int]) -> list[str]:
    pool = _pool()
    if pool is None:
        return []
    active = []
    for guild_id in owned_guild_ids:
        try:
            if run_on_bot_loop(is_premium(pool, int(guild_id))):
                active.append(str(guild_id))
        except Exception:
            continue
    return active


def _error_premium(guild_id) -> tuple:
    return jsonify({
        "error": "Server backups are a Niko Premium perk. Upgrade this server to create or update backups.",
        "premium_required": True,
        "upgrade_url": f"/billing?guild={guild_id}",
    }), 402


@app.route("/api/backups")
@require_auth
def api_list_backups():
    user_id = _user_id()
    if user_id is None:
        return jsonify({"error": "Not authenticated"}), 401
    pool = _pool()
    if pool is None:
        return jsonify({"error": "The bot database is unavailable."}), 503
    try:
        rows = run_on_bot_loop(backups.list_backups(pool))
    except Exception:
        return jsonify({"error": "Backups are unavailable."}), 503
    owned = [row for row in rows if _can_access_backup(row, user_id)]
    installed = set()
    if _discord_bot is not None:
        installed = {int(guild.id) for guild in getattr(_discord_bot, "guilds", [])}
    for row in owned:
        try:
            row["guild_installed"] = int(row.get("guild_id") or 0) in installed
        except (TypeError, ValueError):
            row["guild_installed"] = False
    owned_guild_ids = set()
    for row in owned:
        try:
            guild_number = int(row.get("guild_id") or 0)
        except (TypeError, ValueError):
            continue
        if _discord_bot is not None:
            guild = _discord_bot.get_guild(guild_number)
            if guild is not None and int(getattr(guild, "owner_id", 0) or 0) == int(user_id):
                owned_guild_ids.add(guild_number)
    return jsonify({
        "backups": owned,
        "premium_guild_ids": _premium_guild_ids(owned_guild_ids),
    })


@app.route("/api/guild/<guild_id>/backups", methods=["POST"])
@require_auth
@require_guild_access
@require_csrf
def api_create_guild_backup(guild_id):
    user_id = _user_id()
    if user_id is None:
        return jsonify({"error": "Not authenticated"}), 401
    pool = _pool()
    if pool is None:
        return jsonify({"error": "The bot database is unavailable."}), 503
    try:
        guild_number = int(guild_id)
    except (TypeError, ValueError):
        return jsonify({"error": "Invalid guild ID."}), 400
    guild = _discord_bot.get_guild(guild_number) if _discord_bot is not None else None
    if guild is None:
        return jsonify({"error": "The server is not available."}), 503
    body = request.get_json(silent=True) or {}
    label = str(body.get("label") or "").strip()[:60]
    try:
        backup = run_on_bot_loop(
            backups.create_backup(pool, _discord_bot, guild, owner_id=user_id, label=label),
            timeout=CAPTURE_TIMEOUT_SECONDS,
        )
    except backups.PremiumRequiredError:
        return _error_premium(guild_id)
    except ValueError as error:
        return jsonify({"error": str(error)}), 400
    except Exception:
        return jsonify({"error": "The backup could not be created."}), 503
    backup["guild_installed"] = True
    return jsonify({"ok": True, "backup": backup})


@app.route("/api/backups/<backup_id>/refresh", methods=["POST"])
@require_auth
@require_csrf
def api_refresh_backup(backup_id):
    user_id = _user_id()
    if user_id is None:
        return jsonify({"error": "Not authenticated"}), 401
    pool = _pool()
    if pool is None:
        return jsonify({"error": "The bot database is unavailable."}), 503
    try:
        backup = run_on_bot_loop(backups.get_backup(pool, backup_id))
    except Exception:
        return jsonify({"error": "Backups are unavailable."}), 503
    if backup is None or not _can_access_backup(backup, user_id):
        return jsonify({"error": "Backup not found."}), 404
    guild_number = int(backup.get("guild_id") or 0)
    guild = _discord_bot.get_guild(guild_number) if _discord_bot is not None else None
    if guild is None:
        return jsonify({
            "error": "The original server is not available. Restore this backup into a server instead."
        }), 409
    body = request.get_json(silent=True) or {}
    label = body.get("label")
    try:
        updated = run_on_bot_loop(
            backups.update_backup(
                pool, _discord_bot, backup, guild,
                label=(str(label).strip()[:60] if label is not None else None),
            ),
            timeout=CAPTURE_TIMEOUT_SECONDS,
        )
    except backups.PremiumRequiredError:
        return _error_premium(guild_number)
    except Exception:
        return jsonify({"error": "The backup could not be updated."}), 503
    updated["guild_installed"] = True
    return jsonify({"ok": True, "backup": updated})


@app.route("/api/backups/<backup_id>/restore", methods=["POST"])
@require_auth
@require_csrf
def api_restore_backup(backup_id):
    """Restore a backup into a server the signed-in member manages.

    Deliberately no premium check: recovery must stay available after a server
    is lost, even when the subscription ended with it.
    """
    user_id = _user_id()
    if user_id is None:
        return jsonify({"error": "Not authenticated"}), 401
    pool = _pool()
    if pool is None:
        return jsonify({"error": "The bot database is unavailable."}), 503
    try:
        backup = run_on_bot_loop(backups.get_backup(pool, backup_id))
    except Exception:
        return jsonify({"error": "Backups are unavailable."}), 503
    if backup is None or not _can_access_backup(backup, user_id):
        return jsonify({"error": "Backup not found."}), 404

    body = request.get_json(silent=True) or {}
    target_raw = str(body.get("guild_id") or "").strip()
    if not target_raw.isdigit():
        return jsonify({"error": "Choose a server to restore into."}), 400
    # The target must be a server the member manages and where Niko is present.
    if target_raw not in {str(guild_id) for guild_id in managed_guild_ids()}:
        return jsonify({
            "error": "You need Manage Server permission on the target server, and Niko must be in it."
        }), 403
    target_guild = _discord_bot.get_guild(int(target_raw)) if _discord_bot is not None else None
    if target_guild is None:
        return jsonify({"error": "The target server is not available."}), 503
    try:
        report = run_on_bot_loop(
            backups.restore_backup(pool, _discord_bot, backup, target_guild),
            timeout=RESTORE_TIMEOUT_SECONDS,
        )
    except Exception:
        return jsonify({"error": "The backup could not be restored."}), 503
    return jsonify({"ok": True, "report": report})


@app.route("/api/backups/<backup_id>", methods=["DELETE"])
@require_auth
@require_csrf
def api_delete_backup(backup_id):
    user_id = _user_id()
    if user_id is None:
        return jsonify({"error": "Not authenticated"}), 401
    pool = _pool()
    if pool is None:
        return jsonify({"error": "The bot database is unavailable."}), 503
    try:
        backup = run_on_bot_loop(backups.get_backup(pool, backup_id))
    except Exception:
        return jsonify({"error": "Backups are unavailable."}), 503
    if backup is None or not _can_access_backup(backup, user_id):
        return jsonify({"error": "Backup not found."}), 404
    try:
        run_on_bot_loop(backups.delete_backup(pool, backup_id))
    except Exception:
        return jsonify({"error": "The backup could not be deleted."}), 503
    return jsonify({"ok": True})
