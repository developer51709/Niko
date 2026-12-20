"""The December 2026 Discord components and their bot integration.

Covers the runtime patch for discord.py (Collapsible, Overflow Menu, Menu
Action Item, Color Picker, Thumbnail sizes), including incoming parsing,
``LayoutView.from_message`` round-trips, menu item interaction dispatch, modal
submit values, and the onboarding views that use the new components.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import discord  # noqa: E402
from discord import ui  # noqa: E402
from discord.components import _component_factory  # noqa: E402
from discord.enums import ComponentType, try_enum  # noqa: E402
from discord.ui.view import ViewStore  # noqa: E402
from utils.runtime.components import (  # noqa: E402
    Collapsible,
    CollapsibleItem,
    ColorPicker,
    MenuActionItem,
    MenuActionItemStyle,
    OverflowMenu,
    OverflowMenuGroup,
    ThumbnailSize,
    install_component_patch,
)

assert install_component_patch()


def test_patch_registers_component_types_enums_and_ui_classes():
    assert install_component_patch() is True
    assert try_enum(ComponentType, 24) is ComponentType.collapsible
    assert try_enum(ComponentType, 25) is ComponentType.overflow_menu
    assert try_enum(ComponentType, 26) is ComponentType.menu_action_item
    assert try_enum(ComponentType, 28) is ComponentType.color_picker
    assert isinstance(ComponentType.collapsible, ComponentType)
    assert ui.ColorPicker is ColorPicker
    assert ui.Collapsible is Collapsible
    assert ui.CollapsibleItem is CollapsibleItem
    assert ui.OverflowMenu is OverflowMenu
    assert ui.OverflowMenuGroup is OverflowMenuGroup
    assert ui.MenuActionItem is MenuActionItem
    assert discord.MenuActionItemStyle is MenuActionItemStyle
    assert discord.ThumbnailSize is ThumbnailSize
    assert MenuActionItemStyle.link.value == 3
    assert ThumbnailSize.small.value == 4


def test_color_picker_serializes_inside_label_and_receives_submit_value():
    class ColorModal(ui.Modal, title="Color"):
        def __init__(self):
            super().__init__(custom_id="color_modal")
            self.picker = ColorPicker(
                custom_id="accent", required=False, default=0x123456
            )
            self.add_item(
                ui.Label(text="Accent", description="Pick a color", component=self.picker)
            )

    modal = ColorModal()
    payload = modal.to_dict()
    assert payload["components"] == [
        {
            "type": 18,
            "label": "Accent",
            "component": {
                "type": 28,
                "custom_id": "accent",
                "required": False,
                "default": 0x123456,
            },
            "description": "Pick a color",
        }
    ]

    interaction = SimpleNamespace(data={})
    modal._refresh(
        interaction,
        [
            {
                "type": 18,
                "component": {
                    "type": 28,
                    "id": 2,
                    "custom_id": "accent",
                    "value": 0xAABBCC,
                },
            }
        ],
        {},
    )
    assert modal.picker.value == 0xAABBCC

    modal._refresh(
        interaction,
        [
            {
                "type": 18,
                "component": {
                    "type": 28,
                    "id": 2,
                    "custom_id": "accent",
                    "value": None,
                },
            }
        ],
        {},
    )
    assert modal.picker.value is None

    with pytest.raises(ValueError):
        ColorPicker(custom_id="")
    with pytest.raises(ValueError):
        ColorPicker(default=0x1000000)


def test_overflow_menu_round_trips_and_dispatches_menu_action_items():
    clicked = []

    async def callback(interaction):
        clicked.append(interaction)

    edit = MenuActionItem(label="Edit", custom_id="edit", description="Open editor")
    edit.callback = callback
    docs = MenuActionItem(
        label="Docs", style=MenuActionItemStyle.link, url="https://example.com/docs"
    )
    menu = OverflowMenu(OverflowMenuGroup(edit, docs, label="More"))

    async def scenario():
        view = ui.LayoutView(timeout=None)
        view.add_item(ui.Container(ui.ActionRow(menu, ui.Button(label="B", custom_id="b"))))
        payload = view.to_components()

        overflow = payload[0]["components"][0]["components"][0]
        assert overflow == {
            "type": 25,
            "groups": [
                {
                    "components": [
                        {
                            "type": 26,
                            "label": "Edit",
                            "style": 1,
                            "disabled": False,
                            "custom_id": "edit",
                            "description": "Open editor",
                        },
                        {
                            "type": 26,
                            "label": "Docs",
                            "style": 3,
                            "disabled": False,
                            "url": "https://example.com/docs",
                        },
                    ],
                    "label": "More",
                }
            ],
        }
        assert edit.view is view

        raw = [_component_factory(component) for component in payload]
        restored = ui.LayoutView.from_message(SimpleNamespace(components=raw))
        assert restored.to_components() == payload
        assert [type(item).__name__ for item in restored.walk_children()] == [
            "Container",
            "ActionRow",
            "OverflowMenu",
            "MenuActionItem",
            "MenuActionItem",
            "Button",
        ]

        store = ViewStore(SimpleNamespace())
        store.add_view(view, message_id=555)
        assert (26, "edit") in store._views[555]
        interaction = SimpleNamespace(
            message=SimpleNamespace(id=555),
            data={"component_type": 26, "custom_id": "edit"},
        )
        store.dispatch_view(26, "edit", interaction)
        await asyncio.sleep(0.05)
        assert clicked == [interaction]

    asyncio.run(scenario())

    with pytest.raises(TypeError):
        MenuActionItem(label="Broken", style=MenuActionItemStyle.link)
    with pytest.raises(TypeError):
        MenuActionItem(label="Broken", custom_id="x", url="https://example.com")
    with pytest.raises(ValueError):
        OverflowMenu(*[MenuActionItem(label=str(index)) for index in range(9)])


def test_collapsible_round_trips_with_nested_action_row_and_children():
    button = ui.Button(label="Go", custom_id="go")
    view = ui.LayoutView(timeout=None)
    view.add_item(
        ui.Container(
            Collapsible(
                CollapsibleItem(
                    "Open",
                    [ui.TextDisplay(content="Body"), ui.ActionRow(button)],
                    description="Details",
                    expanded=True,
                ),
                CollapsibleItem("Closed", [ui.Separator()]),
            )
        )
    )

    payload = view.to_components()
    collapsible_json = payload[0]["components"][0]
    assert collapsible_json == {
        "type": 24,
        "items": [
            {
                "label": "Open",
                "components": [
                    {"type": 10, "content": "Body"},
                    {"type": 1, "components": [button.to_component_dict()]},
                ],
                "description": "Details",
                "expanded": True,
            },
            {
                "label": "Closed",
                "components": [{"type": 14, "divider": True, "spacing": 1}],
            },
        ],
    }
    assert button.view is view

    raw = [_component_factory(component) for component in payload]
    assert raw[0].children[0].type is ComponentType.collapsible
    assert raw[0].children[0].items[0].components[0].type is ComponentType.text_display
    restored = ui.LayoutView.from_message(SimpleNamespace(components=raw))
    assert restored.to_components() == payload

    with pytest.raises(TypeError):
        CollapsibleItem(
            "Nested",
            [Collapsible(CollapsibleItem("Inner", [ui.TextDisplay(content="x")]))],
        )
    with pytest.raises(ValueError):
        Collapsible()
    with pytest.raises(ValueError):
        Collapsible(
            *[
                CollapsibleItem(str(index), [ui.TextDisplay(content="x")])
                for index in range(11)
            ]
        )


def test_thumbnail_size_round_trips_through_raw_components_and_message_view():
    default_thumb = ui.Thumbnail("https://example.com/default.png")
    assert default_thumb.size is ThumbnailSize.large_responsive
    assert default_thumb.to_component_dict()["size"] == 0

    thumb = ui.Thumbnail(
        "https://example.com/thumb.png",
        description="Avatar",
        size=ThumbnailSize.medium_responsive,
    )
    view = ui.LayoutView(timeout=None)
    view.add_item(ui.Section(ui.TextDisplay(content="Hello"), accessory=thumb))
    payload = view.to_components()
    assert payload[0]["accessory"]["size"] == 2

    raw = [_component_factory(component) for component in payload]
    assert raw[0].accessory.size is ThumbnailSize.medium_responsive
    restored = ui.LayoutView.from_message(SimpleNamespace(components=raw))
    assert restored.to_components() == payload
    assert restored.children[0].accessory.size is ThumbnailSize.medium_responsive

    with pytest.raises(ValueError):
        ui.Thumbnail("https://example.com/x.png", size=9)


def test_onboarding_modals_and_setup_panel_use_the_new_components():
    from cogs.onboarding import views
    from utils.onboarding.config import OnboardingConfig

    cfg = OnboardingConfig(welcome_color=0x5865F2, goodbye_color=0xED4245)

    welcome = views.WelcomeMessageModal(123, cfg).to_dict()
    welcome_color = welcome["components"][-1]
    assert welcome_color["type"] == 18
    assert welcome_color["component"]["type"] == 28
    assert welcome_color["component"]["custom_id"] == "welcome_color"
    assert welcome_color["component"]["required"] is False
    assert welcome_color["component"]["default"] == 0x5865F2

    goodbye = views.GoodbyeMessageModal(123, cfg).to_dict()
    goodbye_color = goodbye["components"][-1]
    assert goodbye_color["type"] == 18
    assert goodbye_color["component"]["type"] == 28
    assert goodbye_color["component"]["custom_id"] == "goodbye_color"
    assert goodbye_color["component"]["default"] == 0xED4245

    author = SimpleNamespace(id=1, guild_permissions=SimpleNamespace(manage_guild=True))
    setup = views.OnboardingSetupView(123, author)
    setup_payload = setup.to_components()
    overflow_items = [
        item
        for row in setup_payload[0]["components"]
        if row["type"] == 1
        for child in row["components"]
        if child["type"] == 25
        for group in child["groups"]
        for item in group["components"]
    ]
    assert any(item.get("custom_id") == "onboarding:open_role_menus" for item in overflow_items)
    assert any(item.get("style") == 3 and item["url"].endswith("/docs") for item in overflow_items)
    assert any(
        item.get("style") == 3 and item["url"].endswith("/discord") for item in overflow_items
    )
