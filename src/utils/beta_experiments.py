"""The beta experiments Niko offers to members with granted beta access.

One registry, so ``.beta experiments`` and the features themselves cannot
disagree about what is in beta or what state it is in. An experiment is listed
only while it is active; finishing one means removing it here and switching the
feature on for everyone.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Experiment:
    """One beta experiment, as ``.beta experiments`` shows it."""

    key: str
    name: str
    summary: str
    status: str
    details: str


EXPERIMENTS: tuple[Experiment, ...] = (
    Experiment(
        key="autoplay-algorithm",
        name="Local autoplay algorithm",
        summary=(
            "Autoplay picks from your listeners' likes and plays instead of "
            "Last.fm's similar artists."
        ),
        status="In development",
        details=(
            "**Better picks.** The next songs come from what the members in "
            "the voice channel have liked and played, not from a global list "
            "of artists that sound similar. A server with its own taste stops "
            "getting a generic radio.\n\n"
            "**What it fixes.** Small artists and odd uploads keep playing: a "
            "track Last.fm has never heard still gets a next song. The same "
            "song is never queued twice, and at most two songs in a row come "
            "from one artist.\n\n"
            "**What it costs.** It needs likes or plays from the people who "
            "are listening. With none, autoplay falls back to Last.fm. Each "
            "refill searches for every pick, so it fills a few seconds later "
            "than before, and a pick with no matching video is dropped.\n\n"
            "**Not done yet.** Skips are not counted, so it cannot tell what "
            "people skip."
        ),
    ),
)


def active() -> tuple[Experiment, ...]:
    """Every experiment a beta member may try."""
    return EXPERIMENTS
