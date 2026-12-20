"""The split onboarding commands and the guided ``/onboarding setup`` wizard."""

from __future__ import annotations

import asyncio
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import discord  # noqa: E402
from discord.ext import commands  # noqa: E402

from cogs.onboarding import cog as onboarding_cog  # noqa: E402
from cogs.onboarding import views, wizard  # noqa: E402
from utils.command_localization import apply_command_localizations  # noqa: E402
from utils.onboarding.config import OnboardingConfig  # noqa: E402


class _Guild:
    id = 99
    name = "Test Server"
    preferred_locale = "en"

    def get_role(self, _role_id):
        return None

    def get_channel(self, _channel_id):
        return None


class _Response:
    def __init__(self):
        self.sent = []
        self.edited = []
        self.modal = None

    async def send_message(self, *args, **kwargs):
        self.sent.append((args, kwargs))

    async def edit_message(self, *args, **kwargs):
        self.edited.append((args, kwargs))

    async def send_modal(self, modal):
        self.modal = modal


class _Interaction:
    def __init__(self, author):
        self.user = author
        self.guild = _Guild()
        self.response = _Response()
        self.channel = None
        self.message = None
        self.client = types.SimpleNamespace(add_view=lambda *a, **k: None)


def _author():
    return types.SimpleNamespace(
        id=7, guild_permissions=types.SimpleNamespace(manage_guild=True),
    )


def _wizard(cfg=None):
    cfg = cfg or OnboardingConfig()
    author = _author()
    state = wizard.build_wizard_state(cfg)
    view = wizard.OnboardingWizard(99, _Guild(), author, state, cfg)
    return view, _Interaction(author)


def _texts(item) -> list[str]:
    out = []
    for child in getattr(item, "children", []) or []:
        if isinstance(child, str):
            continue
        content = getattr(child, "content", None)
        if isinstance(content, str):
            out.append(content)
        out.extend(_texts(child))
    return out


def _actions(item) -> list[str]:
    actions = []
    for child in getattr(item, "children", []) or []:
        if isinstance(child, str):
            continue
        action = getattr(child, "action", None)
        if action:
            actions.append(action)
        actions.extend(_actions(child))
    return actions


def test_onboarding_commands_are_split_and_hybrid():
    bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())

    async def add_cog():
        await bot.add_cog(onboarding_cog.Onboarding(bot))

    asyncio.run(add_cog())
    group = bot.get_command("onboarding")
    assert isinstance(group, commands.HybridGroup)
    expected = ("setup", "welcome", "goodbye", "rules", "role-menu", "autoroles", "captcha")
    subcommands = {command.name: command for command in group.commands}
    assert set(subcommands) == set(expected)
    for name in expected:
        command = subcommands[name]
        assert isinstance(command, commands.HybridCommand), name
        assert command.app_command is not None, name
        assert command.description, name

    app_group = next(c for c in bot.tree.get_commands() if c.name == "onboarding")
    assert [c.name for c in app_group.commands] == list(expected)
    apply_command_localizations(bot.tree)
    payload = app_group.to_dict(bot.tree)
    assert payload["description_localizations"]["de"]
    for option in payload["options"]:
        assert option["description_localizations"]["de"], option["name"]


def test_every_wizard_step_renders_inside_discords_budget():
    cfg = OnboardingConfig(
        welcome_channel=5,
        goodbye_channel=6,
        rules_text="Be nice",
        rules_role_id=7,
        autorole_ids=[8, 9],
        bot_autorole_ids=[10],
        captcha_enabled=True,
        captcha_mode="web",
        captcha_channel_id=11,
        captcha_panel_message_id=12,
        role_menus={"x": {"name": "roles", "options": [{"role_id": 1, "label": "A"}]}},
    )
    for step in ("intro",) + wizard.STEPS + ("done",):
        view, _ = _wizard(cfg)
        view.state.step = step
        if step == "done":
            view.state.report = ["saved"]
        view._build()
        body = "\n".join(_texts(view))
        assert body.strip(), f"{step} rendered no text"
        assert len(body) < 4000, f"{step} renders {len(body)} characters"
        if step in wizard.STEPS:
            actions = _actions(view)
            assert "skip" in actions, f"{step} has no skip button"


def test_intro_keeps_the_onboarding_overflow_menu():
    view, _ = _wizard()
    payload = view.to_components()
    overflow_items = [
        item
        for row in payload[0]["components"]
        if row["type"] == 1
        for child in row["components"]
        if child["type"] == 25
        for group in child["groups"]
        for item in group["components"]
    ]
    assert any(item.get("custom_id") == "onboarding:open_role_menus" for item in overflow_items)
    assert any(item.get("style") == 3 and item["url"].endswith("/docs") for item in overflow_items)
    assert any(item.get("style") == 3 and item["url"].endswith("/discord") for item in overflow_items)


def test_wizard_saves_chosen_steps_and_skips_drafts(monkeypatch):
    cfg = OnboardingConfig()
    saved = {"cfg": cfg}

    async def get_config(_guild_id):
        return saved["cfg"]

    async def update_config(_guild_id, new_cfg):
        saved["cfg"] = new_cfg

    monkeypatch.setattr(wizard, "get_config", get_config)
    monkeypatch.setattr(wizard, "update_config", update_config)

    view, interaction = _wizard(cfg)
    asyncio.run(view.handle(interaction, "start"))
    assert view.state.step == "welcome"

    select = wizard._WizardChannelSelect(view, "welcome_channel")
    select._values = [types.SimpleNamespace(id=5)]
    asyncio.run(select.callback(interaction))
    assert view.state.welcome_channel == 5
    asyncio.run(view.handle(interaction, "next"))
    assert saved["cfg"].welcome_channel == 5
    assert view.state.step == "goodbye"

    # A skipped step must not write its draft.
    select = wizard._WizardChannelSelect(view, "goodbye_channel")
    select._values = [types.SimpleNamespace(id=6)]
    asyncio.run(select.callback(interaction))
    asyncio.run(view.handle(interaction, "skip"))
    assert saved["cfg"].goodbye_channel is None
    assert view.state.goodbye_channel is None

    role_select = wizard._WizardRulesRoleSelect(view)
    role_select._values = [types.SimpleNamespace(id=7)]
    asyncio.run(role_select.callback(interaction))
    asyncio.run(view.handle(interaction, "next"))
    assert saved["cfg"].rules_role_id == 7

    autoroles = wizard._WizardAutoroleSelect(
        view, "autorole_ids", "wizard_autoroles_placeholder",
    )
    autoroles._values = [types.SimpleNamespace(id=8), types.SimpleNamespace(id=9)]
    asyncio.run(autoroles.callback(interaction))
    asyncio.run(view.handle(interaction, "next"))
    assert saved["cfg"].autorole_ids == [8, 9]

    asyncio.run(view.handle(interaction, "skip"))  # role menus
    mode = wizard._WizardCaptchaModeSelect(view)
    mode._values = ["web"]
    asyncio.run(mode.callback(interaction))
    asyncio.run(view.handle(interaction, "captcha_toggle"))
    asyncio.run(view.handle(interaction, "next"))
    assert saved["cfg"].captcha_enabled is True
    assert saved["cfg"].captcha_mode == "web"
    assert view.state.step == "done"
    assert len(view.state.report) == 4


def test_wizard_modal_submit_refreshes_the_wizard(monkeypatch):
    cfg = OnboardingConfig()
    saved = {"cfg": cfg}

    async def get_config(_guild_id):
        return saved["cfg"]

    async def update_config(_guild_id, new_cfg):
        saved["cfg"] = new_cfg

    monkeypatch.setattr(views, "get_config", get_config)
    monkeypatch.setattr(views, "update_config", update_config)
    monkeypatch.setattr(wizard, "get_config", get_config)
    monkeypatch.setattr(wizard, "update_config", update_config)

    view, interaction = _wizard(cfg)
    view.state.step = "welcome"
    view._build()
    asyncio.run(view.handle(interaction, "welcome_message"))
    modal = interaction.response.modal
    assert isinstance(modal, views.WelcomeMessageModal)
    assert modal.wizard is view

    modal.title_input._value = "Welcome"
    modal.desc_input._value = "Hello there"
    modal.image_input._value = ""
    modal.color_picker._value = 0x112233
    asyncio.run(modal.on_submit(interaction))

    assert saved["cfg"].welcome_title == "Welcome"
    assert saved["cfg"].welcome_description == "Hello there"
    assert saved["cfg"].welcome_color == 0x112233
    assert interaction.response.edited, "the wizard message was not refreshed"


def test_focused_setup_views_render_and_are_guarded():
    cfg = OnboardingConfig(
        welcome_channel=5, welcome_title="Welcome",
        goodbye_channel=6, goodbye_title="Bye",
        rules_text="Be nice", rules_role_id=7,
    )
    author = _author()
    for cls in (views.WelcomeSetupView, views.GoodbyeSetupView, views.RulesSetupView):
        view = cls(99, author, cfg)
        assert _texts(view), cls.__name__
        assert "interaction_check" in cls.__dict__, cls.__name__
        assert view.to_components()[0]["type"] == 17
