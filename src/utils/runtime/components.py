"""Runtime support for the Discord components added on 2026-12-17.

discord.py 2.7.1 supports Components V2 and the modal components up to
``Checkbox``, but not the four additions Discord shipped after it:

* **Collapsible** (type 24) with its items (label, description, expanded and
  child components)
* **Overflow Menu** (type 25) with groups and **Menu Action Item** (type 26)
* **Color Picker** (type 28), a modal component that lives inside a Label
* the **Thumbnail** ``size`` field (0-4)

This module patches a live discord.py install in place, so cogs can use them
through the normal ``discord.ui`` namespace and the normal ``View`` /
``LayoutView`` / ``Modal`` dispatch.  ``install_component_patch()`` is
idempotent; :mod:`bot` calls it before any cog is imported.

The patches cover both directions:

* outgoing serialisation (``to_components`` / ``to_component_dict``)
* incoming parsing (raw ``discord.components`` classes and ``_component_factory``)
* round-tripping through ``LayoutView.from_message`` / message edits
* interaction dispatch for Menu Action Items (component type 26) and modal
  submit values for Color Pickers
"""

from __future__ import annotations

import copy
import os
from enum import Enum
from typing import Any, Dict, Generator, List, Optional, Sequence, Tuple, TypeVar, Union

import discord
from discord import ui
from discord import components as raw_components
from discord.colour import Colour
from discord.components import Component, UnfurledMediaItem
from discord.enums import ComponentType
from discord.partial_emoji import PartialEmoji, _EmojiTag
from discord.utils import MISSING

__all__ = (
    "Collapsible",
    "CollapsibleItem",
    "ColorPicker",
    "MenuActionItem",
    "MenuActionItemStyle",
    "OverflowMenu",
    "OverflowMenuGroup",
    "ThumbnailSize",
    "install_component_patch",
)

V = TypeVar("V", bound="ui.LayoutView", covariant=True)

_INSTALLED = False
_ORIGINAL_COMPONENT_FACTORY = None
_ORIGINAL_COMPONENT_TO_ITEM = None


class MenuActionItemStyle(Enum):
    """The visual style of a :class:`discord.ui.MenuActionItem`."""

    default = 1
    danger = 2
    link = 3

    def __int__(self) -> int:
        return self.value


class ThumbnailSize(Enum):
    """The size of a :class:`discord.ui.Thumbnail`."""

    large_responsive = 0
    large = 1
    medium_responsive = 2
    medium = 3
    small = 4

    def __int__(self) -> int:
        return self.value


def _coerce_thumbnail_size(value: Any) -> ThumbnailSize:
    if isinstance(value, ThumbnailSize):
        return value
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError("size must be a ThumbnailSize or an int from 0 to 4")
    try:
        return ThumbnailSize(value)
    except ValueError:
        raise ValueError("size must be a ThumbnailSize or an int from 0 to 4") from None


def _coerce_action_style(value: Any) -> MenuActionItemStyle:
    if isinstance(value, MenuActionItemStyle):
        return value
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError("style must be a MenuActionItemStyle or an int from 1 to 3")
    try:
        return MenuActionItemStyle(value)
    except ValueError:
        raise ValueError("style must be a MenuActionItemStyle or an int from 1 to 3") from None


def _coerce_emoji(value: Any) -> Optional[PartialEmoji]:
    if value is None:
        return None
    if isinstance(value, str):
        return PartialEmoji.from_str(value)
    if isinstance(value, _EmojiTag):
        return value._to_partial()
    raise TypeError(
        f"expected emoji to be str, Emoji, or PartialEmoji not {value.__class__.__name__}"
    )


# ──────────────────────────────────────────────────────────────────────────
# Raw components (discord.components)
# ──────────────────────────────────────────────────────────────────────────

class ColorPickerComponent(Component):
    """Represents a Color Picker component from the Discord Bot UI Kit."""

    __slots__: Tuple[str, ...] = ("custom_id", "required", "default", "id")
    __repr_info__ = __slots__

    def __init__(self, data: Dict[str, Any], /) -> None:
        self.custom_id: str = data["custom_id"]
        self.required: bool = data.get("required", True)
        self.default: Optional[int] = data.get("default")
        self.id: Optional[int] = data.get("id")

    @property
    def type(self) -> ComponentType:
        return ComponentType.color_picker

    def to_dict(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "type": self.type.value,
            "custom_id": self.custom_id,
            "required": self.required,
        }
        if self.default is not None:
            payload["default"] = int(self.default)
        if self.id is not None:
            payload["id"] = self.id
        return payload


class _RawMenuActionItem(Component):
    """Represents a Menu Action Item from the Discord Bot UI Kit."""

    __slots__: Tuple[str, ...] = (
        "custom_id",
        "label",
        "style",
        "description",
        "url",
        "emoji",
        "disabled",
        "id",
    )
    __repr_info__ = __slots__

    def __init__(self, data: Dict[str, Any], /) -> None:
        self.id: Optional[int] = data.get("id")
        self.custom_id: Optional[str] = data.get("custom_id")
        self.label: str = data.get("label", "")
        self.style: MenuActionItemStyle = _coerce_action_style(data.get("style", 1))
        self.description: Optional[str] = data.get("description")
        self.url: Optional[str] = data.get("url")
        emoji = data.get("emoji")
        self.emoji: Optional[PartialEmoji] = (
            PartialEmoji.from_dict(emoji) if isinstance(emoji, dict) else None
        )
        self.disabled: bool = data.get("disabled", False)

    @property
    def type(self) -> ComponentType:
        return ComponentType.menu_action_item

    def to_dict(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "type": self.type.value,
            "label": self.label,
            "style": self.style.value,
            "disabled": self.disabled,
        }
        if self.id is not None:
            payload["id"] = self.id
        if self.custom_id is not None:
            payload["custom_id"] = self.custom_id
        if self.description is not None:
            payload["description"] = self.description
        if self.url is not None:
            payload["url"] = self.url
        if self.emoji is not None:
            payload["emoji"] = self.emoji.to_dict()
        return payload


class _RawOverflowMenuGroup:
    """Raw representation of one group inside an Overflow Menu."""

    __slots__ = ("label", "components")
    __repr_info__ = __slots__

    def __init__(self, data: Dict[str, Any], /) -> None:
        self.label: Optional[str] = data.get("label")
        self.components: List[_RawMenuActionItem] = [
            _RawMenuActionItem(item) for item in data.get("components", [])
        ]

    def to_dict(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "components": [item.to_dict() for item in self.components],
        }
        if self.label is not None:
            payload["label"] = self.label
        return payload


class OverflowMenuComponent(Component):
    """Represents an Overflow Menu component from the Discord Bot UI Kit."""

    __slots__: Tuple[str, ...] = ("groups", "id")
    __repr_info__ = __slots__

    def __init__(self, data: Dict[str, Any], state: Any = None, /) -> None:
        self.groups: List[_RawOverflowMenuGroup] = [
            _RawOverflowMenuGroup(group) for group in data.get("groups", [])
        ]
        self.id: Optional[int] = data.get("id")

    @property
    def type(self) -> ComponentType:
        return ComponentType.overflow_menu

    def to_dict(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "type": self.type.value,
            "groups": [group.to_dict() for group in self.groups],
        }
        if self.id is not None:
            payload["id"] = self.id
        return payload


class _RawCollapsibleItem:
    """Raw representation of one Collapsible item."""

    __slots__ = ("label", "description", "expanded", "components")
    __repr_info__ = __slots__

    def __init__(self, data: Dict[str, Any], state: Any = None, /) -> None:
        self.label: str = data.get("label", "")
        self.description: Optional[str] = data.get("description")
        self.expanded: bool = data.get("expanded", False)
        self.components: List[Component] = []
        for child in data.get("components", []):
            component = raw_components._component_factory(child, state)
            if component is not None:
                self.components.append(component)

    def to_dict(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "label": self.label,
            "expanded": self.expanded,
            "components": [component.to_dict() for component in self.components],
        }
        if self.description is not None:
            payload["description"] = self.description
        return payload


class CollapsibleComponent(Component):
    """Represents a Collapsible component from the Discord Bot UI Kit."""

    __slots__: Tuple[str, ...] = ("items", "id")
    __repr_info__ = __slots__

    def __init__(self, data: Dict[str, Any], state: Any = None, /) -> None:
        self.items: List[_RawCollapsibleItem] = [
            _RawCollapsibleItem(item, state) for item in data.get("items", [])
        ]
        self.id: Optional[int] = data.get("id")

    @property
    def type(self) -> ComponentType:
        return ComponentType.collapsible

    def to_dict(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "type": self.type.value,
            "items": [item.to_dict() for item in self.items],
        }
        if self.id is not None:
            payload["id"] = self.id
        return payload


_OriginalThumbnailComponent = raw_components.ThumbnailComponent


class ThumbnailComponent(_OriginalThumbnailComponent):
    """Thumbnail component with the new ``size`` field."""

    __slots__ = ("size",)
    __repr_info__ = _OriginalThumbnailComponent.__repr_info__ + ("size",)

    def __init__(self, data: Dict[str, Any], state: Any = None) -> None:
        super().__init__(data, state)
        self.size: ThumbnailSize = _coerce_thumbnail_size(data.get("size", 0))

    def to_dict(self) -> Dict[str, Any]:
        payload = super().to_dict()
        payload["size"] = self.size.value
        return payload


# ──────────────────────────────────────────────────────────────────────────
# UI items (discord.ui)
# ──────────────────────────────────────────────────────────────────────────

class ColorPicker(ui.Item[V]):
    """A Color Picker modal component.

    Must be placed inside a :class:`discord.ui.Label`.  On modal submit the
    selected RGB integer is available as :attr:`value`, or ``None`` when the
    picker is optional and left empty.
    """

    __item_repr_attributes__ = ("id", "custom_id", "required", "default")

    def __init__(
        self,
        *,
        custom_id: str = MISSING,
        required: bool = True,
        default: Optional[Union[int, Colour]] = None,
        id: Optional[int] = None,
    ) -> None:
        super().__init__()
        self._provided_custom_id = custom_id is not MISSING
        if custom_id is MISSING:
            custom_id = os.urandom(16).hex()
        if not isinstance(custom_id, str):
            raise TypeError(f"expected custom_id to be str not {custom_id.__class__.__name__}")
        if not 1 <= len(custom_id) <= 100:
            raise ValueError("custom_id must be between 1 and 100 characters")

        if default is not None:
            if isinstance(default, Colour):
                default = default.value
            if isinstance(default, bool) or not isinstance(default, int):
                raise TypeError("default must be an RGB integer from 0 to 0xFFFFFF")
            if not 0 <= default <= 0xFFFFFF:
                raise ValueError("default must be between 0 and 0xFFFFFF")

        self._underlying = ColorPickerComponent._raw_construct(
            id=id,
            custom_id=custom_id,
            required=bool(required),
            default=default,
        )
        self._value: Optional[int] = default

    @property
    def id(self) -> Optional[int]:
        return self._underlying.id

    @id.setter
    def id(self, value: Optional[int]) -> None:
        self._underlying.id = value

    @property
    def custom_id(self) -> str:
        return self._underlying.custom_id

    @custom_id.setter
    def custom_id(self, value: str) -> None:
        if not isinstance(value, str):
            raise TypeError("custom_id must be a str")
        if not 1 <= len(value) <= 100:
            raise ValueError("custom_id must be between 1 and 100 characters")
        self._underlying.custom_id = value
        self._provided_custom_id = True

    @property
    def type(self) -> ComponentType:
        return ComponentType.color_picker

    @property
    def required(self) -> bool:
        return self._underlying.required

    @required.setter
    def required(self, value: bool) -> None:
        self._underlying.required = bool(value)

    @property
    def default(self) -> Optional[int]:
        return self._underlying.default

    @default.setter
    def default(self, value: Optional[Union[int, Colour]]) -> None:
        if value is not None:
            if isinstance(value, Colour):
                value = value.value
            if isinstance(value, bool) or not isinstance(value, int):
                raise TypeError("default must be an RGB integer from 0 to 0xFFFFFF")
            if not 0 <= value <= 0xFFFFFF:
                raise ValueError("default must be between 0 and 0xFFFFFF")
        self._underlying.default = value

    @property
    def value(self) -> Optional[int]:
        """Optional[:class:`int`]: The selected RGB color, or ``None``."""
        return self._value

    @property
    def width(self) -> int:
        return 5

    def to_component_dict(self) -> Dict[str, Any]:
        return self._underlying.to_dict()

    def _refresh_component(self, component: ColorPickerComponent) -> None:
        self._underlying = component

    def _handle_submit(self, interaction: Any, data: Dict[str, Any], resolved: Any) -> None:
        self._value = data.get("value")

    def _refresh_state(self, interaction: Any, data: Dict[str, Any]) -> None:
        self._value = data.get("value")

    @classmethod
    def from_component(cls, component: ColorPickerComponent) -> "ColorPicker":
        picker = cls(
            id=component.id,
            custom_id=component.custom_id,
            required=component.required,
            default=component.default,
        )
        picker._value = component.default
        return picker

    def is_dispatchable(self) -> bool:
        return False


class MenuActionItem(ui.Item[V]):
    """One interactive item inside an :class:`OverflowMenuGroup`.

    Non-link items need a ``custom_id`` (one is generated when omitted) and
    send a component interaction to :meth:`callback`; link items need ``url``
    and send no interaction.  Subclass and override :meth:`callback`, or assign
    an async callable to ``item.callback`` after construction.
    """

    __item_repr_attributes__ = (
        "id",
        "label",
        "style",
        "description",
        "disabled",
    )

    def __init__(
        self,
        *,
        label: str,
        custom_id: Optional[str] = None,
        style: Union[MenuActionItemStyle, int] = MenuActionItemStyle.default,
        description: Optional[str] = None,
        url: Optional[str] = None,
        emoji: Optional[Union[str, PartialEmoji]] = None,
        disabled: bool = False,
        id: Optional[int] = None,
    ) -> None:
        super().__init__()
        if not isinstance(label, str):
            raise TypeError("label must be a str")
        if not 1 <= len(label) <= 80:
            raise ValueError("label must be between 1 and 80 characters")
        if description is not None:
            if not isinstance(description, str):
                raise TypeError("description must be a str or None")
            if not 1 <= len(description) <= 100:
                raise ValueError("description must be between 1 and 100 characters")

        style = _coerce_action_style(style)
        if style is MenuActionItemStyle.link:
            if url is None:
                raise TypeError("link-style MenuActionItem requires a url")
            if custom_id is not None:
                raise TypeError("link-style MenuActionItem cannot have a custom_id")
            if not isinstance(url, str) or len(url) > 512:
                raise ValueError("url must be a string of at most 512 characters")
        else:
            if url is not None:
                raise TypeError("url is only valid for link-style MenuActionItems")
            self._provided_custom_id = custom_id is not None
            if custom_id is None:
                custom_id = os.urandom(16).hex()
            if not isinstance(custom_id, str):
                raise TypeError("custom_id must be a str or None")
            if not 1 <= len(custom_id) <= 100:
                raise ValueError("custom_id must be between 1 and 100 characters")

        emoji = _coerce_emoji(emoji)
        self._underlying = _RawMenuActionItem._raw_construct(
            custom_id=custom_id,
            label=label,
            style=style,
            description=description,
            url=url,
            emoji=emoji,
            disabled=bool(disabled),
            id=id,
        )

    @property
    def id(self) -> Optional[int]:
        return self._underlying.id

    @id.setter
    def id(self, value: Optional[int]) -> None:
        self._underlying.id = value

    @property
    def type(self) -> ComponentType:
        return ComponentType.menu_action_item

    @property
    def custom_id(self) -> Optional[str]:
        return self._underlying.custom_id

    @custom_id.setter
    def custom_id(self, value: Optional[str]) -> None:
        if value is not None:
            if not isinstance(value, str):
                raise TypeError("custom_id must be None or str")
            if self.style is MenuActionItemStyle.link:
                raise TypeError("link-style MenuActionItem cannot have a custom_id")
            if not 1 <= len(value) <= 100:
                raise ValueError("custom_id must be between 1 and 100 characters")
        self._underlying.custom_id = value
        self._provided_custom_id = value is not None

    @property
    def label(self) -> str:
        return self._underlying.label

    @label.setter
    def label(self, value: str) -> None:
        if not isinstance(value, str) or not 1 <= len(value) <= 80:
            raise ValueError("label must be between 1 and 80 characters")
        self._underlying.label = value

    @property
    def style(self) -> MenuActionItemStyle:
        return self._underlying.style

    @style.setter
    def style(self, value: Union[MenuActionItemStyle, int]) -> None:
        self._underlying.style = _coerce_action_style(value)

    @property
    def description(self) -> Optional[str]:
        return self._underlying.description

    @description.setter
    def description(self, value: Optional[str]) -> None:
        if value is not None and (not isinstance(value, str) or not 1 <= len(value) <= 100):
            raise ValueError("description must be between 1 and 100 characters")
        self._underlying.description = value

    @property
    def url(self) -> Optional[str]:
        return self._underlying.url

    @url.setter
    def url(self, value: Optional[str]) -> None:
        if value is not None and (not isinstance(value, str) or len(value) > 512):
            raise ValueError("url must be a string of at most 512 characters")
        self._underlying.url = value

    @property
    def emoji(self) -> Optional[PartialEmoji]:
        return self._underlying.emoji

    @emoji.setter
    def emoji(self, value: Optional[Union[str, PartialEmoji]]) -> None:
        self._underlying.emoji = _coerce_emoji(value)

    @property
    def disabled(self) -> bool:
        return self._underlying.disabled

    @disabled.setter
    def disabled(self, value: bool) -> None:
        self._underlying.disabled = bool(value)

    def to_component_dict(self) -> Dict[str, Any]:
        return self._underlying.to_dict()

    def _refresh_component(self, component: _RawMenuActionItem) -> None:
        self._underlying = component

    @classmethod
    def from_component(cls, component: _RawMenuActionItem) -> "MenuActionItem":
        return cls(
            label=component.label,
            custom_id=component.custom_id,
            style=component.style,
            description=component.description,
            url=component.url,
            emoji=component.emoji,
            disabled=component.disabled,
            id=component.id,
        )

    def is_dispatchable(self) -> bool:
        return self.custom_id is not None and self.style is not MenuActionItemStyle.link

    def is_persistent(self) -> bool:
        if self.style is MenuActionItemStyle.link:
            return self.url is not None
        return super().is_persistent()

    def copy(self) -> "MenuActionItem":
        new = copy.copy(self)
        new._underlying = _RawMenuActionItem._raw_construct(
            custom_id=self.custom_id,
            label=self.label,
            style=self.style,
            description=self.description,
            url=self.url,
            emoji=self.emoji,
            disabled=self.disabled,
            id=self.id,
        )
        new._update_view(self.view)
        return new

    def __deepcopy__(self, memo: Any) -> "MenuActionItem":
        return self.copy()


class OverflowMenuGroup:
    """A labelled group of up to eight :class:`MenuActionItem` items."""

    def __init__(self, *components: MenuActionItem, label: Optional[str] = None) -> None:
        if label is not None:
            if not isinstance(label, str):
                raise TypeError("label must be a str or None")
            if not 1 <= len(label) <= 80:
                raise ValueError("group label must be between 1 and 80 characters")
        if not components:
            raise ValueError("an OverflowMenuGroup needs at least one MenuActionItem")
        if len(components) > 8:
            raise ValueError("an OverflowMenuGroup can contain at most 8 items")
        for component in components:
            if not isinstance(component, MenuActionItem):
                raise TypeError(
                    f"expected MenuActionItem not {component.__class__.__name__}"
                )
        self.label = label
        self.components: List[MenuActionItem] = list(components)

    def __repr__(self) -> str:
        return f"<OverflowMenuGroup label={self.label!r} components={len(self.components)}>"

    def to_component_dict(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "components": [item.to_component_dict() for item in self.components],
        }
        if self.label is not None:
            payload["label"] = self.label
        return payload


class OverflowMenu(ui.Item[V]):
    """An Overflow Menu button that opens a menu of Menu Action Items.

    It can be placed in an :class:`ActionRow` with buttons or as a
    :class:`Section` accessory.  Pass bare :class:`MenuActionItem` objects (they
    become one unlabelled group) or one to eight :class:`OverflowMenuGroup`
    objects; the total number of items cannot exceed eight.
    """

    __item_repr_attributes__ = ("id", "groups")

    def __init__(
        self,
        *groups: Union[OverflowMenuGroup, MenuActionItem],
        id: Optional[int] = None,
    ) -> None:
        super().__init__()
        if not groups:
            raise ValueError("an OverflowMenu needs at least one group or item")
        if all(isinstance(group, MenuActionItem) for group in groups):
            groups = (OverflowMenuGroup(*groups),)
        elif not all(isinstance(group, OverflowMenuGroup) for group in groups):
            raise TypeError("OverflowMenu accepts only OverflowMenuGroup or MenuActionItem objects")
        if not 1 <= len(groups) <= 8:
            raise ValueError("an OverflowMenu can have between 1 and 8 groups")
        total_items = sum(len(group.components) for group in groups)
        if total_items > 8:
            raise ValueError("an OverflowMenu can have at most 8 items in total")
        self.groups: List[OverflowMenuGroup] = list(groups)
        self.id = id
        for group in self.groups:
            for item in group.components:
                item._parent = self

    @property
    def type(self) -> ComponentType:
        return ComponentType.overflow_menu

    @property
    def children(self) -> List[MenuActionItem]:
        return [item for group in self.groups for item in group.components]

    def _has_children(self) -> bool:
        return True

    def _is_v2(self) -> bool:
        return True

    @property
    def width(self) -> int:
        return 1

    @property
    def _total_count(self) -> int:
        # The Overflow Menu itself and every Menu Action Item count towards 40.
        return 1 + len(self.children)

    def _update_view(self, view: Any) -> None:
        self._view = view
        for item in self.children:
            item._update_view(view)
            item._parent = self

    def _swap_item(self, base: ui.Item, new: Any, custom_id: str) -> None:
        for group in self.groups:
            try:
                index = group.components.index(base)
            except ValueError:
                continue
            group.components[index] = new  # type: ignore[assignment]
            new._parent = self
            return
        raise ValueError("item is not part of this OverflowMenu")

    def walk_children(self) -> Generator[MenuActionItem, None, None]:
        for group in self.groups:
            yield from group.components

    def copy(self) -> "OverflowMenu":
        new = copy.copy(self)
        new.groups = [
            OverflowMenuGroup(
                *(item.copy() for item in group.components),
                label=group.label,
            )
            for group in self.groups
        ]
        new._parent = self._parent
        new._update_view(self.view)
        return new

    def __deepcopy__(self, memo: Any) -> "OverflowMenu":
        return self.copy()

    def to_component_dict(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "type": self.type.value,
            "groups": [group.to_component_dict() for group in self.groups],
        }
        if self.id is not None:
            payload["id"] = self.id
        return payload

    @classmethod
    def from_component(cls, component: OverflowMenuComponent) -> "OverflowMenu":
        groups = []
        for raw_group in component.groups:
            items = [MenuActionItem.from_component(item) for item in raw_group.components]
            groups.append(OverflowMenuGroup(*items, label=raw_group.label))
        return cls(*groups, id=component.id)


class CollapsibleItem:
    """One expandable item inside a :class:`Collapsible`."""

    _ALLOWED_CHILDREN: Tuple[type, ...] = ()

    def __init__(
        self,
        label: str,
        components: Sequence[ui.Item] = (),
        *,
        description: Optional[str] = None,
        expanded: bool = False,
    ) -> None:
        if not isinstance(label, str):
            raise TypeError("label must be a str")
        if not 1 <= len(label) <= 100:
            raise ValueError("label must be between 1 and 100 characters")
        if description is not None:
            if not isinstance(description, str):
                raise TypeError("description must be a str or None")
            if not 1 <= len(description) <= 100:
                raise ValueError("description must be between 1 and 100 characters")
        if not components:
            raise ValueError("a CollapsibleItem needs at least one component")
        allowed = self._allowed_children()
        for component in components:
            if not isinstance(component, ui.Item):
                raise TypeError(f"expected Item not {component.__class__.__name__}")
            if not isinstance(component, allowed):
                raise TypeError(
                    f"{component.__class__.__name__} cannot be placed in a CollapsibleItem"
                )
        self.label = label
        self.description = description
        self.expanded = bool(expanded)
        self.components: List[ui.Item] = list(components)

    @classmethod
    def _allowed_children(cls) -> Tuple[type, ...]:
        if not cls._ALLOWED_CHILDREN:
            cls._ALLOWED_CHILDREN = (
                ui.ActionRow,
                ui.Section,
                ui.TextDisplay,
                ui.MediaGallery,
                ui.File,
                ui.Separator,
            )
        return cls._ALLOWED_CHILDREN

    def __repr__(self) -> str:
        return (
            f"<CollapsibleItem label={self.label!r} expanded={self.expanded!r} "
            f"components={len(self.components)}>"
        )

    def to_component_dict(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "label": self.label,
            "components": [component.to_component_dict() for component in self.components],
        }
        if self.description is not None:
            payload["description"] = self.description
        if self.expanded:
            payload["expanded"] = True
        return payload


class Collapsible(ui.Item[V]):
    """A layout component that groups collapsible items.

    Can be placed at the top level of a :class:`LayoutView` or inside a
    :class:`Container`; it cannot be nested inside another Collapsible.
    """

    __item_repr_attributes__ = ("id", "items")

    def __init__(self, *items: CollapsibleItem, id: Optional[int] = None) -> None:
        super().__init__()
        if not 1 <= len(items) <= 10:
            raise ValueError("a Collapsible must have between 1 and 10 items")
        for item in items:
            if not isinstance(item, CollapsibleItem):
                raise TypeError(f"expected CollapsibleItem not {item.__class__.__name__}")
        self.items: List[CollapsibleItem] = list(items)
        self.id = id

    @property
    def type(self) -> ComponentType:
        return ComponentType.collapsible

    @property
    def children(self) -> List[ui.Item]:
        return [component for item in self.items for component in item.components]

    def _has_children(self) -> bool:
        return True

    def _is_v2(self) -> bool:
        return True

    @property
    def width(self) -> int:
        return 5

    @property
    def _total_count(self) -> int:
        # Items themselves do not count; the Collapsible and all nested
        # components inside its items do.
        return 1 + sum(component._total_count for component in self.children)

    def _update_view(self, view: Any) -> None:
        self._view = view
        for component in self.children:
            component._update_view(view)
            component._parent = self

    def _swap_item(self, base: ui.Item, new: Any, custom_id: str) -> None:
        for item in self.items:
            try:
                index = item.components.index(base)
            except ValueError:
                continue
            item.components[index] = new  # type: ignore[assignment]
            new._parent = self
            return
        raise ValueError("item is not part of this Collapsible")

    def walk_children(self) -> Generator[ui.Item, None, None]:
        for component in self.children:
            yield component
            if component._has_children():
                yield from component.walk_children()  # type: ignore[union-attr]

    def content_length(self) -> int:
        from discord.ui.text_display import TextDisplay

        return sum(
            len(item.content)
            for item in self.walk_children()
            if isinstance(item, TextDisplay)
        )

    def copy(self) -> "Collapsible":
        new = copy.copy(self)
        copied_items = []
        for item in self.items:
            children = []
            for component in item.components:
                parent = component._parent
                component._parent = None
                try:
                    child = component.copy()
                finally:
                    component._parent = parent
                children.append(child)
            copied_items.append(
                CollapsibleItem(
                    item.label,
                    children,
                    description=item.description,
                    expanded=item.expanded,
                )
            )
        new.items = copied_items
        new._parent = self._parent
        new._update_view(self.view)
        return new

    def __deepcopy__(self, memo: Any) -> "Collapsible":
        return self.copy()

    def to_component_dict(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "type": self.type.value,
            "items": [item.to_component_dict() for item in self.items],
        }
        if self.id is not None:
            payload["id"] = self.id
        return payload

    @classmethod
    def from_component(cls, component: CollapsibleComponent) -> "Collapsible":
        from discord.ui.view import _component_to_item

        items = []
        for raw_item in component.items:
            children = [_component_to_item(child) for child in raw_item.components]
            items.append(
                CollapsibleItem(
                    raw_item.label,
                    children,
                    description=raw_item.description,
                    expanded=raw_item.expanded,
                )
            )
        collapsible = cls(*items, id=component.id)
        for child in collapsible.children:
            child._parent = collapsible
        return collapsible


_OriginalThumbnail = ui.Thumbnail


class Thumbnail(_OriginalThumbnail):
    """A Thumbnail with the new ``size`` field.

    ``size`` accepts a :class:`ThumbnailSize` or an integer from 0 to 4 and
    defaults to :attr:`ThumbnailSize.large_responsive`.
    """

    __slots__ = ("_size",)
    __item_repr_attributes__ = _OriginalThumbnail.__item_repr_attributes__ + ("size",)

    def __init__(
        self,
        media: Any,
        *,
        description: Any = MISSING,
        spoiler: Any = MISSING,
        size: Union[ThumbnailSize, int] = ThumbnailSize.large_responsive,
        id: Optional[int] = None,
    ) -> None:
        super().__init__(media, description=description, spoiler=spoiler, id=id)
        self.size = size

    @property
    def size(self) -> ThumbnailSize:
        return self._size

    @size.setter
    def size(self, value: Union[ThumbnailSize, int]) -> None:
        self._size = _coerce_thumbnail_size(value)

    def to_component_dict(self) -> Dict[str, Any]:
        payload = super().to_component_dict()
        payload["size"] = self.size.value
        return payload

    @classmethod
    def from_component(cls, component: ThumbnailComponent) -> "Thumbnail":
        return cls(
            media=component.media.url,
            description=component.description,
            spoiler=component.spoiler,
            size=getattr(component, "size", ThumbnailSize.large_responsive),
            id=component.id,
        )


# ──────────────────────────────────────────────────────────────────────────
# Installation / patching
# ──────────────────────────────────────────────────────────────────────────

def _add_component_type(name: str, value: int) -> None:
    if name in ComponentType._enum_member_map_:
        return
    member = ComponentType._enum_value_cls_(name=name, value=value)
    ComponentType._enum_value_map_[value] = member
    ComponentType._enum_member_map_[name] = member
    ComponentType._enum_member_names_.append(name)
    type.__setattr__(ComponentType, name, member)


def _patched_component_factory(data: Dict[str, Any], state: Any = None) -> Optional[Component]:
    component_type = data.get("type")
    if component_type == 24:
        return CollapsibleComponent(data, state)
    if component_type == 25:
        return OverflowMenuComponent(data, state)
    if component_type == 26:
        return _RawMenuActionItem(data)
    if component_type == 28:
        return ColorPickerComponent(data)
    return _ORIGINAL_COMPONENT_FACTORY(data, state)


def _patched_walk_all_components(components: Sequence[Component]) -> Generator[Component, None, None]:
    for component in components:
        if isinstance(component, raw_components.ActionRow):
            yield from _patched_walk_all_components(component.children)
        elif isinstance(component, raw_components.Container):
            yield from _patched_walk_all_components(component.children)
        elif isinstance(component, raw_components.SectionComponent):
            yield from _patched_walk_all_components(component.children)
            yield from _patched_walk_all_components([component.accessory])
        elif isinstance(component, CollapsibleComponent):
            for raw_item in component.items:
                yield from _patched_walk_all_components(raw_item.components)
        elif isinstance(component, OverflowMenuComponent):
            for group in component.groups:
                yield from _patched_walk_all_components(group.components)
        else:
            yield component


def _patched_component_to_item(component: Component, parent: Any = None) -> ui.Item:
    if isinstance(component, CollapsibleComponent):
        item: ui.Item = Collapsible.from_component(component)
    elif isinstance(component, OverflowMenuComponent):
        item = OverflowMenu.from_component(component)
    elif isinstance(component, _RawMenuActionItem):
        item = MenuActionItem.from_component(component)
    elif isinstance(component, ColorPickerComponent):
        item = ColorPicker.from_component(component)
    else:
        return _ORIGINAL_COMPONENT_TO_ITEM(component, parent)
    item._parent = parent
    return item


def _action_row_walk_children(self: Any) -> Generator[ui.Item, None, None]:
    for child in self.children:
        yield child
        if child._has_children():
            yield from child.walk_children()


def _section_walk_children(self: Any) -> Generator[ui.Item, None, None]:
    for child in self.children:
        yield child
        if child._has_children():
            yield from child.walk_children()
    accessory = self.accessory
    yield accessory
    if accessory._has_children():
        yield from accessory.walk_children()


def _action_row_update_view(self: Any, view: Any) -> None:
    self._view = view
    for child in self._children:
        child._update_view(view)


def _section_update_view(self: Any, view: Any) -> None:
    self._view = view
    for child in self._children:
        child._update_view(view)
    self.accessory._update_view(view)


def _action_row_total_count(self: Any) -> int:
    return 1 + sum(child._total_count for child in self.children)


def _section_total_count(self: Any) -> int:
    return (
        1
        + sum(child._total_count for child in self.children)
        + self.accessory._total_count
    )


def install_component_patch() -> bool:
    """Install the discord.py runtime patch.  Returns ``True`` when active.

    Safe to call repeatedly.  If a future discord.py already provides all of
    these components natively, the patch steps aside and returns ``False``.
    """
    global _INSTALLED, _ORIGINAL_COMPONENT_FACTORY, _ORIGINAL_COMPONENT_TO_ITEM

    if _INSTALLED:
        return True

    # Future-proofing: if the library gains native support, do not shadow it.
    if (
        hasattr(ComponentType, "collapsible")
        and hasattr(ComponentType, "overflow_menu")
        and hasattr(ComponentType, "menu_action_item")
        and hasattr(ComponentType, "color_picker")
        and hasattr(ui, "ColorPicker")
        and hasattr(ui, "Collapsible")
        and hasattr(ui, "OverflowMenu")
    ):
        return False

    # 1. New ComponentType members (discord.py uses a custom EnumMeta) and enums.
    _add_component_type("collapsible", 24)
    _add_component_type("overflow_menu", 25)
    _add_component_type("menu_action_item", 26)
    _add_component_type("color_picker", 28)

    import discord.enums as enums_module

    for enum_cls in (MenuActionItemStyle, ThumbnailSize):
        setattr(enums_module, enum_cls.__name__, enum_cls)
        setattr(discord, enum_cls.__name__, enum_cls)
        if enum_cls.__name__ not in enums_module.__all__:
            enums_module.__all__ = (*enums_module.__all__, enum_cls.__name__)

    # 2. Raw component classes on discord.components (and discord top level).
    raw_additions = {
        "ColorPickerComponent": ColorPickerComponent,
        "OverflowMenuComponent": OverflowMenuComponent,
        "OverflowMenuGroup": _RawOverflowMenuGroup,
        "CollapsibleComponent": CollapsibleComponent,
        "CollapsibleItem": _RawCollapsibleItem,
        "MenuActionItem": _RawMenuActionItem,
    }
    for name, value in raw_additions.items():
        setattr(raw_components, name, value)
        setattr(discord, name, value)
        if name not in raw_components.__all__:
            raw_components.__all__ = (*raw_components.__all__, name)

    raw_components.ThumbnailComponent = ThumbnailComponent
    setattr(discord, "ThumbnailComponent", ThumbnailComponent)

    # 3. UI items on discord.ui.
    ui_additions = {
        "ColorPicker": ColorPicker,
        "Collapsible": Collapsible,
        "CollapsibleItem": CollapsibleItem,
        "MenuActionItem": MenuActionItem,
        "OverflowMenu": OverflowMenu,
        "OverflowMenuGroup": OverflowMenuGroup,
    }
    for name, value in ui_additions.items():
        setattr(ui, name, value)
    ui.thumbnail.Thumbnail = Thumbnail
    ui.Thumbnail = Thumbnail
    if hasattr(ui, "__all__"):
        ui.__all__ = tuple(getattr(ui, "__all__")) + tuple(
            name for name in ui_additions if name not in ui.__all__
        )
    # Keep the module-level references consistent for ``from discord.ui import ...``.
    import discord.ui.thumbnail as thumbnail_module

    thumbnail_module.Thumbnail = Thumbnail

    # 4. Patch the component factory everywhere it was imported by value.
    import discord.message as message_module
    import discord.ui.view as view_module
    import discord.ui.container as container_module

    _ORIGINAL_COMPONENT_FACTORY = raw_components._component_factory
    _ORIGINAL_COMPONENT_TO_ITEM = view_module._component_to_item

    raw_components._component_factory = _patched_component_factory
    view_module._component_factory = _patched_component_factory
    view_module.ThumbnailComponent = ThumbnailComponent
    message_module._component_factory = _patched_component_factory

    # 5. Patch traversal and conversion so nested components work in views,
    # message edits, persistent registrations and inbound parsing.
    view_module._walk_all_components = _patched_walk_all_components
    view_module._component_to_item = _patched_component_to_item
    container_module._component_to_item = _patched_component_to_item

    ui.ActionRow.walk_children = _action_row_walk_children
    ui.Section.walk_children = _section_walk_children
    ui.ActionRow._update_view = _action_row_update_view
    ui.Section._update_view = _section_update_view
    ui.ActionRow._total_count = property(_action_row_total_count)
    ui.Section._total_count = property(_section_total_count)

    _INSTALLED = True
    return True
