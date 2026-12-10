"""Views for the hidden ``.beta`` commands.

The experiments list is built like the warnings panel: a header that names the
list, one card per experiment in a container of its own, and a footer holding
the page controls. Every card carries its own "Learn more" button, and that
button opens the detail page for that one experiment, with its current
development status and a way back.

The panel keeps the message it was posted in, so its timeout can disable the
buttons it left behind instead of leaving them to fail when pressed.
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
    def __init__(self, experiment, disabled: bool = False):
        super().__init__(
            label="Learn more",
            style=discord.ButtonStyle.secondary,
            disabled=disabled,
        )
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
        #: Set by the command once the panel is posted, so the timeout can edit
        #: the message it belongs to.
        self.message = None
        self.timed_out = False
        self._build()

    @property
    def _pages(self) -> int:
        return max(1, math.ceil(len(self.experiments) / PER_PAGE))

    async def on_timeout(self) -> None:
        """Disable the panel and say why, so nobody presses a dead button."""
        self.timed_out = True
        self._build()
        if self.message is None:
            return
        try:
            await self.message.edit(view=self)
        except discord.HTTPException:
            # The message may have been deleted; nothing left to disable.
            pass

    def _build(self) -> None:
        self.clear_items()
        total = len(self.experiments)

        self.add_item(
            discord.ui.Container(
                discord.ui.TextDisplay(
                    content=(
                        "### Beta experiments\n"
                        f"**{total}** active right now"
                    )
                ),
            )
        )

        start = self.page * PER_PAGE
        page_items = self.experiments[start:start + PER_PAGE]
        if not page_items:
            self.add_item(
                discord.ui.Container(
                    discord.ui.TextDisplay(
                        content="No beta experiments are active right now."
                    )
                )
            )
        else:
            cards = []
            for index, experiment in enumerate(page_items):
                if index:
                    cards.append(
                        discord.ui.Separator(
                            visible=True, spacing=discord.SeparatorSpacing.small
                        )
                    )
                cards.append(
                    discord.ui.TextDisplay(
                        content=(
                            f"**{experiment.name}**\n"
                            f"{experiment.summary}\n"
                            f"-# {experiment.status}"
                        )
                    )
                )
                cards.append(
                    discord.ui.ActionRow(_LearnMore(experiment, disabled=self.timed_out))
                )
            self.add_item(discord.ui.Container(*cards))

        footer = [
            discord.ui.TextDisplay(
                content=f"-# Page {self.page + 1} / {self._pages}"
            )
        ]
        if self._pages > 1:
            footer.append(
                discord.ui.Separator(
                    visible=False, spacing=discord.SeparatorSpacing.small
                )
            )
            footer.append(
                discord.ui.ActionRow(
                    _Prev(disabled=self.timed_out or self.page == 0),
                    _PageLabel(f"{self.page + 1} / {self._pages}"),
                    _Next(disabled=self.timed_out or self.page == self._pages - 1),
                )
            )
        if self.timed_out:
            footer.append(
                discord.ui.TextDisplay(content="-# This panel timed out due to inactivity.")
            )
        self.add_item(discord.ui.Container(*footer))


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
                visible=True, spacing=discord.SeparatorSpacing.small
            ),
            discord.ui.TextDisplay(content=experiment.details),
            discord.ui.ActionRow(_Back()),
        )
        self.add_item(container)
