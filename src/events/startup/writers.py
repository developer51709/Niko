"""
Startup — data-file writers.
Writes bot_stats.json and commands.json after cogs are loaded.
"""

import os
import json
import datetime

from utils import logging
from utils.prefix_alias import alias_of, is_prefix_alias

#: The version this build reports: the console banner, ``data/bot_stats.json``,
#: the public /status page and the support servers' status panel all read it from
#: here. It matches the newest entry in the website's changelog
#: (``web/src/data/changelog.ts``); bump both in the same change. It lives in this
#: file, rather than a module of its own, because an update applies one area at a
#: time — a new module an area imports is a module production may not have yet.
VERSION = "2.33.0"


def _command_package(record: dict, class_packages: dict[str, str]) -> str | None:
    """The ``cogs.<package>`` that owns a command record."""
    module = str(record.get("module") or "")
    parts = module.split(".")
    if len(parts) >= 2 and parts[0] == "cogs":
        return f"{parts[0]}.{parts[1]}"
    return class_packages.get(str(record.get("cog") or ""))


def _app_command_module(command):
    """The defining module of an app command, or of its first child.

    A pure ``app_commands.Group`` has no callback of its own, so its record
    would otherwise carry an empty module and fall out of the per-cog counts.
    Its children are defined in the same cog package and name that package.
    """
    callback = getattr(command, "callback", None)
    module = getattr(callback, "__module__", None)
    if module:
        return module
    for child in getattr(command, "commands", ()) or ():
        module = _app_command_module(child)
        if module:
            return module
    return None


def _sync_cog_command_counts(bot, public_records: list[dict]) -> None:
    """Set each cog row to the public command count it contributes.

    The registry is the same source as ``bot.command_count``, so counting rows
    from it makes the per-cog values add up to the total. A command belongs to
    its callback's extension package; the cog name is only a fallback when the
    callback has no ``cogs.*`` module.
    """
    rows = getattr(bot, "cog_status", None)
    if not isinstance(rows, list):
        return
    row_names = {
        str(row.get("name")) for row in rows
        if isinstance(row, dict) and row.get("name")
    }
    packages = set(row_names)
    class_packages: dict[str, str] = {}
    for cog in (getattr(bot, "cogs", None) or {}).values():
        module = str(getattr(type(cog), "__module__", "") or "")
        parts = module.split(".")
        if len(parts) >= 2 and parts[0] == "cogs":
            package = f"{parts[0]}.{parts[1]}"
            packages.add(package)
            class_packages[type(cog).__name__] = package
    counts = {name: 0 for name in packages}
    for record in public_records:
        package = _command_package(record, class_packages)
        if package in counts:
            counts[package] += 1
    for row in rows:
        if isinstance(row, dict) and row.get("name") in counts:
            row["commands"] = counts[str(row["name"])]


def write_bot_stats(bot):
    try:
        os.makedirs("data", exist_ok=True)
        user_count = sum(g.member_count or 0 for g in bot.guilds)
        command_count = getattr(bot, "_status_command_count", None)
        if command_count is None:
            try:
                command_count = sum(
                    1 for command in bot.walk_commands()
                    if not is_prefix_alias(command)
                ) + len(bot.tree.get_commands())
            except Exception:
                command_count = 76
        payload = {
            "guild_count":   len(bot.guilds),
            "guild_ids":     [g.id for g in bot.guilds],
            "user_count":    user_count,
            "command_count": command_count,
            "version":       VERSION,
            "uptime_since":  datetime.datetime.utcnow().isoformat(),
        }
        # The dashboard child has no gateway; this record is its fallback
        # identity while the bot child is restarting.  The live bot child API is
        # still preferred, so a changed profile picture reaches the site first.
        user = getattr(bot, "user", None)
        if user is not None:
            try:
                payload["bot_avatar_url"] = str(user.display_avatar.url)
            except Exception:
                payload["bot_avatar_url"] = None
            name = str(getattr(user, "name", "") or "") or None
            payload["bot_name"] = name
            payload["bot_display_name"] = str(getattr(user, "display_name", "") or "") or name
            payload["bot_discriminator"] = str(getattr(user, "discriminator", "") or "") or None
            flags = getattr(user, "public_flags", None)
            try:
                flag_value = int(getattr(flags, "value", flags) or 0)
            except (TypeError, ValueError):
                flag_value = 0
            payload["bot_verified"] = bool(flag_value & (1 << 16))
        with open("data/bot_stats.json", "w") as f:
            json.dump(payload, f)
    except Exception as exc:
        logging.error("Startup", f"Could not write bot_stats.json: {exc}")


def write_commands(bot):
    CATEGORY_MAP = {
        "Economy":     "economy",
        "Casino":      "fun",
        "Music":       "music",
        "Leveling":    "leveling",
        "Moderation":  "moderation",
        "Automod":     "moderation",
        "Admin":       "moderation",
        "Logging":     "moderation",
        "AI":          "ai",
        "Fun":         "fun",
        "Roleplay":    "fun",
        "Utility":     "utility",
        "Info":        "utility",
        "Help":        "utility",
        "System":      "utility",
        "Voicemaster": "utility",
        "Notifier":    "utility",
        "Reminders":   "utility",
        "Tags":        "utility",
        "Giveaway":    "community",
        "Tickets":     "community",
        "Onboarding":  "community",
        "Social":      "community",
        "Polls":       "community",
        "Suggestions": "community",
        "Starboard":   "community",
        "Birthdays":   "community",
        "Highlights":  "community",
    }

    try:
        from discord import Permissions, app_commands
        from discord.ext import commands
        from utils.command_locales import argument_maps, description_map, help_map
        commands_data = []
        hybrid_names = set()
        # Short prefix aliases (`deposit` for `bank deposit`) are not commands of
        # their own: they are folded into the grouped command's alias list below.
        prefix_aliases: dict[str, list[str]] = {}
        internal_cog_names = {"owner", "ownercog", "development", "staff", "staffcog"}

        def is_internal_cog(*values):
            """Keep owner/development-only commands out of public command data."""
            for value in values:
                if not value:
                    continue
                parts = str(value).lower()
                for separator in (".", "/", "\\\\", ":", "-"):
                    parts = parts.replace(separator, " ")
                if any(part.strip() in internal_cog_names for part in parts.split()):
                    return True
            return False

        def command_description(cmd):
            # Command wording lives in the cog's locales; the registry keeps the
            # whole ``{locale: text}`` map so the website can render it in the
            # visitor's language.
            localised = description_map(cmd) or help_map(cmd)
            if localised:
                return localised
            description = (
                getattr(cmd, "description", None)
                or getattr(cmd, "help", None)
                or getattr(getattr(cmd, "callback", None), "__doc__", None)
                or ""
            )
            if isinstance(description, dict):
                description = description.get("en") or next(iter(description.values()), "")
            return str(description or "").strip()

        permission_names = set(Permissions.VALID_FLAGS)

        def text_value(value):
            return str(value).strip() if value is not None else ""

        def parameter_metadata(parameter, localised_args):
            name = getattr(parameter, "display_name", None) or getattr(parameter, "name", None)
            if not name:
                return None
            annotation = getattr(parameter, "annotation", None)
            type_name = getattr(getattr(parameter, "type", None), "name", None)
            if not type_name and annotation is not None:
                type_name = getattr(annotation, "__name__", None) or text_value(annotation)
            description = localised_args.get(text_value(getattr(parameter, "name", None)))
            if description is None:
                description = localised_args.get(text_value(name))
            if description is None:
                description = text_value(getattr(parameter, "description", None))
            return {
                "name": text_value(name),
                "description": description,
                "required": bool(getattr(parameter, "required", False)),
                "type": type_name or "string",
            }

        def command_parameters(cmd):
            params = getattr(cmd, "parameters", None)
            if params is None:
                params = getattr(cmd, "clean_params", {}).values()
            localised_args = argument_maps(cmd)
            return [
                item
                for item in (parameter_metadata(param, localised_args) for param in params)
                if item
            ]

        def command_permissions(cmd):
            required = set()
            default_permissions = getattr(cmd, "default_permissions", None)
            if default_permissions is not None:
                required.update(
                    name for name in permission_names
                    if bool(getattr(default_permissions, name, False))
                )

            # discord.py stores has_permissions/bot_has_permissions decorators
            # as predicate closures on command checks. Inspect the captured
            # permission mappings for both prefix and application commands.
            pending = list(getattr(cmd, "checks", ()) or ())
            visited = set()
            while pending:
                value = pending.pop()
                if id(value) in visited:
                    continue
                visited.add(id(value))
                if isinstance(value, dict):
                    required.update(
                        name for name, enabled in value.items()
                        if name in permission_names and bool(enabled)
                    )
                    pending.extend(value.values())
                elif isinstance(value, (tuple, list, set)):
                    pending.extend(value)
                elif callable(value):
                    for cell in getattr(value, "__closure__", ()) or ():
                        try:
                            pending.append(cell.cell_contents)
                        except ValueError:
                            continue
                    pending.extend((getattr(value, "__defaults__", None) or ()))
                    pending.extend((getattr(value, "__kwdefaults__", None) or {}).values())

            return [name.replace("_", " ").title() for name in sorted(required)]

        def command_aliases(cmd):
            aliases = getattr(cmd, "aliases", None)
            return [text_value(alias) for alias in (aliases or []) if text_value(alias)]

        def command_usage(cmd, command_type, name, parameters):
            if command_type == "context":
                return name
            prefix = "/" if command_type in {"slash", "hybrid"} else "."
            usage = f"{prefix}{name}"
            for parameter in parameters:
                marker = f"<{parameter['name']}>" if parameter["required"] else f"[{parameter['name']}]"
                usage += f" {marker}"
            return usage

        def add_command(cmd, command_type, name, cog_name=None, context_type=None, subcommands=None, module=None):
            # Hidden commands are operator tooling (for example .dmpurge, which
            # only runs in DMs). They must never reach data/commands.json, which
            # is what the public commands page and the command counts read.
            if getattr(cmd, "hidden", False):
                return
            parameters = command_parameters(cmd)
            callback = getattr(cmd, "callback", None)
            commands_data.append({
                "name": name,
                "description": command_description(cmd),
                "category": CATEGORY_MAP.get(cog_name or "Utility", "utility"),
                "type": command_type,
                "cog": text_value(cog_name),
                "module": text_value(module or getattr(callback, "__module__", None)),
                "aliases": command_aliases(cmd),
                "parameters": parameters,
                "permissions": command_permissions(cmd),
                "usage": command_usage(cmd, command_type, name, parameters),
                "subcommands": list(subcommands or []),
                **({"context_type": context_type} if context_type else {}),
            })

        # Prefix and hybrid commands live on the bot rather than the app command
        # tree. Hybrid commands are emitted once with a type of "hybrid" so the
        # website can show both ways to invoke them without duplicating cards.
        for cmd in bot.walk_commands():
            cog = getattr(cmd, "binding", None)
            cog_name = getattr(cmd, "cog_name", None) or (type(cog).__name__ if cog else "Utility")
            name = getattr(cmd, "qualified_name", cmd.name)
            if is_internal_cog(cog_name, getattr(getattr(cmd, "callback", None), "__module__", None)):
                continue
            alias_target = alias_of(cmd)
            if alias_target:
                prefix_aliases.setdefault(alias_target, []).append(cmd.name)
                continue
            if isinstance(cmd, (commands.HybridCommand, commands.HybridGroup)):
                hybrid_names.add(name)
                add_command(cmd, "hybrid", name, cog_name)
            else:
                add_command(cmd, "prefix", name, cog_name)

        def process_app_command(cmd, parent_name=None):
            name = f"{parent_name} {cmd.name}" if parent_name else cmd.name
            binding = getattr(cmd, "binding", None)
            cog_name = type(binding).__name__ if binding else "Utility"
            module = _app_command_module(cmd)
            if is_internal_cog(cog_name, module):
                return
            if isinstance(cmd, app_commands.ContextMenu):
                context_type = getattr(getattr(cmd, "type", None), "name", "message")
                add_command(cmd, "context", name, cog_name, context_type, module=module)
            elif name not in hybrid_names:
                add_command(cmd, "slash", name, cog_name, module=module)

            if isinstance(cmd, app_commands.Group):
                child_names = [getattr(sub, "name", "") for sub in cmd.commands if getattr(sub, "name", "")]
                # Update the group record after recursion so its expandable
                # detail view can list the same children Discord exposes.
                for record in reversed(commands_data):
                    if record["name"] == name and record["type"] == "slash":
                        record["subcommands"] = child_names
                        break
                for sub in cmd.commands:
                    process_app_command(sub, parent_name=name)

        for cmd in bot.tree.get_commands():
            process_app_command(cmd)

        # Show the shortcuts on the card they belong to, the way the help dialog
        # already renders aliases, instead of as extra prefix-only entries.
        for record in commands_data:
            short_names = prefix_aliases.get(record["name"])
            if short_names:
                record["aliases"] = list(dict.fromkeys(
                    [*(record.get("aliases") or []), *short_names]
                ))

        commands_data.sort(key=lambda x: (x["category"], x["type"], x["name"]))

        internal_command_names = set()

        def collect_internal_command_names(command, qualified_name=None):
            binding = getattr(command, "binding", None) or getattr(command, "cog", None)
            callback = getattr(command, "callback", None)
            cog_name = getattr(command, "cog_name", None)
            if is_internal_cog(
                cog_name,
                type(binding).__name__ if binding is not None else None,
                getattr(callback, "__module__", None),
            ):
                name = qualified_name or getattr(command, "qualified_name", None) or getattr(command, "name", None)
                if name:
                    internal_command_names.add(str(name))
                    internal_command_names.add(str(getattr(command, "name", name)))

        try:
            for command in bot.walk_commands():
                collect_internal_command_names(command)
        except Exception:
            pass

        def collect_internal_app_names(command, parent_name=None):
            name = getattr(command, "name", None)
            if not name:
                return
            qualified_name = f"{parent_name} {name}" if parent_name else str(name)
            collect_internal_command_names(command, qualified_name)
            for child in getattr(command, "commands", []) or []:
                collect_internal_app_names(child, qualified_name)

        try:
            for command in bot.tree.get_commands():
                collect_internal_app_names(command)
        except Exception:
            pass

        legacy_internal_names = {
            "ownerhelp", "setpfp", "setbanner", "setusername", "setstatus", "setactivity",
            "load", "unload", "reload", "restart", "shutdown", "sync", "eval", "servers",
            "serverinvite", "announce", "dev01", "shardinfo", "shardstats", "shardhealth",
            "blacklist", "blacklist info", "blacklist reason", "blacklist add", "blacklist remove",
            "premium", "premium add", "premium remove", "premium list",
            "devhelp", "devload", "devunload", "devreload", "devping", "devlatency",
            "devuptime", "devmem", "devtasks", "devguild", "devchannels", "devroles",
            "devmembers", "deveval", "devexec", "devsay", "devshutdown", "syncemojis",
            "replaceemojis", "appemojis", "emojistatus", "staff", "staff help", "staff manage",
        }
        public_records = [
            command for command in commands_data
            if command.get("name")
            and command.get("name") not in internal_command_names
            and str(command["name"]).lower() not in legacy_internal_names
        ]
        public_command_count = len(public_records)
        bot._status_command_count = public_command_count
        _sync_cog_command_counts(bot, public_records)

        os.makedirs("data", exist_ok=True)
        with open("data/commands.json", "w") as f:
            json.dump(commands_data, f)

        try:
            stats_path = "data/bot_stats.json"
            if os.path.exists(stats_path):
                with open(stats_path) as f:
                    stats = json.load(f)
                stats["command_count"] = public_command_count
                with open(stats_path, "w") as f:
                    json.dump(stats, f)
        except Exception:
            pass

        logging.success("Startup", f"Exported {len(commands_data)} command(s) to data/commands.json")
    except Exception as exc:
        logging.error("Startup", f"Could not write commands.json: {exc}")
