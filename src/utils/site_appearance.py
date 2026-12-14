"""The owner's appearance choice for the website.

One row in ``site_settings`` holds the seed colour, Material 3 scheme and mode
that the beta interface paints with. The row is in the database rather than on
disk on purpose — production has no persistent disk, so anything outside the
database is gone after a restart.

Only colours belong here. Anything that changes what the bot does is kept by
the feature that reads it.
"""

from __future__ import annotations

import json
import re

from utils import logging

#: The settings table both backends understand; see ``events/startup/database.py``.
TABLE = "site_settings"
ROW_KEY = "appearance"

#: The Material 3 schemes the page offers, keyed the way the web app spells them.
SCHEMES = ("expressive", "tonalSpot", "vibrant", "fidelity", "monochrome")
MODES = ("dark", "light")

#: The palette the site shipped with: a calm blue in Material 3 tonal spot.
DEFAULTS: dict[str, str] = {"seed": "#4f7cff", "scheme": "tonalSpot", "mode": "dark"}

_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")


def normalize(value) -> dict[str, str]:
    """One valid appearance document; a bad field falls back to its default.

    The page already picks only offered values, but a stored row outlives the
    page that wrote it, so an outdated or hand-edited value must not reach the
    browser as an unknown scheme.
    """
    data = value if isinstance(value, dict) else {}
    seed = str(data.get("seed") or "").strip()
    if not _HEX.fullmatch(seed):
        seed = DEFAULTS["seed"]
    scheme = str(data.get("scheme") or "").strip()
    if scheme not in SCHEMES:
        scheme = DEFAULTS["scheme"]
    mode = str(data.get("mode") or "").strip().lower()
    if mode not in MODES:
        mode = DEFAULTS["mode"]
    return {"seed": seed.lower(), "scheme": scheme, "mode": mode}


async def read(bot) -> dict[str, str]:
    """The stored appearance, or the defaults when nothing is stored yet."""
    pool = getattr(bot, "cxn", None)
    if pool is None:
        return dict(DEFAULTS)
    try:
        rows = await pool.fetch(f"SELECT value FROM {TABLE} WHERE key = $1", ROW_KEY)
    except Exception as exc:
        logging.warning("Site", f"Could not read the site appearance: {exc}")
        return dict(DEFAULTS)
    if not rows:
        return dict(DEFAULTS)
    row = rows[0]
    try:
        return normalize(json.loads(row.get("value") or "{}"))
    except Exception as exc:
        logging.warning("Site", f"Stored site appearance is unreadable: {exc}")
        return dict(DEFAULTS)


async def write(bot, value, actor=None) -> dict[str, str]:
    """Store one appearance document and return what was stored."""
    document = normalize(value)
    pool = getattr(bot, "cxn", None)
    if pool is None:
        raise RuntimeError("The database is not available.")
    # Delete-then-insert instead of an upsert: both backends accept those two
    # statements, and only the owner can save, so one write runs at a time.
    await pool.execute(f"DELETE FROM {TABLE} WHERE key = $1", ROW_KEY)
    await pool.execute(f"INSERT INTO {TABLE} (key, value) VALUES ($1, $2)", ROW_KEY, json.dumps(document))
    logging.info(
        "Site",
        f"Site appearance set to {document['seed']} / {document['scheme']} / {document['mode']} by {actor}.",
    )
    return document
