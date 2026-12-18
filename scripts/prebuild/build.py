#!/usr/bin/env python3
"""Generate every image the dashboard needs before Vite builds the site.

``npm run prebuild`` — and therefore ``npm run build`` — runs this one entry
point. It imports the generators in this folder as modules, runs them in order,
and owns every line of output: each generator writes its files, calls back with
its progress, and prints nothing itself.

The progress line uses the same palette as the Open Graph card generation that
runs at the end of a build: sage blocks on a dim track, with a mint tip on the
leading block. It carries two levels of progress — how many generators are
finished, and which artifact the running generator is writing:

    Prebuild [████████░░░░░]  38%  3/8  ·  Economy loading cards  7/9  reward.gif  ·  4.3s

    python3 scripts/prebuild/build.py
"""

from __future__ import annotations

import gc
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]

# The generators import the bot's image helpers from ``src`` and each other.
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(HERE))

from progress import Report, report_to  # noqa: E402

import generate_discovery_cards  # noqa: E402
import generate_economy_loading_cards  # noqa: E402
import generate_lastfm_loading_cards  # noqa: E402
import generate_leveling_loading_cards  # noqa: E402
import generate_placeholder_images  # noqa: E402
import generate_spotify_loading_card  # noqa: E402
import generate_ticket_banner  # noqa: E402

# 256-colour codes the Open Graph card bar uses, so every build line agrees.
LABEL = "38;5;245"
RULE = "38;5;240"
TRACK = "38;5;238"
SAGE = "38;5;115"
MINT = "1;38;5;157"
COUNT = "38;5;250"
PERCENT = "1;38;5;115"
ERROR = "1;38;5;203"

COLOR = (
    sys.stdout.isatty()
    and "NO_COLOR" not in os.environ
    and os.environ.get("TERM") != "dumb"
)


def paint(code: str, value: str) -> str:
    return f"\x1b[{code}m{value}\x1b[0m" if COLOR else value


def _site_icons(report: Report | None = None) -> list[Path]:
    """Rasterise the favicon and PWA icons with the Node/sharp module.

    The icon generator is the one step that is not Python, so it runs as a
    child process and reports the same ``done, total, detail`` shape as JSON
    lines. This entry point is the only thing that draws them.
    """
    emit = report_to(report)
    process = subprocess.Popen(
        [shutil.which("node") or "node", str(HERE / "generate_site_icons.mjs")],
        cwd=ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
    )
    assert process.stdout is not None and process.stderr is not None
    for line in process.stdout:
        try:
            status = json.loads(line)
        except json.JSONDecodeError:
            continue
        emit(int(status.get("done", 0)), int(status.get("total", 0)), str(status.get("detail", "")))
    error = process.stderr.read().strip()
    if process.wait() != 0:
        raise RuntimeError(error or "node could not generate the site icons")
    return [ROOT / "web" / "public" / "favicon.svg"]


def _release_image_caches() -> None:
    """Drop cached image objects after each generator writes its files."""
    for module_name in ("utils.image.spotify_card", "utils.image.lastfm_card", "utils.image.pil_tools"):
        module = sys.modules.get(module_name)
        if module is None:
            continue
        for attribute in ("_LOGO_CACHE", "_WORDMARK_CACHE", "_EMOJI_CACHE", "_PLACEHOLDER_CACHE"):
            cache = getattr(module, attribute, None)
            if not isinstance(cache, dict):
                continue
            for image in list(cache.values()):
                close = getattr(image, "close", None)
                if callable(close):
                    try:
                        close()
                    except Exception:
                        pass
            cache.clear()
    gc.collect()


def _step(generate):
    """Adapt a generator's keyword-only reporter to the runner's call."""
    return lambda report: generate(report=report)


STEPS = [
    ("Site icons", _site_icons),
    ("Economy loading cards", _step(generate_economy_loading_cards.generate)),
    ("Leveling loading cards", _step(generate_leveling_loading_cards.generate)),
    ("Spotify loading card", _step(generate_spotify_loading_card.generate)),
    ("Last.fm loading cards", _step(generate_lastfm_loading_cards.generate)),
    ("Ticket banner", _step(generate_ticket_banner.generate)),
    ("Discovery cards", _step(generate_discovery_cards.generate)),
    ("Placeholder images", _step(generate_placeholder_images.generate)),
]


def _bar(completed: int, total: int, width: int) -> str:
    ratio = completed / max(1, total)
    filled = width if completed == total else max(1, round(ratio * width))
    empty = width - filled
    return (
        (paint(SAGE, "█" * (filled - 1)) if filled > 1 else "")
        + (paint(MINT, "█") if filled else "")
        + (paint(TRACK, "░" * empty) if empty else "")
    )


def _elapsed(started: float) -> str:
    elapsed_ms = (time.monotonic() - started) * 1000
    return f"{elapsed_ms / 1000:.1f}s" if elapsed_ms < 10_000 else f"{round(elapsed_ms / 1000)}s"


def _line(
    completed: int,
    total: int,
    label: str,
    elapsed: str,
    width: int,
    step: _StepProgress | None = None,
) -> str:
    percent = round(completed / max(1, total) * 100)
    parts = [
        f"{paint(LABEL, 'Prebuild')} {paint(RULE, '[')}{_bar(completed, total, width)}{paint(RULE, ']')}",
        f"{paint(PERCENT, f'{percent:>3}%')}  {paint(COUNT, f'{completed}/{total}')}",
        paint(TRACK, "·"),
        paint(LABEL, label),
    ]
    if step is not None and step.step_total:
        parts.append(paint(COUNT, f"{step.done}/{step.step_total}"))
        if step.detail:
            detail = step.detail if len(step.detail) <= 28 else f"{step.detail[:27]}…"
            parts.append(paint(TRACK, detail))
    parts.extend([paint(TRACK, "·"), paint(LABEL, elapsed)])
    return "  ".join(parts)


class _StepProgress:
    """Collects one generator's reports and redraws the live line.

    Every artifact a generator finishes updates ``done``/``total``/``detail``,
    so the line keeps moving between steps instead of only at step boundaries.
    """

    def __init__(self, index: int, total: int, label: str, started: float, width: int, interactive: bool) -> None:
        self.index = index
        self.total = total
        self.label = label
        self.started = started
        self.width = width
        self.interactive = interactive
        self.done = 0
        self.step_total = 0
        self.detail = ""

    def __call__(self, done: int, total: int, detail: str = "") -> None:
        self.done = done
        self.step_total = total
        self.detail = detail
        if self.interactive:
            sys.stdout.write(f"\r\x1b[2K{self._line()}")
            sys.stdout.flush()

    def _line(self, completed: int | None = None) -> str:
        return _line(
            self.index - 1 if completed is None else completed,
            self.total,
            self.label,
            _elapsed(self.started),
            self.width,
            self,
        )

    def finished(self) -> str:
        return self._line(self.index)


def main() -> int:
    total_steps = len(STEPS)
    width = max(8, min(30, shutil.get_terminal_size().columns - 52))
    interactive = COLOR and sys.stdout.isatty()
    started = time.monotonic()

    for index, (label, run) in enumerate(STEPS, start=1):
        progress = _StepProgress(index, total_steps, label, started, width, interactive)
        try:
            run(progress)
        except Exception:
            if interactive:
                sys.stdout.write("\r\x1b[2K")
                sys.stdout.flush()
            print(f"{paint(LABEL, 'Prebuild')}  {paint(ERROR, 'failed')}  {paint(LABEL, label)}  {paint(TRACK, '·')}  {paint(LABEL, _elapsed(started))}")
            raise
        finally:
            _release_image_caches()
        line = progress.finished()
        if interactive:
            sys.stdout.write(f"\r\x1b[2K{line}")
            sys.stdout.flush()
        else:
            print(line)

    if interactive:
        sys.stdout.write(f"\r\x1b[2K{_line(total_steps, total_steps, 'done', _elapsed(started), width)}\n")
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
