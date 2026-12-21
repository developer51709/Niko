"""Premium server backups: snapshot a Discord server and restore it later.

Creating and updating a backup is a Niko Premium perk. Restoring a backup is
**not** gated: an owner whose server was deleted, nuked, or taken over by a
compromised account must be able to rebuild from the last backup even after
premium has lapsed or the bot was removed.

A backup keeps the server structure Niko can read (roles, channels and their
permission overwrites, emoji, stickers, the icon), plus Niko's own records for
the server (settings, the custom economy, moderation records). Discord's API
does not let a bot create a new server, so restoration always targets an
existing server where Niko is present and the signed-in member owns or manages
it. Members and old messages cannot be restored; members rejoin with an
invite, and Niko's records come from its own database.
"""

from __future__ import annotations

import base64
import io
import json
import uuid
from datetime import datetime, timezone

import discord

from utils.premium import is_premium

COLLECTION = "guild_backups"

#: How many backups one server may keep.
MAX_BACKUPS_PER_GUILD = 5

#: Image caps keep a snapshot well inside a database document.
MAX_EMOJI_BYTES = 512 * 1024
MAX_STICKER_BYTES = 1024 * 1024
MAX_ICON_BYTES = 1024 * 1024
MAX_TOTAL_ASSET_BYTES = 8 * 1024 * 1024
#: Database records copied into one snapshot, and the whole snapshot, stay
#: inside MongoDB's 16 MB document limit so a large server fails clearly.
MAX_DOCUMENT_BYTES = 4 * 1024 * 1024
MAX_SNAPSHOT_BYTES = 14 * 1024 * 1024

#: Niko's per-server collections copied into a snapshot. Moderation records
#: (``warns``, ``mutes``) and the custom economy are included; financial and
#: account-wide tables are not.
SNAPSHOT_COLLECTIONS = (
    "moderation_config",
    "logging_config",
    "ticket_config",
    "onboarding",
    "starboard_config",
    "booster_config",
    "ai_config",
    "guild_profiles",
    "guild_economy_config",
    "guild_economy_users",
    "guild_economy_lottery",
    "warns",
    "mutes",
)

#: Collections whose rows get a fresh auto-increment id on restore.
AUTO_ID_COLLECTIONS = {"warns", "mutes"}


class PremiumRequiredError(Exception):
    """Raised when a member tries to create or update a backup without premium."""


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0, tzinfo=None).isoformat(sep=" ")


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.b64decode(text.encode("ascii"))


def _safe(value):
    """Make a stored value JSON-safe."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, datetime):
        return value.isoformat(sep=" ")
    if isinstance(value, dict):
        return {str(key): _safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_safe(item) for item in value]
    return str(value)


# ── Capture: Discord objects → JSON records ─────────────────────────────────

def role_record(role) -> dict:
    """One role as a JSON record. @everyone and managed roles are not copied."""
    colour = getattr(role, "colour", None)
    return {
        "id": str(getattr(role, "id", "")),
        "name": str(getattr(role, "name", "")),
        "permissions": str(int(getattr(getattr(role, "permissions", None), "value", 0) or 0)),
        "colour": int(getattr(colour, "value", 0) or 0),
        "hoist": bool(getattr(role, "hoist", False)),
        "mentionable": bool(getattr(role, "mentionable", False)),
        "managed": bool(getattr(role, "managed", False)),
        "position": int(getattr(role, "position", 0) or 0),
    }


def _overwrite_record(target, overwrite) -> dict:
    allow, deny = overwrite.pair()
    is_member = hasattr(target, "display_name") or hasattr(target, "roles")
    return {
        "target_type": "member" if is_member else "role",
        "target_id": str(getattr(target, "id", "")),
        "role_name": None if is_member else str(getattr(target, "name", "")),
        "allow": str(int(getattr(allow, "value", 0) or 0)),
        "deny": str(int(getattr(deny, "value", 0) or 0)),
    }


def _channel_kind(channel) -> str:
    kind = getattr(getattr(channel, "type", None), "name", None)
    if kind in ("text", "news"):
        return "text"
    if kind in ("voice", "stage"):
        return "voice" if kind == "voice" else "stage"
    if kind == "category":
        return "category"
    if kind == "forum":
        return "forum"
    return "text"


def channel_record(channel) -> dict:
    """One channel or category as a JSON record, with its overwrites."""
    overwrites = []
    for target, overwrite in (getattr(channel, "overwrites", None) or {}).items():
        try:
            overwrites.append(_overwrite_record(target, overwrite))
        except Exception:
            continue
    category = getattr(channel, "category", None)
    if category is None and _channel_kind(channel) == "category":
        category = channel
    return {
        "id": str(getattr(channel, "id", "")),
        "name": str(getattr(channel, "name", "")),
        "kind": _channel_kind(channel),
        "category": getattr(category, "name", None),
        "position": int(getattr(channel, "position", 0) or 0),
        "topic": getattr(channel, "topic", None),
        "nsfw": bool(getattr(channel, "nsfw", False)),
        "slowmode_delay": getattr(channel, "slowmode_delay", None),
        "bitrate": getattr(channel, "bitrate", None),
        "user_limit": getattr(channel, "user_limit", None),
        "overwrites": overwrites,
    }


async def capture_snapshot(bot, guild) -> dict:
    """Read a live server and Niko's records into a snapshot document."""
    snapshot = {
        "version": 1,
        "captured_at": _utcnow_iso(),
        "guild": {
            "id": str(guild.id),
            "name": str(getattr(guild, "name", "")),
            "description": getattr(guild, "description", None),
        },
        "icon": None,
        "roles": [],
        "channels": [],
        "emojis": [],
        "stickers": [],
        "skipped": [],
        "documents": {},
    }
    assets_bytes = 0

    icon = getattr(guild, "icon", None)
    if icon is not None:
        try:
            raw = await icon.read()
            if len(raw) <= MAX_ICON_BYTES:
                snapshot["icon"] = _b64(raw)
                assets_bytes += len(raw)
            else:
                snapshot["skipped"].append({"kind": "icon", "reason": "too large"})
        except Exception:
            snapshot["skipped"].append({"kind": "icon", "reason": "could not be read"})

    roles = list(getattr(guild, "roles", []) or [])
    roles.sort(key=lambda role: int(getattr(role, "position", 0) or 0))
    for role in roles:
        if getattr(role, "is_default", lambda: False)() or getattr(role, "managed", False):
            continue
        snapshot["roles"].append(role_record(role))

    channels = list(getattr(guild, "channels", []) or [])
    channels.sort(key=lambda ch: int(getattr(ch, "position", 0) or 0))
    for channel in channels:
        snapshot["channels"].append(channel_record(channel))

    for emoji in list(getattr(guild, "emojis", []) or []):
        name = getattr(emoji, "name", "")
        try:
            raw = await emoji.read()
        except Exception:
            snapshot["skipped"].append({"kind": "emoji", "name": name, "reason": "could not be read"})
            continue
        if len(raw) > MAX_EMOJI_BYTES or assets_bytes + len(raw) > MAX_TOTAL_ASSET_BYTES:
            snapshot["skipped"].append({"kind": "emoji", "name": name, "reason": "too large"})
            continue
        assets_bytes += len(raw)
        snapshot["emojis"].append({
            "name": name,
            "animated": bool(getattr(emoji, "animated", False)),
            "data": _b64(raw),
        })

    for sticker in list(getattr(guild, "stickers", []) or []):
        name = getattr(sticker, "name", "")
        try:
            raw = await sticker.read()
        except Exception:
            snapshot["skipped"].append({"kind": "sticker", "name": name, "reason": "could not be read"})
            continue
        if len(raw) > MAX_STICKER_BYTES or assets_bytes + len(raw) > MAX_TOTAL_ASSET_BYTES:
            snapshot["skipped"].append({"kind": "sticker", "name": name, "reason": "too large"})
            continue
        assets_bytes += len(raw)
        snapshot["stickers"].append({
            "name": name,
            "description": str(getattr(sticker, "description", "") or ""),
            "tags": str(getattr(sticker, "tags", "") or ""),
            "data": _b64(raw),
        })

    pool = getattr(bot, "cxn", None)
    if pool is not None:
        document_bytes = 0
        for collection in SNAPSHOT_COLLECTIONS:
            try:
                rows = await pool.documents(collection).read({"guild_id": int(guild.id)})
            except Exception:
                continue
            if not rows:
                continue
            safe_rows = [_safe(dict(row)) for row in rows]
            encoded = len(json.dumps(safe_rows, ensure_ascii=False))
            if document_bytes + encoded > MAX_DOCUMENT_BYTES:
                snapshot["skipped"].append({
                    "kind": "records",
                    "name": collection,
                    "reason": "too large for a backup",
                })
                continue
            document_bytes += encoded
            snapshot["documents"][collection] = safe_rows

    if len(json.dumps(snapshot, ensure_ascii=False)) > MAX_SNAPSHOT_BYTES:
        raise ValueError("This server's backup is too large to store.")
    return snapshot


def snapshot_summary(snapshot: dict) -> dict:
    """Counts shown on the dashboard backup cards."""
    documents = snapshot.get("documents") or {}
    return {
        "roles": len(snapshot.get("roles") or []),
        "channels": len(snapshot.get("channels") or []),
        "emojis": len(snapshot.get("emojis") or []),
        "stickers": len(snapshot.get("stickers") or []),
        "documents": sum(len(rows or []) for rows in documents.values()),
        "collections": sorted(documents),
        "skipped": len(snapshot.get("skipped") or []),
    }


# ── Storage ─────────────────────────────────────────────────────────────────

def _parse_snapshot(row: dict) -> dict:
    snapshot = row.get("snapshot")
    if isinstance(snapshot, str):
        try:
            snapshot = json.loads(snapshot or "{}")
        except (TypeError, ValueError):
            snapshot = {}
    return snapshot if isinstance(snapshot, dict) else {}


def _parse_summary(row: dict) -> dict:
    summary = row.get("summary")
    if isinstance(summary, str):
        try:
            summary = json.loads(summary or "{}")
        except (TypeError, ValueError):
            summary = {}
    return summary if isinstance(summary, dict) else {}


def backup_view(row: dict, *, with_snapshot: bool = False) -> dict:
    """A backup row as the API returns it."""
    view = {
        "backup_id": str(row.get("backup_id", "")),
        "guild_id": str(row.get("guild_id", "")),
        "owner_id": str(row.get("owner_id", "")),
        "guild_name": row.get("guild_name") or "",
        "label": row.get("label") or "",
        "summary": _parse_summary(row),
        "created_at": str(row.get("created_at") or ""),
        "updated_at": str(row.get("updated_at") or ""),
    }
    if with_snapshot:
        view["snapshot"] = _parse_snapshot(row)
    return view


async def list_backups(pool, *, owner_id: int | None = None, guild_id: int | None = None) -> list[dict]:
    """Backups for one owner or one server, newest first, without snapshots."""
    query: dict = {}
    if owner_id is not None:
        query["owner_id"] = int(owner_id)
    if guild_id is not None:
        query["guild_id"] = int(guild_id)
    rows = await pool.documents(COLLECTION).read(query)
    rows = sorted(rows, key=lambda row: str(row.get("updated_at") or ""), reverse=True)
    return [backup_view(row) for row in rows]


async def get_backup(pool, backup_id: str) -> dict | None:
    """One backup row including its decoded snapshot."""
    row = await pool.documents(COLLECTION).read_one({"backup_id": str(backup_id)})
    if row is None:
        return None
    return backup_view(row, with_snapshot=True)


async def save_backup(
    pool,
    *,
    backup_id: str,
    guild_id: int,
    owner_id: int,
    guild_name: str,
    label: str,
    snapshot: dict,
) -> dict:
    """Write a complete backup document."""
    now = _utcnow_iso()
    row = await pool.documents(COLLECTION).read_one({"backup_id": str(backup_id)})
    created_at = str((row or {}).get("created_at") or now)
    document = {
        "backup_id": str(backup_id),
        "guild_id": int(guild_id),
        "owner_id": int(owner_id),
        "guild_name": str(guild_name),
        "label": str(label or ""),
        "summary": snapshot_summary(snapshot),
        "snapshot": snapshot,
        "created_at": created_at,
        "updated_at": now,
    }
    await pool.documents(COLLECTION).write(document)
    return backup_view(document)


async def delete_backup(pool, backup_id: str) -> bool:
    deleted = await pool.documents(COLLECTION).delete({"backup_id": str(backup_id)})
    return bool(deleted)


async def create_backup(pool, bot, guild, *, owner_id: int, label: str = "") -> dict:
    """Snapshot a server into a new backup. Requires active premium."""
    if not await is_premium(pool, int(guild.id)):
        raise PremiumRequiredError(
            "Server backups are a Niko Premium perk. Upgrade this server to create backups."
        )
    existing = await list_backups(pool, guild_id=int(guild.id))
    if len(existing) >= MAX_BACKUPS_PER_GUILD:
        raise ValueError(
            f"This server already has {MAX_BACKUPS_PER_GUILD} backups. Delete one before creating another."
        )
    snapshot = await capture_snapshot(bot, guild)
    backup_id = uuid.uuid4().hex[:16]
    return await save_backup(
        pool,
        backup_id=backup_id,
        guild_id=int(guild.id),
        owner_id=int(owner_id),
        guild_name=str(getattr(guild, "name", "")),
        label=label,
        snapshot=snapshot,
    )


async def update_backup(pool, bot, backup: dict, guild, *, label: str | None = None) -> dict:
    """Replace an existing backup with a fresh snapshot. Requires active premium."""
    if not await is_premium(pool, int(guild.id)):
        raise PremiumRequiredError(
            "Server backups are a Niko Premium perk. Upgrade this server to update backups."
        )
    snapshot = await capture_snapshot(bot, guild)
    return await save_backup(
        pool,
        backup_id=str(backup["backup_id"]),
        guild_id=int(guild.id),
        owner_id=int(backup.get("owner_id") or 0),
        guild_name=str(getattr(guild, "name", backup.get("guild_name") or "")),
        label=str(label if label is not None else backup.get("label") or ""),
        snapshot=snapshot,
    )


# ── Restore ─────────────────────────────────────────────────────────────────

def _role_overwrites(overwrites: list[dict], role_ids: dict[str, int]) -> dict:
    """Translate stored overwrites onto the roles created in the target server."""
    result = {}
    for item in overwrites or []:
        if item.get("target_type") != "role":
            continue
        role_id = role_ids.get(str(item.get("role_name") or "").casefold())
        if role_id is None:
            continue
        try:
            allow = discord.Permissions(int(item.get("allow") or 0))
            deny = discord.Permissions(int(item.get("deny") or 0))
        except (TypeError, ValueError):
            continue
        result[role_id] = discord.PermissionOverwrite.from_pair(allow, deny)
    return result


async def _restore_roles(target_guild, snapshot: dict, report: dict) -> dict[str, int]:
    """Recreate roles below the bot's top role; return name → new id map."""
    role_ids: dict[str, int] = {}
    existing = {role.name.casefold(): role for role in target_guild.roles}
    created = []
    records = sorted(
        snapshot.get("roles") or [],
        key=lambda rec: int(rec.get("position") or 0),
    )
    for record in records:
        name = str(record.get("name") or "").strip()
        if not name or record.get("managed"):
            continue
        existing_role = existing.get(name.casefold())
        if existing_role is not None:
            role_ids[name.casefold()] = int(existing_role.id)
            report["roles_skipped"] += 1
            continue
        try:
            role = await target_guild.create_role(
                name=name,
                permissions=discord.Permissions(int(record.get("permissions") or 0)),
                colour=discord.Colour(int(record.get("colour") or 0)),
                hoist=bool(record.get("hoist")),
                mentionable=bool(record.get("mentionable")),
                reason="Server backup restore",
            )
        except Exception as exc:
            report["skipped"].append({"kind": "role", "name": name, "reason": str(exc)[:200]})
            continue
        role_ids[name.casefold()] = int(role.id)
        created.append(role)
        report["roles_created"] += 1
    if len(created) > 1:
        # The source server's absolute positions do not apply to a new server.
        # Rebuild their relative order below the bot's role instead.
        positions = {role: index for index, role in enumerate(created, start=1)}
        try:
            await target_guild.edit_role_positions(positions=positions, reason="Server backup restore")
        except Exception:
            pass
    return role_ids


async def _restore_channels(target_guild, snapshot: dict, role_ids: dict[str, int], report: dict) -> None:
    channels = snapshot.get("channels") or []
    existing = {channel.name.casefold(): channel for channel in target_guild.channels}
    categories = {
        name: channel
        for name, channel in existing.items()
        if _channel_kind(channel) == "category"
    }
    # Categories first, so channels can be placed inside them.
    for record in channels:
        if record.get("kind") != "category":
            continue
        name = str(record.get("name") or "").strip()
        if not name or name.casefold() in categories:
            continue
        try:
            category = await target_guild.create_category(
                name=name,
                overwrites=_role_overwrites(record.get("overwrites"), role_ids),
                reason="Server backup restore",
            )
        except Exception as exc:
            report["skipped"].append({"kind": "category", "name": name, "reason": str(exc)[:200]})
            continue
        categories[name.casefold()] = category
        report["categories_created"] += 1

    for record in channels:
        kind = record.get("kind") or "text"
        if kind == "category":
            continue
        name = str(record.get("name") or "").strip()
        if not name or name.casefold() in existing:
            report["channels_skipped"] += 1
            continue
        category_name = record.get("category")
        category = categories.get(str(category_name).casefold()) if category_name else None
        overwrites = _role_overwrites(record.get("overwrites"), role_ids)
        try:
            if kind in ("voice", "stage"):
                creator = target_guild.create_stage_channel if kind == "stage" else target_guild.create_voice_channel
                kwargs = {
                    "name": name,
                    "overwrites": overwrites,
                    "category": category,
                    "reason": "Server backup restore",
                }
                if record.get("bitrate"):
                    kwargs["bitrate"] = int(record["bitrate"])
                if record.get("user_limit"):
                    kwargs["user_limit"] = int(record["user_limit"])
                await creator(**kwargs)
            elif kind == "forum" and hasattr(target_guild, "create_forum_channel"):
                await target_guild.create_forum_channel(
                    name=name,
                    topic=record.get("topic") or "",
                    overwrites=overwrites,
                    category=category,
                    reason="Server backup restore",
                )
            else:
                kwargs = {
                    "name": name,
                    "overwrites": overwrites,
                    "category": category,
                    "reason": "Server backup restore",
                }
                if record.get("topic"):
                    kwargs["topic"] = str(record["topic"])[:1024]
                if record.get("nsfw") is not None:
                    kwargs["nsfw"] = bool(record["nsfw"])
                if record.get("slowmode_delay"):
                    kwargs["slowmode_delay"] = int(record["slowmode_delay"])
                await target_guild.create_text_channel(**kwargs)
        except Exception as exc:
            report["skipped"].append({"kind": kind, "name": name, "reason": str(exc)[:200]})
            continue
        existing[name.casefold()] = True
        report["channels_created"] += 1


async def _restore_assets(target_guild, snapshot: dict, report: dict) -> None:
    for item in snapshot.get("emojis") or []:
        name = str(item.get("name") or "").strip()
        try:
            raw = _unb64(item.get("data") or "")
            await target_guild.create_custom_emoji(
                name=name, image=raw, reason="Server backup restore"
            )
        except Exception as exc:
            report["skipped"].append({"kind": "emoji", "name": name, "reason": str(exc)[:200]})
            continue
        report["emojis_created"] += 1

    for item in snapshot.get("stickers") or []:
        name = str(item.get("name") or "").strip()
        tags = str(item.get("tags") or "").strip() or "backup"
        emoji = tags.split(",")[0].strip() or "🙂"
        try:
            raw = _unb64(item.get("data") or "")
            filename = "sticker.gif" if raw[:6] in (b"GIF87a", b"GIF89a") else "sticker.png"
            if b"{" in raw[:16] and b"\"" in raw[:64]:
                filename = "sticker.json"  # Lottie sticker
            await target_guild.create_sticker(
                name=name,
                description=(str(item.get("description") or "")[:100] or "Restored sticker"),
                emoji=emoji,
                file=discord.File(io.BytesIO(raw), filename=filename),
                reason="Server backup restore",
            )
        except Exception as exc:
            report["skipped"].append({"kind": "sticker", "name": name, "reason": str(exc)[:200]})
            continue
        report["stickers_created"] += 1


async def _restore_documents(pool, target_guild, snapshot: dict, report: dict) -> None:
    documents = snapshot.get("documents") or {}
    for collection, rows in documents.items():
        for row in rows or []:
            if not isinstance(row, dict):
                continue
            document = {key: value for key, value in row.items() if key != "_id"}
            document["guild_id"] = int(target_guild.id)
            if collection in AUTO_ID_COLLECTIONS:
                document.pop("id", None)
                # A repeated restore must not duplicate the same warning or
                # mute row; skip a record that already exists on the target.
                try:
                    existing_rows = await pool.documents(collection).read(
                        {"guild_id": int(target_guild.id)}
                    )
                except Exception:
                    existing_rows = []
                if any(
                    {key: value for key, value in row.items() if key not in ("_id", "id")}
                    == {key: value for key, value in document.items() if key != "id"}
                    for row in existing_rows
                ):
                    continue
            try:
                await pool.documents(collection).write(document)
            except Exception as exc:
                report["skipped"].append({
                    "kind": "record",
                    "name": collection,
                    "reason": str(exc)[:200],
                })
                continue
            report["records_restored"] += 1


async def restore_backup(pool, bot, backup: dict, target_guild) -> dict:
    """Restore a backup into an existing server where Niko is present.

    Premium is deliberately **not** checked here: a server owner must be able
    to rebuild after a loss even without a new subscription.
    """
    snapshot = _parse_snapshot(backup)
    report = {
        "target_guild_id": str(target_guild.id),
        "roles_created": 0,
        "roles_skipped": 0,
        "categories_created": 0,
        "channels_created": 0,
        "channels_skipped": 0,
        "emojis_created": 0,
        "stickers_created": 0,
        "records_restored": 0,
        "icon_restored": False,
        "skipped": [],
    }

    icon_data = snapshot.get("icon")
    if icon_data:
        try:
            await target_guild.edit(icon=_unb64(icon_data), reason="Server backup restore")
            report["icon_restored"] = True
        except Exception as exc:
            report["skipped"].append({"kind": "icon", "name": "", "reason": str(exc)[:200]})

    role_ids = await _restore_roles(target_guild, snapshot, report)
    await _restore_channels(target_guild, snapshot, role_ids, report)
    await _restore_assets(target_guild, snapshot, report)
    await _restore_documents(pool, target_guild, snapshot, report)
    return report
