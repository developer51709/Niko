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
        summary="Autoplay built from your server's likes and play history, without Last.fm.",
        status="In development",
        details=(
            "Niko collects the liked songs and the play history of the members "
            "in the voice channel and scores them by how often those members "
            "also listen to the artist that is playing. A like weighs fully; a "
            "played track weighs less, but a track played many times comes close "
            "to a like. The queue keeps one slot per song and at most two per "
            "artist, and every version of a song (live, remix, sped up, "
            "remaster) counts as that one song. A search result is only queued "
            "when its title and length match the pick.\n\n"
            "Last.fm is still used as a fallback, so the queue keeps going "
            "while the experiment is unfinished.\n\n"
            "Expected next: skips, so the score learns what people pass over as "
            "well as what they play."
        ),
    ),
)


def active() -> tuple[Experiment, ...]:
    """Every experiment a beta member may try."""
    return EXPERIMENTS
