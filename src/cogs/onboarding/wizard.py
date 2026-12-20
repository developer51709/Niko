"""The guided ``/onboarding setup`` wizard.

One message walks a server through the onboarding features: welcome message,
goodbye message, rules, automatic roles, role menus and human verification.
Every step can be skipped, and choices are saved only when the admin presses
**Save & continue**. Message forms save themselves when their modal is sent.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import discord

from config import links
from config.emojis import get_emoji
from config.links import dashboard_url
from utils import logging
from utils.onboarding.config import format_hex_color
from utils.verification import modes as verification_modes

from .views import (
    CaptchaPanelView,
    CaptchaSetupView,
    GoodbyeMessageModal,
    OpenRoleMenusMenuItem,
    RoleMenuManagerView,
    RulesAcknowledgeView,
    RulesModal,
    WelcomeMessageModal,
    _mode_label,
    _t,
    feedback_view,
    get_config,
    manage_gate,
    update_config,
)

#: The steps the wizard walks, in order. ``intro`` and ``done`` are the two
#: cards outside the numbered steps.
STEPS = ("welcome", "goodbye", "rules", "autoroles", "role_menus", "captcha")

#: Fields that are only drafts until the step is saved.
STEP_FIELDS = {
    "welcome": ("welcome_channel",),
    "goodbye": ("goodbye_channel",),
    "rules": ("rules_role_id",),
    "autoroles": ("autorole_ids", "bot_autorole_ids"),
    "captcha": ("captcha_enabled", "captcha_mode"),
}


@dataclass
class OnboardingWizardState:
    """Everything one onboarding wizard run has decided so far."""

    step: str = "intro"
    welcome_channel: int | None = None
    goodbye_channel: int | None = None
    rules_role_id: int | None = None
    autorole_ids: list[int] = field(default_factory=list)
    bot_autorole_ids: list[int] = field(default_factory=list)
    captcha_enabled: bool = False
    captcha_mode: str = verification_modes.DEFAULT_MODE
    report: list[str] = field(default_factory=list)
    skipped: set[str] = field(default_factory=set)


def build_wizard_state(cfg) -> OnboardingWizardState:
    """Copy the saved onboarding values into a fresh wizard state."""
    return OnboardingWizardState(
        welcome_channel=cfg.welcome_channel,
        goodbye_channel=cfg.goodbye_channel,
        rules_role_id=cfg.rules_role_id,
        autorole_ids=list(cfg.autorole_ids or []),
        bot_autorole_ids=list(cfg.bot_autorole_ids or []),
        captcha_enabled=bool(cfg.captcha_enabled),
        captcha_mode=verification_modes.normalize_mode(cfg.captcha_mode),
    )


# ──────────────────────────────────────────────────
#  SHARED COMPONENTS
# ──────────────────────────────────────────────────

class _WizardButton(discord.ui.Button):
    """One button on the wizard; every action is handled in one place."""

    def __init__(self, wizard: "OnboardingWizard", action: str, *, label: str,
                 style: discord.ButtonStyle, emoji=None, disabled: bool = False):
        super().__init__(label=label, style=style, emoji=emoji, disabled=disabled)
        self.wizard = wizard
        self.action = action

    async def callback(self, interaction: discord.Interaction):
        await self.wizard.handle(interaction, self.action)


class _WizardChannelSelect(discord.ui.ChannelSelect):
    """Picks the channel for one wizard step."""

    def __init__(self, wizard: "OnboardingWizard", field_name: str):
        super().__init__(
            placeholder=_t(wizard.guild, "wizard_channel_placeholder"),
            channel_types=[discord.ChannelType.text, discord.ChannelType.news],
            min_values=1,
            max_values=1,
        )
        self.wizard = wizard
        self.field_name = field_name

    async def callback(self, interaction: discord.Interaction):
        setattr(self.wizard.state, self.field_name, self.values[0].id)
        await self.wizard.refresh(interaction)


class _WizardRulesRoleSelect(discord.ui.RoleSelect):
    """Picks the role that members get after accepting the rules."""

    def __init__(self, wizard: "OnboardingWizard"):
        kwargs = {}
        current = wizard.state.rules_role_id
        if current:
            role = wizard.guild.get_role(current)
            if role is not None:
                kwargs["default_values"] = [role]
        super().__init__(
            placeholder=_t(wizard.guild, "wizard_rules_role_placeholder"),
            min_values=1,
            max_values=1,
            **kwargs,
        )
        self.wizard = wizard

    async def callback(self, interaction: discord.Interaction):
        self.wizard.state.rules_role_id = self.values[0].id
        await self.wizard.refresh(interaction)


class _WizardAutoroleSelect(discord.ui.RoleSelect):
    """Chooses the roles automatically given to members or bots."""

    def __init__(self, wizard: "OnboardingWizard", field_name: str, placeholder_key: str):
        kwargs = {}
        current = getattr(wizard.state, field_name) or []
        roles = []
        for role_id in current[:25]:
            role = wizard.guild.get_role(role_id)
            if role is not None:
                roles.append(role)
        if roles:
            kwargs["default_values"] = roles
        super().__init__(
            placeholder=_t(wizard.guild, placeholder_key),
            min_values=0,
            max_values=25,
            **kwargs,
        )
        self.wizard = wizard
        self.field_name = field_name

    async def callback(self, interaction: discord.Interaction):
        setattr(self.wizard.state, self.field_name, [role.id for role in self.values])
        await self.wizard.refresh(interaction)


class _WizardCaptchaModeSelect(discord.ui.Select):
    """Chooses how members prove they are human."""

    def __init__(self, wizard: "OnboardingWizard"):
        current = verification_modes.normalize_mode(wizard.state.captcha_mode)
        options = [
            discord.SelectOption(
                label=_mode_label(wizard.guild, mode),
                value=mode,
                description=_t(wizard.guild, f"mode_{mode}_description").replace("**", "")[:100],
                default=(mode == current),
            )
            for mode in verification_modes.MODES
        ]
        super().__init__(
            placeholder=_t(wizard.guild, "wizard_captcha_mode_placeholder"),
            options=options,
            min_values=1,
            max_values=1,
        )
        self.wizard = wizard

    async def callback(self, interaction: discord.Interaction):
        self.wizard.state.captcha_mode = verification_modes.normalize_mode(self.values[0])
        await self.wizard.refresh(interaction)


# ──────────────────────────────────────────────────
#  THE WIZARD
# ──────────────────────────────────────────────────

class OnboardingWizard(discord.ui.LayoutView):
    """The single message every step of ``/onboarding setup`` renders into."""

    def __init__(self, guild_id: int, guild: discord.Guild,
                 author: discord.abc.User, state: OnboardingWizardState, cfg):
        super().__init__(timeout=900)
        self.guild_id = guild_id
        self.guild = guild
        self.author = author
        self.state = state
        self.cfg = cfg
        self.message: discord.Message | None = None
        self._saved = self._snapshot()
        self._build()

    # ── permission gate ────────────────────────────

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await manage_gate(interaction, self.author)

    # ── rendering ──────────────────────────────────

    def _header(self, step: str) -> str:
        if step == "intro":
            return _t(self.guild, "wizard_title")
        if step == "done":
            return _t(self.guild, "wizard_done_title")
        names = {
            "welcome": "wizard_welcome_name",
            "goodbye": "wizard_goodbye_name",
            "rules": "wizard_rules_name",
            "autoroles": "wizard_autoroles_name",
            "role_menus": "wizard_role_menus_name",
            "captcha": "wizard_captcha_name",
        }
        return "\n".join((
            _t(self.guild, names[step]),
            _t(self.guild, "wizard_step_label",
               current=STEPS.index(step) + 1, total=len(STEPS)),
        ))

    def _channel_text(self, channel_id: int | None) -> str:
        if channel_id:
            return f"<#{channel_id}>"
        return _t(self.guild, "wizard_not_set")

    def _role_text(self, role_id: int | None) -> str:
        if role_id:
            return f"<@&{role_id}>"
        return _t(self.guild, "wizard_not_set")

    def _roles_text(self, role_ids: list[int] | None) -> str:
        if not role_ids:
            return _t(self.guild, "wizard_no_roles")
        shown = [f"<@&{role_id}>" for role_id in role_ids[:20]]
        if len(role_ids) > 20:
            shown.append("…")
        return ", ".join(shown)

    def _welcome_summary(self) -> str:
        cfg = self.cfg
        message = (
            _t(self.guild, "wizard_set")
            if (cfg.welcome_title or cfg.welcome_description or cfg.welcome_image)
            else _t(self.guild, "wizard_not_set")
        )
        color = format_hex_color(cfg.welcome_color) or _t(self.guild, "wizard_not_set")
        return _t(
            self.guild, "wizard_welcome_summary",
            channel=self._channel_text(self.state.welcome_channel),
            message=message,
            color=color,
        )

    def _goodbye_summary(self) -> str:
        cfg = self.cfg
        message = (
            _t(self.guild, "wizard_set")
            if (cfg.goodbye_title or cfg.goodbye_description or cfg.goodbye_image)
            else _t(self.guild, "wizard_not_set")
        )
        color = format_hex_color(cfg.goodbye_color) or _t(self.guild, "wizard_not_set")
        return _t(
            self.guild, "wizard_goodbye_summary",
            channel=self._channel_text(self.state.goodbye_channel),
            message=message,
            color=color,
        )

    def _rules_summary(self) -> str:
        cfg = self.cfg
        text = (
            _t(self.guild, "wizard_set") if cfg.rules_text
            else _t(self.guild, "wizard_not_set")
        )
        posted = (
            _t(self.guild, "wizard_posted", channel=f"<#{cfg.rules_channel}>")
            if cfg.rules_channel and cfg.rules_message_id
            else _t(self.guild, "wizard_not_set")
        )
        return _t(
            self.guild, "wizard_rules_summary",
            text=text,
            role=self._role_text(self.state.rules_role_id),
            posted=posted,
        )

    def _autoroles_summary(self) -> str:
        return _t(
            self.guild, "wizard_autoroles_summary",
            member_roles=self._roles_text(self.state.autorole_ids),
            bot_roles=self._roles_text(self.state.bot_autorole_ids),
        )

    def _role_menus_summary(self) -> str:
        menus = list((self.cfg.role_menus or {}).values())
        if menus:
            body = "\n".join(
                _t(
                    self.guild, "wizard_menu_line",
                    name=menu.get("name", "?"),
                    count=len(menu.get("options") or []),
                )
                for menu in menus[:8]
            )
        else:
            body = _t(self.guild, "wizard_menus_none")
        return _t(
            self.guild, "wizard_role_menus_summary",
            count=len(menus), menus=body,
        )

    def _captcha_summary(self) -> str:
        mode = verification_modes.normalize_mode(self.state.captcha_mode)
        status = (
            _t(self.guild, "wizard_enabled") if self.state.captcha_enabled
            else _t(self.guild, "wizard_disabled")
        )
        panel = (
            f"<#{self.cfg.captcha_channel_id}>"
            if self.cfg.captcha_channel_id and self.cfg.captcha_panel_message_id
            else _t(self.guild, "wizard_not_set")
        )
        return _t(
            self.guild, "wizard_captcha_summary",
            status=status,
            method=_mode_label(self.guild, mode),
            channel=panel,
        )

    def _nav_row(self, step: str) -> discord.ui.ActionRow:
        items = []
        index = STEPS.index(step)
        if index > 0:
            items.append(_WizardButton(
                self, "back", label=_t(self.guild, "wizard_back"),
                style=discord.ButtonStyle.secondary,
            ))
        items.append(_WizardButton(
            self, "skip", label=_t(self.guild, "wizard_skip"),
            style=discord.ButtonStyle.secondary,
        ))
        items.append(_WizardButton(
            self, "next",
            label=_t(self.guild, "wizard_finish" if step == STEPS[-1] else "wizard_next"),
            style=discord.ButtonStyle.success, emoji=get_emoji("tick"),
        ))
        return discord.ui.ActionRow(*items)

    def _more_menu(self) -> discord.ui.OverflowMenu:
        return discord.ui.OverflowMenu(
            discord.ui.OverflowMenuGroup(
                OpenRoleMenusMenuItem(self.guild_id, self.author, self.guild),
                discord.ui.MenuActionItem(
                    label=_t(self.guild, "overflow_docs"),
                    style=discord.MenuActionItemStyle.link,
                    url=links.DOCS,
                ),
                discord.ui.MenuActionItem(
                    label=_t(self.guild, "overflow_support"),
                    style=discord.MenuActionItemStyle.link,
                    url=links.SUPPORT_SERVER,
                ),
                label=_t(self.guild, "overflow_group_label"),
            )
        )

    def _build(self):
        self.clear_items()
        step = self.state.step
        container = discord.ui.Container(
            discord.ui.TextDisplay(content=self._header(step)),
        )
        if step == "intro":
            container.add_item(discord.ui.TextDisplay(content=_t(self.guild, "wizard_meta")))
        container.add_item(discord.ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small))

        if step == "intro":
            container.add_item(discord.ui.TextDisplay(content=_t(self.guild, "wizard_intro")))
            container.add_item(discord.ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small))
            container.add_item(discord.ui.TextDisplay(content=_t(self.guild, "setup_body")))
            container.add_item(discord.ui.ActionRow(
                _WizardButton(self, "start", label=_t(self.guild, "wizard_start"),
                              style=discord.ButtonStyle.success, emoji=get_emoji("tick")),
                _WizardButton(self, "skip_setup", label=_t(self.guild, "wizard_skip_setup"),
                              style=discord.ButtonStyle.secondary),
                self._more_menu(),
            ))
            container.add_item(discord.ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small))
            container.add_item(discord.ui.TextDisplay(content=_t(
                self.guild, "help_footer",
                support=links.SUPPORT_SERVER, docs=links.DOCS,
            )))

        elif step == "welcome":
            container.add_item(discord.ui.TextDisplay(content=_t(self.guild, "wizard_welcome_body")))
            container.add_item(discord.ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small))
            container.add_item(discord.ui.TextDisplay(content=self._welcome_summary()))
            container.add_item(discord.ui.ActionRow(_WizardChannelSelect(self, "welcome_channel")))
            container.add_item(discord.ui.ActionRow(
                _WizardButton(
                    self, "welcome_message",
                    label=_t(self.guild, "btn_set_welcome_message"),
                    style=discord.ButtonStyle.primary,
                ),
            ))
            container.add_item(self._nav_row(step))

        elif step == "goodbye":
            container.add_item(discord.ui.TextDisplay(content=_t(self.guild, "wizard_goodbye_body")))
            container.add_item(discord.ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small))
            container.add_item(discord.ui.TextDisplay(content=self._goodbye_summary()))
            container.add_item(discord.ui.ActionRow(_WizardChannelSelect(self, "goodbye_channel")))
            container.add_item(discord.ui.ActionRow(
                _WizardButton(
                    self, "goodbye_message",
                    label=_t(self.guild, "btn_set_goodbye_message"),
                    style=discord.ButtonStyle.primary,
                ),
            ))
            container.add_item(self._nav_row(step))

        elif step == "rules":
            container.add_item(discord.ui.TextDisplay(content=_t(self.guild, "wizard_rules_body")))
            container.add_item(discord.ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small))
            container.add_item(discord.ui.TextDisplay(content=self._rules_summary()))
            container.add_item(discord.ui.ActionRow(_WizardRulesRoleSelect(self)))
            container.add_item(discord.ui.ActionRow(
                _WizardButton(
                    self, "rules_text",
                    label=_t(self.guild, "btn_set_rules_text"),
                    style=discord.ButtonStyle.primary,
                ),
                _WizardButton(
                    self, "post_rules",
                    label=_t(self.guild, "btn_post_rules"),
                    style=discord.ButtonStyle.secondary,
                ),
            ))
            container.add_item(self._nav_row(step))

        elif step == "autoroles":
            container.add_item(discord.ui.TextDisplay(content=_t(self.guild, "wizard_autoroles_body")))
            container.add_item(discord.ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small))
            container.add_item(discord.ui.TextDisplay(content=self._autoroles_summary()))
            container.add_item(discord.ui.ActionRow(_WizardAutoroleSelect(
                self, "autorole_ids", "wizard_autoroles_placeholder",
            )))
            container.add_item(discord.ui.ActionRow(_WizardAutoroleSelect(
                self, "bot_autorole_ids", "wizard_bot_autoroles_placeholder",
            )))
            container.add_item(self._nav_row(step))

        elif step == "role_menus":
            container.add_item(discord.ui.TextDisplay(content=_t(self.guild, "wizard_role_menus_body")))
            container.add_item(discord.ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small))
            container.add_item(discord.ui.TextDisplay(content=self._role_menus_summary()))
            container.add_item(discord.ui.ActionRow(
                _WizardButton(
                    self, "open_role_menus",
                    label=_t(self.guild, "wizard_manage_role_menus"),
                    style=discord.ButtonStyle.primary,
                ),
            ))
            container.add_item(self._nav_row(step))

        elif step == "captcha":
            container.add_item(discord.ui.TextDisplay(content=_t(self.guild, "wizard_captcha_body")))
            container.add_item(discord.ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small))
            container.add_item(discord.ui.TextDisplay(content=self._captcha_summary()))
            container.add_item(discord.ui.ActionRow(_WizardCaptchaModeSelect(self)))
            toggle_label = (
                _t(self.guild, "btn_disable_captcha") if self.state.captcha_enabled
                else _t(self.guild, "btn_enable_captcha")
            )
            toggle_style = (
                discord.ButtonStyle.danger if self.state.captcha_enabled
                else discord.ButtonStyle.success
            )
            container.add_item(discord.ui.ActionRow(
                _WizardButton(
                    self, "captcha_toggle", label=toggle_label,
                    style=toggle_style, emoji=get_emoji("lock"),
                ),
                _WizardButton(
                    self, "post_captcha",
                    label=_t(self.guild, "btn_post_verify_panel"),
                    style=discord.ButtonStyle.primary, emoji="📌",
                ),
            ))
            container.add_item(discord.ui.ActionRow(
                _WizardButton(
                    self, "open_captcha",
                    label=_t(self.guild, "btn_configure_captcha"),
                    style=discord.ButtonStyle.secondary, emoji="🔐",
                ),
            ))
            container.add_item(self._nav_row(step))

        else:  # done
            report = "\n".join(self.state.report) or _t(self.guild, "wizard_done_empty")
            container.add_item(discord.ui.TextDisplay(content=_t(
                self.guild, "wizard_done_body", report=report,
            )))
            container.add_item(discord.ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small))
            container.add_item(discord.ui.TextDisplay(content=_t(
                self.guild, "wizard_done_next",
                support=links.SUPPORT_SERVER, docs=links.DOCS,
            )))
            container.add_item(discord.ui.ActionRow(
                discord.ui.Button(
                    label=_t(self.guild, "wizard_dashboard"),
                    style=discord.ButtonStyle.link,
                    url=dashboard_url(self.guild_id),
                ),
                discord.ui.Button(
                    label=_t(self.guild, "overflow_docs"),
                    style=discord.ButtonStyle.link,
                    url=links.DOCS,
                ),
            ))

        if step not in ("intro", "done"):
            container.add_item(discord.ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small))
            container.add_item(discord.ui.TextDisplay(content=_t(self.guild, "wizard_footer")))

        container.accent_colour = discord.Colour(0x5865F2)
        self.add_item(container)

    # ── drafts ─────────────────────────────────────

    def _snapshot(self) -> dict:
        return {
            "welcome_channel": self.state.welcome_channel,
            "goodbye_channel": self.state.goodbye_channel,
            "rules_role_id": self.state.rules_role_id,
            "autorole_ids": list(self.state.autorole_ids),
            "bot_autorole_ids": list(self.state.bot_autorole_ids),
            "captcha_enabled": self.state.captcha_enabled,
            "captcha_mode": self.state.captcha_mode,
        }

    def _commit_current(self) -> None:
        self._saved = self._snapshot()

    def _discard_current(self) -> None:
        for field_name in STEP_FIELDS.get(self.state.step, ()):
            value = self._saved.get(field_name)
            if isinstance(value, list):
                setattr(self.state, field_name, list(value))
            else:
                setattr(self.state, field_name, value)

    # ── actions ────────────────────────────────────

    async def handle(self, interaction: discord.Interaction, action: str):
        if not await manage_gate(interaction, self.author):
            return
        state = self.state

        if action == "start":
            state.step = STEPS[0]
            return await self.refresh(interaction)
        if action == "skip_setup":
            state.step = "done"
            return await self.refresh(interaction)
        if action == "back":
            self._discard_current()
            index = STEPS.index(state.step)
            state.step = STEPS[index - 1] if index > 0 else "intro"
            return await self.refresh(interaction)
        if action == "skip":
            self._discard_current()
            state.skipped.add(state.step)
            return await self._advance(interaction)
        if action == "next":
            try:
                await self._apply(interaction)
            except Exception as error:  # noqa: BLE001 - report, never crash the panel
                logging.warning(
                    "Onboarding",
                    f"{state.step} wizard step failed for {self.guild_id}: {error}",
                )
                return await interaction.response.send_message(
                    view=feedback_view(
                        _t(self.guild, "wizard_error", error=str(error)[:300]), ok=False,
                    ),
                    ephemeral=True,
                )
            self._commit_current()
            return await self._advance(interaction)
        if action == "welcome_message":
            return await interaction.response.send_modal(
                WelcomeMessageModal(
                    self.guild_id, await get_config(self.guild_id),
                    locale=self.guild, wizard=self,
                )
            )
        if action == "goodbye_message":
            return await interaction.response.send_modal(
                GoodbyeMessageModal(
                    self.guild_id, await get_config(self.guild_id),
                    locale=self.guild, wizard=self,
                )
            )
        if action == "rules_text":
            return await interaction.response.send_modal(
                RulesModal(
                    self.guild_id, await get_config(self.guild_id),
                    locale=self.guild, wizard=self,
                )
            )
        if action == "post_rules":
            try:
                return await self._post_rules(interaction)
            except Exception as error:  # noqa: BLE001 - report, never crash the panel
                logging.warning(
                    "Onboarding",
                    f"posting rules failed for {self.guild_id}: {error}",
                )
                return await interaction.response.send_message(
                    view=feedback_view(
                        _t(self.guild, "wizard_error", error=str(error)[:300]), ok=False,
                    ),
                    ephemeral=True,
                )
        if action == "open_role_menus":
            cfg = await get_config(self.guild_id)
            return await interaction.response.send_message(
                view=RoleMenuManagerView(self.guild_id, self.author, cfg, self.guild),
                ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none(),
            )
        if action == "captcha_toggle":
            state.captcha_enabled = not state.captcha_enabled
            return await self.refresh(interaction)
        if action == "open_captcha":
            cfg = await get_config(self.guild_id)
            return await interaction.response.send_message(
                view=CaptchaSetupView(self.guild_id, self.author, self.guild, cfg, self.guild),
                ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none(),
            )
        if action == "post_captcha":
            try:
                return await self._post_captcha_panel(interaction)
            except Exception as error:  # noqa: BLE001 - report, never crash the panel
                logging.warning(
                    "Onboarding",
                    f"posting verification panel failed for {self.guild_id}: {error}",
                )
                return await interaction.response.send_message(
                    view=feedback_view(
                        _t(self.guild, "wizard_error", error=str(error)[:300]), ok=False,
                    ),
                    ephemeral=True,
                )

    async def refresh(self, interaction: discord.Interaction, *, reload_config: bool = False):
        if reload_config:
            self.cfg = await get_config(self.guild_id)
        self._build()
        await interaction.response.edit_message(view=self)

    async def _advance(self, interaction: discord.Interaction):
        index = STEPS.index(self.state.step)
        self.state.step = STEPS[index + 1] if index + 1 < len(STEPS) else "done"
        self._build()
        await interaction.response.edit_message(view=self)

    async def _post_rules(self, interaction: discord.Interaction):
        cfg = await get_config(self.guild_id)
        channel = interaction.channel
        if channel is None:
            raise RuntimeError("no channel to post the rules in")
        cfg.rules_channel = channel.id
        posted = await channel.send(
            view=RulesAcknowledgeView(self.guild_id, cfg=cfg, locale=self.guild)
        )
        cfg.rules_message_id = posted.id
        await update_config(self.guild_id, cfg)
        self.cfg = cfg
        await interaction.response.send_message(
            view=feedback_view(_t(self.guild, "rules_posted")), ephemeral=True,
        )
        message = getattr(interaction, "message", None)
        if message is not None:
            self._build()
            await message.edit(view=self)

    async def _post_captcha_panel(self, interaction: discord.Interaction):
        cfg = await get_config(self.guild_id)
        channel = interaction.channel
        if channel is None:
            raise RuntimeError("no channel to post the verification panel in")
        panel = CaptchaPanelView(self.guild_id, mode=cfg.captcha_mode, locale=self.guild)
        posted = None
        if cfg.captcha_channel_id == channel.id and cfg.captcha_panel_message_id:
            try:
                posted = await channel.fetch_message(cfg.captcha_panel_message_id)
                await posted.edit(view=panel)
            except (discord.HTTPException, AttributeError):
                posted = None
        if posted is None:
            posted = await channel.send(view=panel)
            if cfg.captcha_channel_id and cfg.captcha_panel_message_id and cfg.captcha_channel_id != channel.id:
                old_channel = self.guild.get_channel(cfg.captcha_channel_id)
                if old_channel is not None:
                    try:
                        old_message = await old_channel.fetch_message(cfg.captcha_panel_message_id)
                        await old_message.delete()
                    except (discord.HTTPException, AttributeError):
                        pass
        cfg.captcha_channel_id = channel.id
        cfg.captcha_panel_message_id = posted.id
        await update_config(self.guild_id, cfg)
        self.cfg = cfg
        try:
            interaction.client.add_view(panel, message_id=posted.id)
        except AttributeError:
            pass
        await interaction.response.send_message(
            view=feedback_view(_t(self.guild, "captcha_panel_posted")), ephemeral=True,
        )
        message = getattr(interaction, "message", None)
        if message is not None:
            self._build()
            await message.edit(view=self)

    # ── saving ─────────────────────────────────────

    async def _apply(self, interaction: discord.Interaction) -> None:
        step = self.state.step
        if step == "welcome":
            await self._apply_welcome()
        elif step == "goodbye":
            await self._apply_goodbye()
        elif step == "rules":
            await self._apply_rules()
        elif step == "autoroles":
            await self._apply_autoroles()
        elif step == "captcha":
            await self._apply_captcha()

    async def _apply_welcome(self) -> None:
        cfg = await get_config(self.guild_id)
        cfg.welcome_channel = (
            int(self.state.welcome_channel) if self.state.welcome_channel else None
        )
        await update_config(self.guild_id, cfg)
        self.cfg = cfg
        self.state.report.append(_t(self.guild, "wizard_saved_welcome"))

    async def _apply_goodbye(self) -> None:
        cfg = await get_config(self.guild_id)
        cfg.goodbye_channel = (
            int(self.state.goodbye_channel) if self.state.goodbye_channel else None
        )
        await update_config(self.guild_id, cfg)
        self.cfg = cfg
        self.state.report.append(_t(self.guild, "wizard_saved_goodbye"))

    async def _apply_rules(self) -> None:
        cfg = await get_config(self.guild_id)
        cfg.rules_role_id = (
            int(self.state.rules_role_id) if self.state.rules_role_id else None
        )
        await update_config(self.guild_id, cfg)
        self.cfg = cfg
        self.state.report.append(_t(self.guild, "wizard_saved_rules"))

    async def _apply_autoroles(self) -> None:
        cfg = await get_config(self.guild_id)
        cfg.autorole_ids = [int(role_id) for role_id in self.state.autorole_ids]
        cfg.bot_autorole_ids = [int(role_id) for role_id in self.state.bot_autorole_ids]
        await update_config(self.guild_id, cfg)
        self.cfg = cfg
        self.state.report.append(_t(self.guild, "wizard_saved_autoroles"))

    async def _apply_captcha(self) -> None:
        cfg = await get_config(self.guild_id)
        cfg.captcha_enabled = bool(self.state.captcha_enabled)
        cfg.captcha_mode = verification_modes.normalize_mode(self.state.captcha_mode)
        await update_config(self.guild_id, cfg)
        self.cfg = cfg
        state = (
            _t(self.guild, "wizard_enabled") if self.state.captcha_enabled
            else _t(self.guild, "wizard_disabled")
        )
        self.state.report.append(_t(
            self.guild, "wizard_saved_captcha",
            state=state, mode=_mode_label(self.guild, cfg.captcha_mode),
        ))

    # ── lifecycle ──────────────────────────────────

    async def on_timeout(self):
        if self.message is None:
            return
        try:
            view = discord.ui.LayoutView()
            view.add_item(discord.ui.Container(
                discord.ui.TextDisplay(content=_t(self.guild, "wizard_timeout")),
                accent_colour=discord.Color.greyple(),
            ))
            await self.message.edit(view=view)
        except discord.HTTPException:
            pass


async def open_wizard(guild_id: int, guild: discord.Guild, author):
    """Build a wizard from the saved onboarding config."""
    cfg = await get_config(guild_id)
    state = build_wizard_state(cfg)
    return OnboardingWizard(guild_id, guild, author, state, cfg)


__all__ = [
    "STEPS",
    "OnboardingWizard",
    "OnboardingWizardState",
    "build_wizard_state",
    "open_wizard",
]
