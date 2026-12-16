"""Per-cog command counts count the same public commands as the total."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from events.startup import loader, writers  # noqa: E402


class _CogA:
    pass


class _CogB:
    pass


_CogA.__module__ = "cogs.demo.a"
_CogB.__module__ = "cogs.demo.b"


class _Command:
    def __init__(self, name, cog=None, *, hidden=False, binding=None, children=(), callback=None, extras=None):
        self.name = name
        self.cog = cog
        self.hidden = hidden
        self.binding = binding
        self.commands = list(children)
        self.callback = callback
        self.extras = extras or {}
        self.qualified_name = name


def _callback(module="cogs.demo.a"):
    def callback():
        pass

    callback.__module__ = module
    return callback


def _demo_bot():
    cog_a, cog_b = _CogA(), _CogB()
    callback = _callback()
    hidden = _Command("staff", cog=cog_a, hidden=True, callback=callback)
    shortcut = _Command("shortcut", cog=cog_a, hidden=True, callback=callback, extras={"prefix_alias_of": "alpha"})
    alpha = _Command("alpha", cog=cog_a, callback=callback)
    beta = _Command("beta", cog=cog_b, callback=callback)
    child = _Command("sub", callback=callback)
    group = _Command("group", binding=None, callback=callback, children=[child])
    bot = SimpleNamespace(
        cogs={"a": cog_a, "b": cog_b},
        walk_commands=lambda: [alpha, beta, hidden, shortcut],
        tree=SimpleNamespace(get_commands=lambda: [group]),
    )
    return bot, cog_a, cog_b


def test_loader_counts_every_cog_and_nested_app_command():
    bot, _, _ = _demo_bot()

    # alpha, beta, group and its child sub = 4. Hidden and alias entries do not count.
    assert loader._count_commands(bot, "cogs.demo") == 4
    assert loader._count_commands(bot, "cogs.staff") == 0


def test_group_record_gets_its_module_from_a_child():
    child = SimpleNamespace(callback=_callback("cogs.demo.a"))
    group = SimpleNamespace(commands=[child])

    assert writers._app_command_module(group) == "cogs.demo.a"


def test_registry_sync_makes_cog_rows_add_up_to_the_total():
    bot, _, _ = _demo_bot()
    bot.cog_status = [
        {"name": "cogs.demo", "state": "loaded", "commands": 1},
        {"name": "cogs.staff", "state": "loaded", "commands": 1},
    ]
    records = [
        {"name": "alpha", "module": "cogs.demo.a", "cog": "CogA"},
        {"name": "group", "module": "cogs.demo.a", "cog": "Utility"},
        {"name": "group sub", "module": "cogs.demo.b", "cog": "Utility"},
        {"name": "beta", "module": "cogs.demo.b", "cog": "CogB"},
    ]

    writers._sync_cog_command_counts(bot, records)

    assert sum(row["commands"] for row in bot.cog_status) == len(records)
    assert bot.cog_status[0]["commands"] == 4
    assert bot.cog_status[1]["commands"] == 0
