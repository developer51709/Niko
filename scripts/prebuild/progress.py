"""The channel a generator uses to report live progress to the prebuild entry.

A generator never prints anything. It calls the reporter it was handed after
every artifact it finishes, and the entry point turns that into one progress
line: how far the whole prebuild is, and how far the current generator is.
"""

from collections.abc import Callable

#: ``report(done, total, detail)`` — called once per finished artifact.
Report = Callable[[int, int, str], None]


def report_to(report: Report | None) -> Report:
    """A reporter that is always safe to call, even when nobody is listening."""
    return report or (lambda done, total, detail: None)
