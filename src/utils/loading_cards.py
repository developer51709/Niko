"""Public URLs for the generated loading-card GIFs.

Discord's media proxy caches remote images by URL, so a redesigned placeholder
served from the same path can keep showing the old animation long after the
GIF is regenerated. Every URL built here carries a short hash of the GIF's
bytes (``?hash=<8 hex>``), so a new design is a new URL and the stale cache
entry is never reused.

The hash is read from the copy in this checkout, so it always matches the file
that was deployed with the bot. Flask serves the built site from
``src/website/dist``, and the generators write that mirror alongside
``web/public``; the served copy is preferred and the source is the fallback.
"""

from __future__ import annotations

import asyncio
import hashlib
import time
from pathlib import Path

# ``<repo>/src/website/dist``: the build Flask serves; and ``<repo>/web/public``:
# the source folder the generators write before mirroring into the build.
_REPO_ROOT = Path(__file__).resolve().parents[2]
_SERVED_ASSETS = _REPO_ROOT / "src" / "website" / "dist" / "assets" / "loading-cards"
_PUBLIC_ASSETS = _REPO_ROOT / "web" / "public" / "assets" / "loading-cards"

_HASH_LENGTH = 8
# Keyed by the file's stat signature so a regenerated GIF picks up a new hash
# without waiting for a restart.
_HASHES: dict[tuple[Path, int, int], str] = {}


def short_asset_hash(path: Path) -> str:
    """The first 8 hex characters of *path*'s SHA-256, or ``""`` if unreadable."""
    try:
        stat = path.stat()
    except OSError:
        return ""

    key = (path, stat.st_mtime_ns, stat.st_size)
    cached = _HASHES.get(key)
    if cached is not None:
        return cached

    try:
        digest = hashlib.sha256(path.read_bytes()).hexdigest()[:_HASH_LENGTH]
    except OSError:
        digest = ""
    _HASHES[key] = digest
    return digest


def loading_card_path(relative: str) -> Path:
    """The generated GIF at *relative*, preferring the copy the site serves."""
    relative = relative.lstrip("/")
    for folder in (_SERVED_ASSETS, _PUBLIC_ASSETS):
        candidate = folder / relative
        if candidate.is_file():
            return candidate
    return _PUBLIC_ASSETS / relative


def loading_card_url(base: str, file_name: str) -> str:
    """``{base}/{file_name}`` with a short content hash appended.

    *base* is the URL the site serves the loading-cards folder at, and
    *file_name* may include a sub-folder (``economy/balance.gif``). When the GIF
    is missing from this checkout the URL is returned unchanged, so a
    deployment without the public assets still renders a message.
    """
    relative = file_name.lstrip("/")
    url = f"{base.rstrip('/')}/{relative}"
    digest = short_asset_hash(loading_card_path(relative))
    return f"{url}?hash={digest}" if digest else url


#: How long a loading card stays up before the rendered card may replace it.
#:
#: Discord does not promise that two edits of one message are applied in the
#: order they were sent, so a render that beats this window can have its card
#: PATCH applied while the placeholder PATCH is still behind it: the card shows
#: up and the loading GIF lands on top of it. The placeholder only exists to
#: cover a slow render, so a fast one waits out the remainder and the swap
#: always reads loading → card. Every placeholder-swapping card (economy and
#: Last.fm) holds this window, so the number lives here and changes once.
PLACEHOLDER_MIN_SECONDS = 0.8


async def _wait(seconds: float) -> None:
    """Sleep, kept behind a seam so the placeholder timing stays testable."""
    await asyncio.sleep(seconds)


async def hold_placeholder(shown_at: float | None) -> None:
    """Keep a loading card up for its minimum time before the card replaces it.

    *shown_at* is the ``time.monotonic()`` reading from when, or just before,
    the placeholder was posted, so the request that put it up counts against
    the window. ``None`` means no placeholder was shown and there is nothing to
    wait out.
    """
    if shown_at is None:
        return
    remaining = PLACEHOLDER_MIN_SECONDS - (time.monotonic() - shown_at)
    if remaining > 0:
        await _wait(remaining)
