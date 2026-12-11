"""Beta access as the website sees it.

The grant and the member's own switch live in the bot's ``premium_users``
collection: staff grant beta with ``.staff beta add`` and the member turns it on
with ``.beta enable``. The split dashboard runs Flask without the gateway, so it
cannot ask the bot object for that row. It reads the same database the bot
writes to instead: the bot's MongoDB database when one is configured, and the
shared SQLite file on the historical local path.

Both halves are needed for beta interface. A grant without the switch means the
member keeps the normal site, and a lost grant hides beta interface even if the
switch column still says on.
"""

from __future__ import annotations

import os
import sqlite3
import threading
import time

from utils import logging

from . import runtime
from .database import sqlite_connect

NO_ACCESS = {"granted": False, "mode": False}

_CLIENT = None
_CLIENT_LOCK = threading.Lock()

#: MongoDB is asked once per status request. A failure is reported at most once
#: a minute, so an outage does not fill the log with one line per page load.
_WARN_AT = 0.0


def _mongo_client():
    """One small client for the bot's database, opened on first use."""
    global _CLIENT
    from pymongo import MongoClient

    with _CLIENT_LOCK:
        if _CLIENT is None:
            _CLIENT = MongoClient(
                (os.environ.get("MONGODB_URL") or "").strip(),
                appname="niko-beta-access",
                serverSelectionTimeoutMS=1500,
                connectTimeoutMS=1500,
                socketTimeoutMS=3000,
                maxPoolSize=2,
            )
        return _CLIENT


def _mongo_row(user_id: int):
    base = (os.environ.get("MONGODB_DATABASE") or "").strip() or "discord_bot"
    return _mongo_client()[base]["premium_users"].find_one({"user_id": user_id})


def _sqlite_row(user_id: int):
    conn = sqlite_connect()
    if conn is None:
        return None
    try:
        row = conn.execute(
            "SELECT beta_mode FROM premium_users WHERE user_id = ?", (user_id,)
        ).fetchone()
    except sqlite3.Error:
        return None
    finally:
        conn.close()
    return None if row is None else {"user_id": user_id, "beta_mode": row[0]}


def _read_row(user_id: int):
    """The member's row, from whichever source this process can reach."""
    global _WARN_AT
    bot = getattr(runtime, "_discord_bot", None)
    pool = getattr(bot, "cxn", None) if bot is not None else None
    if pool is not None:
        try:
            return runtime.run_on_bot_loop(
                pool.documents("premium_users").read_one({"user_id": user_id})
            )
        except Exception:
            # The bot loop is not answerable here; the shared database still is.
            pass
    if (os.environ.get("MONGODB_URL") or "").strip():
        try:
            return _mongo_row(user_id)
        except Exception as error:
            now = time.monotonic()
            if now - _WARN_AT > 60:
                _WARN_AT = now
                logging.warning("Beta", f"The beta access row could not be read: {error}")
    try:
        return _sqlite_row(user_id)
    except Exception:
        return None


def access_state(user_id: str) -> dict:
    """The member's beta grant and switch, ready for the client."""
    try:
        number = int(str(user_id or "").strip())
    except (TypeError, ValueError):
        return dict(NO_ACCESS)
    row = _read_row(number)
    if not isinstance(row, dict):
        return dict(NO_ACCESS)
    try:
        mode = int(row.get("beta_mode") or 0) == 1
    except (TypeError, ValueError):
        mode = False
    return {"granted": True, "mode": mode}
