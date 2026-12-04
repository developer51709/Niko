"""The YouTube seen-video ledger's startup backfill on the document API.

Each channel's last known video seeds the ledger once; running it again must not
duplicate or overwrite anything.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import aiosqlite

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from database import SQLitePool  # noqa: E402
from events.startup.database import _backfill_youtube_history  # noqa: E402

SQLITE_SCHEMA = (
    "CREATE TABLE youtube (channel_id TEXT PRIMARY KEY, last_video TEXT)",
    """
    CREATE TABLE youtube_history (
        channel_id TEXT,
        video_id   TEXT,
        PRIMARY KEY (channel_id, video_id)
    )
    """,
)


def test_the_backfill_seeds_each_last_video_once():
    async def scenario():
        connection = await aiosqlite.connect(":memory:")
        try:
            pool = SQLitePool(connection)
            for statement in SQLITE_SCHEMA:
                await pool.execute(statement)
            await pool.execute(
                "INSERT INTO youtube (channel_id, last_video) VALUES ($1, $2)", "UC1", "v1"
            )
            await pool.execute(
                "INSERT INTO youtube (channel_id, last_video) VALUES ($1, $2)", "UC2", "v2"
            )
            await pool.execute(
                "INSERT INTO youtube (channel_id, last_video) VALUES ($1, $2)", "UC3", None
            )
            bot = SimpleNamespace(cxn=pool)
            await _backfill_youtube_history(bot)
            first = await pool.documents("youtube_history").read()
            # A second startup sees the same rows and writes nothing new.
            await _backfill_youtube_history(bot)
            second = await pool.documents("youtube_history").read()
            rows = await pool.fetch("SELECT channel_id, video_id FROM youtube_history")
            return first, second, [dict(row) for row in rows]
        finally:
            await connection.close()

    first, second, rows = asyncio.run(scenario())
    assert sorted((doc["channel_id"], doc["video_id"]) for doc in first) == [
        ("UC1", "v1"),
        ("UC2", "v2"),
    ]
    assert len(second) == len(first) == 2
    assert sorted((row["channel_id"], row["video_id"]) for row in rows) == [
        ("UC1", "v1"),
        ("UC2", "v2"),
    ]
