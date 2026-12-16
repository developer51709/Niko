"""
Startup — cog loader.
Discovers and loads every cog under src/cogs/.

Every cog's outcome is recorded on ``bot.cog_status`` so the website's /status
page can say not just which cogs are loaded but why a missing one is missing:

    loaded       the extension loaded
    maintenance  the module declares ``MAINTENANCE = True``
    disabled     the module declares ``DNL = True`` (do not load)
    failed       importing or loading raised

A module can announce either state without touching this loader:

    MAINTENANCE = True
    MAINTENANCE_REASON = "Rewriting the queue; back on Friday."

``DNL_REASON`` is the older spelling of the same thing for ``DNL``. The record
is a list, not a dict keyed by module, so the page can render it in the order
the cogs were discovered.
"""

import os
import importlib

from utils import logging, maintenance
from utils.prefix_alias import alias_of


#: Names title-casing gets wrong, spelled the way the product spells them.
_LABELS = {
    "ai": "AI",
    "voicemaster": "VoiceMaster",
    "uwulock": "UwU Lock",
    "topgg": "top.gg",
    "pfps": "PFPs",
    "nsfw": "NSFW",
}


def _cog_label(module_name: str) -> str:
    """``cogs.music`` → ``Music``, so the status page reads like a list of names."""
    name = module_name.rsplit(".", 1)[-1]
    if name in _LABELS:
        return _LABELS[name]
    return name.replace("_", " ").title()


def _declare(bot, module_name: str, state: str, reason: str = None, declared: bool = False) -> None:
    """Record one cog's outcome.

    ``declared`` marks a state the module itself asked for (``MAINTENANCE`` or
    ``DNL``). The dashboard can pause and resume a cog, but it must not pretend
    it can override a constant in the source, so those rows stay read-only.
    """
    bot.cog_status.append({
        "name": module_name,
        "label": _cog_label(module_name),
        "state": state,
        "reason": reason or None,
        "commands": 0,
        "declared": declared,
    })


#: Packages whose commands stay out of the public command count.
_INTERNAL_COG_PACKAGES = {"owner", "ownercog", "development", "staff", "staffcog"}


def _cogs_of(bot, module_name: str) -> list:
    """Every loaded cog whose class lives in this extension package."""
    found = []
    for cog in (getattr(bot, "cogs", None) or {}).values():
        module = str(getattr(cog.__class__, "__module__", "") or "")
        if module == module_name or module.startswith(f"{module_name}."):
            found.append(cog)
    return found


def _is_internal_module(module_name: str) -> bool:
    return any(part.lower() in _INTERNAL_COG_PACKAGES for part in module_name.split("."))


def _module_matches(command, module_name: str) -> bool:
    callback = getattr(command, "callback", None)
    module = str(getattr(callback, "__module__", "") or "")
    return module == module_name or module.startswith(f"{module_name}.")


def _count_commands(bot, module_name: str) -> int:
    """How many public commands this cog package registered, for the loaded rows.

    One package can add several cogs (``cogs.utility`` adds 11), and a slash
    group carries its subcommands under the parent command. Walk both trees,
    skip short aliases and hidden operator commands, and keep one entry per
    qualified name so hybrid commands are counted once. Private staff/owner
    packages stay out, because the public command total leaves them out too.
    """
    if _is_internal_module(module_name):
        return 0
    cogs = _cogs_of(bot, module_name)
    if not cogs:
        return 0
    cog_ids = {id(cog) for cog in cogs}

    def lives_here(command) -> bool:
        owner = getattr(command, "cog", None) or getattr(command, "binding", None)
        return (owner is not None and id(owner) in cog_ids) or _module_matches(command, module_name)

    names = set()
    try:
        for command in bot.walk_commands():
            if alias_of(command) or getattr(command, "hidden", False):
                continue
            if lives_here(command):
                names.add(str(getattr(command, "qualified_name", None) or command.name))
    except Exception:
        pass

    def visit(command, parent_name: str, in_package: bool) -> None:
        if getattr(command, "hidden", False):
            return
        name = getattr(command, "name", None)
        if not name:
            return
        qualified = f"{parent_name} {name}" if parent_name else str(name)
        in_package = in_package or lives_here(command)
        if in_package:
            names.add(qualified)
        for child in getattr(command, "commands", ()) or ():
            visit(child, qualified, in_package)

    try:
        for command in bot.tree.get_commands():
            visit(command, "", False)
    except Exception:
        pass
    return len(names)


async def load_cogs(bot):
    logging.info("Startup", "Loading cogs...")
    bot.cog_status: list[dict] = []
    # The owner's pauses come from the database, so a cog the dashboard paused is
    # recorded as maintained (its commands still load and answer with the notice).
    await maintenance.load(bot)
    # The status panel's card toggles are read before any panel can be posted, so
    # the first render already matches the dashboard's switches. The module is
    # imported here rather than at the top of the file because an update applies
    # one area at a time: this loader ships with the bot core, and the module it
    # reads ships with the utilities — a bot-core update must still start on a
    # deployment that has not taken the utilities area yet (the panel then loads
    # the flag itself on its first refresh).
    try:
        from utils import panel_settings

        await panel_settings.load(bot)
    except Exception as exc:
        logging.warning("Panel", f"Panel display settings not loaded: {exc}")

    # Server language overrides are read before any cog answers, so the first
    # reply in a server already uses the language that server picked.
    try:
        from utils import guild_language

        await guild_language.load(bot)
    except Exception as exc:
        logging.warning("Language", f"Server languages not loaded: {exc}")

    for item in os.listdir("./src/cogs"):
        item_path = os.path.join("./src/cogs", item)

        if os.path.isfile(item_path) and item.endswith(".py") and item != "__init__.py":
            module_name = f"cogs.{item[:-3]}"
        elif os.path.isdir(item_path) and os.path.exists(os.path.join(item_path, "__init__.py")):
            module_name = f"cogs.{item}"
        else:
            continue

        try:
            module = importlib.import_module(module_name)

            if getattr(module, "MAINTENANCE", False):
                reason = getattr(module, "MAINTENANCE_REASON", "Under maintenance")
                logging.warning("Startup", f"Skipped cog: {module_name} (maintenance — {reason})")
                _declare(bot, module_name, "maintenance", reason, declared=True)
                continue

            if getattr(module, "DNL", False):
                reason = getattr(module, "DNL_REASON", "No reason provided")
                logging.warning("Startup", f"Skipped cog: {module_name} ({reason})")
                _declare(bot, module_name, "disabled", reason, declared=True)
                continue

            await bot.load_extension(module_name)
            # A cog the owner paused in the dashboard keeps its commands
            # registered so they still answer with the maintenance notice; only
            # the recorded state changes.
            paused = maintenance.entry("cog", module_name)
            _declare(bot, module_name, "maintenance" if paused else "loaded", (paused or {}).get("reason"))
            bot.cog_status[-1]["commands"] = _count_commands(bot, module_name)
            if paused:
                logging.warning("Startup", f"Loaded cog: {module_name} (maintenance — {(paused or {}).get('reason') or 'no reason given'})")
            else:
                logging.success("Startup", f"Loaded cog: {module_name}")

        except Exception as e:
            logging.error("Startup", f"Failed to load cog {module_name}: {e}")
            _declare(bot, module_name, "failed", f"{type(e).__name__}: {e}")
