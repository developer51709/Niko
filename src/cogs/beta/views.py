"""Views for the hidden ``.beta`` commands.

The experiments list is paginated and every experiment on a page carries its
own "Learn more" button; that button opens the detail page for that one
experiment, with its current development status and a way back.
"""

from __future__ import annotations

import math

import discord

PER_PAGE = 3


class _PageLabel(discord.ui.Button):
    def __init__(self, label: str):
        super().__init__(label=label, style=discord.ButtonStyle.secondary, disabled=True)


class _Prev(discord.ui.Button):
    def __init__(self, disabled: bool):
        super().__init__(label="◀", style=discord.ButtonStyle.secondary, disabled=disabled)

    async def callback(self, interaction: discord.Interaction):
        view: ExperimentsView = self.view
        view.page -= 1
        view._build()
        await interaction.response.edit_message(view=view)


class _Next(discord.ui.Button):
    def __init__(self, disabled: bool):
        super().__init__(label="▶", style=discord.ButtonStyle.secondary, disabled=disabled)

    async def callback(self, interaction: discord.Interaction):
        view: ExperimentsView = self.view
        view.page += 1
        view._build()
        await interaction.response.edit_message(view=view)


class _LearnMore(discord.ui.Button):
    def __init__(self, experiment):
        super().__init__(label="Learn more", style=discord.ButtonStyle.secondary)
        self.experiment = experiment

    async def callback(self, interaction: discord.Interaction):
        await interaction.response.edit_message(view=ExperimentDetailView(self.experiment))


class _Back(discord.ui.Button):
    def __init__(self):
        super().__init__(label="All experiments", style=discord.ButtonStyle.secondary)

    async def callback(self, interaction: discord.Interaction):
        await interaction.response.edit_message(view=ExperimentsView(_experiments()))


def _experiments():
    from utils import beta_experiments

    return beta_experiments.active()


class ExperimentsView(discord.ui.LayoutView):
    """The paginated list of active experiments."""

    def __init__(self, experiments=None, page: int = 0):
        super().__init__(timeout=300)
        self.experiments = list(_experiments() if experiments is None else experiments)
        pages = max(1, math.ceil(len(self.experiments) / PER_PAGE))
        self.page = max(0, min(page, pages - 1))
        self._build()

    @property
    def _pages(self) -> int:
        return max(1, math.ceil(len(self.experiments) / PER_PAGE))

    def _build(self) -> None:
        self.clear_items()
        container = discord.ui.Container(
            discord.ui.TextDisplay(
                content=(
                    "### Beta experiments\n"
                    f"-# {len(self.experiments)} active · "
                    f"page {self.page + 1} / {self._pages}"
                )
            ),
        )
        start = self.page * PER_PAGE
        page_items = self.experiments[start:start + PER_PAGE]
        for index, experiment in enumerate(page_items):
            container.add_item(
                discord.ui.TextDisplay(
                    content=f"**{experiment.name}**\n-# {experiment.status}\n{experiment.summary}"
                )
            )
            container.add_item(discord.ui.ActionRow(_LearnMore(experiment)))
            if index != len(page_items) - 1:
                container.add_item(
                    discord.ui.Separator(
                        visible=True, spacing=discord.ui.SeparatorSpacing.small
                    )
                )
        if not page_items:
            container.add_item(
                discord.ui.TextDisplay(content="No beta experiments are active right now.")
            )
        if self._pages > 1:
            container.add_item(
                discord.ui.ActionRow(
                    _Prev(disabled=self.page == 0),
                    _PageLabel(f"{self.page + 1} / {self._pages}"),
                    _Next(disabled=self.page == self._pages - 1),
                )
            )
        self.add_item(container)


class ExperimentDetailView(discord.ui.LayoutView):
    """Everything one experiment changes, and how far it has got."""

    def __init__(self, experiment):
        super().__init__(timeout=300)
        container = discord.ui.Container(
            discord.ui.TextDisplay(content=f"### {experiment.name}"),
            discord.ui.TextDisplay(
                content=f"**Status** · {experiment.status}\n-# `{experiment.key}`"
            ),
            discord.ui.Separator(
                visible=True, spacing=discord.ui.SeparatorSpacing.small
            ),
            discord.ui.TextDisplay(content=experiment.details),
            discord.ui.ActionRow(_Back()),
        )
        self.add_item(container)
