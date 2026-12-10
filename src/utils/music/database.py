"""
Music System — dedicated database.

The music feature deliberately does NOT use the bot's main database. It owns
a separate pool so heavy music features (liked songs, and future playlists)
never add load to the primary database:

  • SQLite   → data/music.db (separate file from data/database.db)
  • MongoDB  → same cluster as the main database, but a SEPARATE database
               within it (default: ``discord_bot_music`` — derived from
               MONGODB_DATABASE + "_music")

Every call site speaks the same pool API as the main database, so the
SQL ↔ MongoDB translation layer is reused as-is.
"""

import asyncio
import os
from datetime import datetime, timezone

import aiosqlite

from database import SQLitePool, named_pool
from utils import logging

MUSIC_DB_PATH = "data/music.db"

_TABLE_SQL = [
    """CREATE TABLE IF NOT EXISTS music_liked_songs (
        user_id    INTEGER NOT NULL,
        track_key  TEXT    NOT NULL,
        title      TEXT    NOT NULL,
        author     TEXT    DEFAULT '',
        uri        TEXT    DEFAULT '',
        artwork    TEXT    DEFAULT '',
        length_ms  INTEGER DEFAULT 0,
        source     TEXT    DEFAULT '',
        added_at   TEXT    NOT NULL DEFAULT (datetime('now')),
        PRIMARY KEY (user_id, track_key)
    )""",
    # What each member actually heard while in a voice channel. One row per
    # member and track, with a play count, so a repeated listen costs no more
    # space than a single one. Autoplay scores it beside the likes.
    """CREATE TABLE IF NOT EXISTS music_play_history (
        user_id        INTEGER NOT NULL,
        track_key      TEXT    NOT NULL,
        title          TEXT    DEFAULT '',
        author         TEXT    DEFAULT '',
        uri            TEXT    DEFAULT '',
        artwork        TEXT    DEFAULT '',
        length_ms      INTEGER DEFAULT 0,
        source         TEXT    DEFAULT '',
        plays          INTEGER NOT NULL DEFAULT 0,
        last_played_at TEXT    NOT NULL DEFAULT (datetime('now')),
        PRIMARY KEY (user_id, track_key)
    )""",
    """CREATE TABLE IF NOT EXISTS music_playlists (
        user_id    INTEGER NOT NULL,
        name       TEXT    NOT NULL,
        created_at TEXT    NOT NULL DEFAULT (datetime('now')),
        PRIMARY KEY (user_id, name)
    )""",
    """CREATE TABLE IF NOT EXISTS music_playlist_tracks (
        user_id    INTEGER NOT NULL,
        name       TEXT    NOT NULL,
        track_key  TEXT    NOT NULL,
        position   INTEGER DEFAULT 0,
        title      TEXT    DEFAULT '',
        author     TEXT    DEFAULT '',
        uri        TEXT    DEFAULT '',
        artwork    TEXT    DEFAULT '',
        length_ms  INTEGER DEFAULT 0,
        source     TEXT    DEFAULT '',
        added_at   TEXT    NOT NULL DEFAULT (datetime('now')),
        PRIMARY KEY (user_id, name, track_key)
    )""",
    # Last.fm scrobbling is opt-in per member, and only covers the tracks that
    # member asks the bot to play. A linked session key proves ownership; this
    # row records consent.
    """CREATE TABLE IF NOT EXISTS music_scrobble_optins (
        user_id    INTEGER PRIMARY KEY,
        enabled    INTEGER NOT NULL DEFAULT 0,
        updated_at TEXT    NOT NULL DEFAULT (datetime('now'))
    )""",
    # Collaborative playlists: owned by a member but editable by everyone the
    # owner (or another editor) adds, and readable by the whole guild. They live
    # beside the personal tables above, in the same music pool.
    """CREATE TABLE IF NOT EXISTS music_shared_playlists (
        playlist_id TEXT PRIMARY KEY,
        guild_id    INTEGER NOT NULL,
        name        TEXT    NOT NULL,
        owner_id    INTEGER NOT NULL,
        created_at  TEXT    NOT NULL DEFAULT (datetime('now'))
    )""",
    """CREATE TABLE IF NOT EXISTS music_shared_playlist_tracks (
        playlist_id TEXT    NOT NULL,
        track_key   TEXT    NOT NULL,
        position    INTEGER DEFAULT 0,
        title       TEXT    DEFAULT '',
        author      TEXT    DEFAULT '',
        uri         TEXT    DEFAULT '',
        artwork     TEXT    DEFAULT '',
        length_ms   INTEGER DEFAULT 0,
        source      TEXT    DEFAULT '',
        added_by    INTEGER DEFAULT 0,
        added_at    TEXT    NOT NULL DEFAULT (datetime('now')),
        PRIMARY KEY (playlist_id, track_key)
    )""",
    """CREATE TABLE IF NOT EXISTS music_shared_playlist_editors (
        playlist_id TEXT    NOT NULL,
        user_id     INTEGER NOT NULL,
        added_at    TEXT    NOT NULL DEFAULT (datetime('now')),
        PRIMARY KEY (playlist_id, user_id)
    )""",
    # One row per guild that has turned on DJ-only playback controls. The role
    # is playback policy, not a server-wide setting the main dashboard owns, so
    # it lives with the rest of the music data.
    """CREATE TABLE IF NOT EXISTS music_dj_roles (
        guild_id   INTEGER PRIMARY KEY,
        role_id    INTEGER NOT NULL,
        updated_at TEXT    NOT NULL DEFAULT (datetime('now'))
    )""",
    # Owner-added Lavalink nodes. They live here — never in the repository and
    # never in the hardcoded catalogue — because their passwords are private.
    """CREATE TABLE IF NOT EXISTS music_lavalink_nodes (
        identifier TEXT    NOT NULL,
        host       TEXT    NOT NULL,
        port       INTEGER NOT NULL,
        password   TEXT    NOT NULL,
        secure     INTEGER DEFAULT 0,
        label      TEXT    DEFAULT '',
        added_by   INTEGER DEFAULT 0,
        added_at   TEXT    NOT NULL DEFAULT (datetime('now')),
        PRIMARY KEY (identifier)
    )""",
]


def _now() -> str:
    """The timestamp text the tables' ``datetime('now')`` defaults produced."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _track_key(track) -> str:
    """Stable identity for a wavelink track (URI preferred over video id)."""
    return (getattr(track, "uri", None) or getattr(track, "id", None) or
            f"{getattr(track, 'author', '')} - {getattr(track, 'title', '')}").strip() or "unknown"


class MusicDatabase:
    """Singleton wrapper around the music pool."""

    _instance: "MusicDatabase | None" = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance.pool = None
            cls._instance._ready = False
            # Guards double init: a command that runs while startup is still
            # creating the pool used to open a second SQLite connection that
            # nobody closed.
            cls._instance._init_lock = asyncio.Lock()
        return cls._instance

    # ────────────────────────────────────────────── setup ──
    @property
    def is_ready(self) -> bool:
        return self._ready

    async def init(self, bot=None) -> None:
        """Create the music pool (called from startup, after the main DB)."""
        async with self._init_lock:
            if self._ready:
                return

            pool = None
            main = getattr(bot, "cxn", None) if bot is not None else None
            if main is not None and main.db_type == "mongodb":
                # Same cluster, separate database within it — the database
                # child owns the connection, so this asks it for a named pool
                # instead of opening a second client.
                try:
                    base   = os.getenv("MONGODB_DATABASE", "discord_bot")
                    pool   = named_pool(main, f"{base}_music")
                except Exception as e:
                    logging.warning("MusicDB", f"Mongo music database failed ({e}); using SQLite.")
                    pool = None

            if pool is None:
                conn = await aiosqlite.connect(MUSIC_DB_PATH)
                await conn.execute("PRAGMA journal_mode=WAL")
                await conn.execute("PRAGMA foreign_keys=ON")
                pool = SQLitePool(conn)

            for sql in _TABLE_SQL:
                await pool.execute(sql)

            # Only published once the tables exist, so a concurrent reader can
            # never see a pool that is not usable yet.
            self.pool = pool
            self._ready = True

            logging.success(
                "MusicDB",
                f"Music database ready ({pool.db_type}, {len(_TABLE_SQL)} tables).",
            )

    async def ensure(self, bot=None) -> bool:
        """Lazy init for commands that run before/without the startup hook."""
        if not self._ready:
            await self.init(bot)
        return self._ready

    # ────────────────────────────────────────────── liked songs ──
    async def add_liked(self, user_id: int, track) -> bool:
        """Like a track. Returns True if it was newly added (False if it was
        already liked)."""
        if not await self.ensure():
            return False
        key = _track_key(track)
        if await self.is_liked(user_id, key):
            return False
        await self.pool.documents("music_liked_songs").write({
            "user_id": int(user_id),
            "track_key": key,
            "title": getattr(track, "title", "") or "Unknown",
            "author": getattr(track, "author", "") or "",
            "uri": getattr(track, "uri", "") or "",
            "artwork": getattr(track, "artwork", "") or "",
            "length_ms": int(getattr(track, "length", 0) or 0),
            "source": getattr(track, "source", "") or "",
            "added_at": _now(),
        })
        return True

    async def remove_liked(self, user_id: int, track) -> bool:
        """Unlike a track (accepts a track object or a track_key string)."""
        if not await self.ensure():
            return False
        key = track if isinstance(track, str) else _track_key(track)
        await self.pool.documents("music_liked_songs").delete(
            {"user_id": int(user_id), "track_key": key}
        )
        return True

    async def is_liked(self, user_id: int, track) -> bool:
        if not await self.ensure():
            return False
        key = track if isinstance(track, str) else _track_key(track)
        return await self.pool.documents("music_liked_songs").read_one(
            {"user_id": int(user_id), "track_key": key}
        ) is not None

    async def toggle_liked(self, user_id: int, track) -> bool:
        """Toggle like state; returns True if the track is now liked."""
        if await self.is_liked(user_id, track):
            await self.remove_liked(user_id, track)
            return False
        await self.add_liked(user_id, track)
        return True

    async def get_liked(self, user_id: int, limit: int = 10, offset: int = 0) -> list:
        if not await self.ensure():
            return []
        return await self.pool.documents("music_liked_songs").read(
            {"user_id": int(user_id)},
            sort=[("added_at", -1)],
            limit=int(limit),
            skip=int(offset),
        )

    async def count_liked(self, user_id: int) -> int:
        if not await self.ensure():
            return 0
        return await self.pool.documents("music_liked_songs").count(
            {"user_id": int(user_id)}
        )

    async def clear_liked(self, user_id: int) -> int:
        if not await self.ensure():
            return 0
        store = self.pool.documents("music_liked_songs")
        count = await store.count({"user_id": int(user_id)})
        await store.delete({"user_id": int(user_id)}, many=True)
        return count

    # ────────────────────────────────────────────── playlists (room for future features) ──
    # ────────────────────────────────────────── play history ──
    async def record_plays(self, user_ids, track) -> int:
        """Add one play of *track* to each member's history."""
        if not await self.ensure():
            return 0
        key = _track_key(track)
        stamp = _now()
        store = self.pool.documents("music_play_history")
        saved = 0
        for user_id in user_ids:
            await store.update(
                {"user_id": int(user_id), "track_key": key},
                {
                    "$inc": {"plays": 1},
                    "$set": {
                        "title": getattr(track, "title", "") or "Unknown",
                        "author": getattr(track, "author", "") or "",
                        "uri": getattr(track, "uri", "") or "",
                        "artwork": getattr(track, "artwork", "") or "",
                        "length_ms": int(getattr(track, "length", 0) or 0),
                        "source": getattr(track, "source", "") or "",
                        "last_played_at": stamp,
                    },
                },
                upsert=True,
            )
            saved += 1
        return saved

    async def get_plays(self, user_id: int, limit: int = 50) -> list:
        """A member's most played tracks, most played first."""
        if not await self.ensure():
            return []
        return await self.pool.documents("music_play_history").read(
            {"user_id": int(user_id)},
            sort=[("plays", -1), ("last_played_at", -1)],
            limit=int(limit),
        )

    async def create_playlist(self, user_id: int, name: str) -> bool:
        if not await self.ensure():
            return False
        store = self.pool.documents("music_playlists")
        if await store.read_one({"user_id": int(user_id), "name": name}) is None:
            await store.write({
                "user_id": int(user_id),
                "name": name,
                "created_at": _now(),
            })
        return True

    async def delete_playlist(self, user_id: int, name: str) -> None:
        if not await self.ensure():
            return
        key = {"user_id": int(user_id), "name": name}
        await self.pool.documents("music_playlists").delete(key, many=True)
        await self.pool.documents("music_playlist_tracks").delete(key, many=True)

    async def get_playlists(self, user_id: int) -> list:
        if not await self.ensure():
            return []
        return await self.pool.documents("music_playlists").read(
            {"user_id": int(user_id)}, sort=[("created_at", -1)]
        )

    async def add_playlist_track(self, user_id: int, name: str, track) -> bool:
        if not await self.ensure():
            return False
        store = self.pool.documents("music_playlist_tracks")
        key = _track_key(track)
        if await store.read_one(
            {"user_id": int(user_id), "name": name, "track_key": key}
        ) is not None:
            return True
        await store.write({
            "user_id": int(user_id),
            "name": name,
            "track_key": key,
            "position": await store.count({"user_id": int(user_id), "name": name}),
            "title": getattr(track, "title", "") or "Unknown",
            "author": getattr(track, "author", "") or "",
            "uri": getattr(track, "uri", "") or "",
            "artwork": getattr(track, "artwork", "") or "",
            "length_ms": int(getattr(track, "length", 0) or 0),
            "source": getattr(track, "source", "") or "",
            "added_at": _now(),
        })
        return True

    async def remove_playlist_track(self, user_id: int, name: str, track) -> None:
        if not await self.ensure():
            return
        key = track if isinstance(track, str) else _track_key(track)
        await self.pool.documents("music_playlist_tracks").delete(
            {"user_id": int(user_id), "name": name, "track_key": key}
        )

    # ────────────────────────────────────────────── Last.fm scrobbling ──
    async def scrobble_enabled(self, user_id: int) -> bool:
        if not await self.ensure():
            return False
        document = await self.pool.documents("music_scrobble_optins").read_one(
            {"user_id": int(user_id)}
        )
        return bool(document and document.get("enabled"))

    async def set_scrobble_enabled(self, user_id: int, enabled: bool) -> None:
        if not await self.ensure():
            raise RuntimeError("The music database is not available.")
        await self.pool.documents("music_scrobble_optins").write({
            "user_id": int(user_id),
            "enabled": 1 if enabled else 0,
            # The table's default is SQLite's datetime('now'); the document
            # write replaces the whole row, so it has to carry the stamp.
            "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
        })

    # ────────────────────────────────────────────── collaborative playlists ──
    @staticmethod
    def playlist_id(guild_id: int, name: str) -> str:
        """Stable key for a guild's playlist name (case-insensitive)."""
        return f"{int(guild_id)}:{str(name or '').strip().casefold()[:60]}"

    async def shared_playlists(self, guild_id: int) -> list:
        if not await self.ensure():
            return []
        # The Mongo backend only translates simple statement shapes: a
        # correlated subquery in the SELECT list cannot be parsed. Count each
        # playlist separately instead, which both backends understand.
        rows = await self.pool.documents("music_shared_playlists").read(
            {"guild_id": int(guild_id)}, sort=[("created_at", -1)]
        )
        tracks = self.pool.documents("music_shared_playlist_tracks")
        playlists = []
        for row in rows:
            item = dict(row)
            item["track_count"] = await tracks.count(
                {"playlist_id": item["playlist_id"]}
            )
            playlists.append(item)
        return playlists

    async def shared_playlist(self, guild_id: int, name: str) -> dict | None:
        if not await self.ensure():
            return None
        return await self.pool.documents("music_shared_playlists").read_one(
            {"playlist_id": self.playlist_id(guild_id, name)}
        )

    async def create_shared_playlist(self, guild_id: int, name: str, owner_id: int) -> dict | None:
        """Create a playlist and make its owner an editor.

        Returns ``None`` when the name is already used in this guild, so the
        caller can say so instead of silently taking the existing playlist.
        """
        if not await self.ensure():
            return None
        playlist_id = self.playlist_id(guild_id, name)
        store = self.pool.documents("music_shared_playlists")
        if await store.read_one({"playlist_id": playlist_id}) is not None:
            return None
        await store.write({
            "playlist_id": playlist_id,
            "guild_id": int(guild_id),
            "name": str(name).strip()[:60],
            "owner_id": int(owner_id),
            "created_at": _now(),
        })
        await self.add_playlist_editor(playlist_id, owner_id)
        return await self.shared_playlist(guild_id, name)

    async def delete_shared_playlist(self, playlist_id: str) -> None:
        if not await self.ensure():
            return
        for table in (
            "music_shared_playlist_tracks",
            "music_shared_playlist_editors",
            "music_shared_playlists",
        ):
            await self.pool.documents(table).delete(
                {"playlist_id": playlist_id}, many=True
            )

    async def add_playlist_editor(self, playlist_id: str, user_id: int) -> None:
        if not await self.ensure():
            return
        store = self.pool.documents("music_shared_playlist_editors")
        if await store.read_one(
            {"playlist_id": playlist_id, "user_id": int(user_id)}
        ) is None:
            await store.write({
                "playlist_id": playlist_id,
                "user_id": int(user_id),
                "added_at": _now(),
            })

    async def is_playlist_editor(self, playlist_id: str, user_id: int) -> bool:
        if not await self.ensure():
            return False
        return await self.pool.documents("music_shared_playlist_editors").read_one(
            {"playlist_id": playlist_id, "user_id": int(user_id)}
        ) is not None

    async def playlist_editors(self, playlist_id: str) -> list[dict]:
        if not await self.ensure():
            return []
        rows = await self.pool.documents("music_shared_playlist_editors").read(
            {"playlist_id": playlist_id}, sort=[("added_at", 1)]
        )
        return [
            {"user_id": row.get("user_id"), "added_at": row.get("added_at")}
            for row in rows
        ]

    async def add_shared_track(self, playlist_id: str, track, added_by: int = 0) -> bool:
        """Append a track; False when it is already in the playlist."""
        if not await self.ensure():
            return False
        store = self.pool.documents("music_shared_playlist_tracks")
        key = _track_key(track)
        if await store.read_one(
            {"playlist_id": playlist_id, "track_key": key}
        ) is not None:
            return False
        await store.write({
            "playlist_id": playlist_id,
            "track_key": key,
            "position": await store.count({"playlist_id": playlist_id}),
            "title": getattr(track, "title", "") or "Unknown",
            "author": getattr(track, "author", "") or "",
            "uri": getattr(track, "uri", "") or "",
            "artwork": getattr(track, "artwork", "") or "",
            "length_ms": int(getattr(track, "length", 0) or 0),
            "source": getattr(track, "source", "") or "",
            "added_by": int(added_by),
            "added_at": _now(),
        })
        return True

    async def remove_shared_track(self, playlist_id: str, track_key: str) -> bool:
        if not await self.ensure():
            return False
        store = self.pool.documents("music_shared_playlist_tracks")
        key = {"playlist_id": playlist_id, "track_key": track_key}
        if await store.read_one(key) is None:
            return False
        await store.delete(key)
        return True

    async def shared_tracks(self, playlist_id: str) -> list:
        if not await self.ensure():
            return []
        return await self.pool.documents("music_shared_playlist_tracks").read(
            {"playlist_id": playlist_id},
            sort=[("position", 1), ("added_at", 1)],
        )

    # ────────────────────────────────────────────── DJ role ──
    async def get_dj_role(self, guild_id: int) -> int | None:
        """The role that guards this guild's playback controls, if one is set."""
        if not await self.ensure():
            return None
        document = await self.pool.documents("music_dj_roles").read_one(
            {"guild_id": int(guild_id)}
        )
        value = (document or {}).get("role_id")
        return int(value) if value else None

    async def set_dj_role(self, guild_id: int, role_id: int) -> None:
        """Make playback controls DJ-only for this guild."""
        if not await self.ensure():
            raise RuntimeError("The music database is not available.")
        await self.pool.documents("music_dj_roles").write({
            "guild_id": int(guild_id),
            "role_id": int(role_id),
            "updated_at": _now(),
        })

    async def clear_dj_role(self, guild_id: int) -> None:
        """Open the playback controls to everyone again."""
        if not await self.ensure():
            raise RuntimeError("The music database is not available.")
        await self.pool.documents("music_dj_roles").delete(
            {"guild_id": int(guild_id)}
        )

    # ────────────────────────────────────────────── private Lavalink nodes ──
    async def lavalink_nodes(self) -> list[dict]:
        """Every owner-added node, ready for the node catalogue."""
        if not await self.ensure():
            return []
        rows = await self.pool.documents("music_lavalink_nodes").read(
            sort=[("added_at", 1)]
        )
        return [
            {
                "identifier": row["identifier"],
                "host": row["host"],
                "port": int(row["port"]),
                "password": row["password"],
                "secure": bool(row["secure"]),
                "label": row.get("label") or "",
                "added_by": int(row.get("added_by") or 0),
                "added_at": row.get("added_at"),
                "version": "v4",
            }
            for row in rows
        ]

    async def save_lavalink_node(
        self,
        *,
        host: str,
        port: int,
        password: str,
        secure: bool = False,
        label: str = "",
        added_by: int = 0,
    ) -> str:
        """Add or update a private node; returns its ``host:port`` identifier."""
        if not await self.ensure():
            raise RuntimeError("The music database is not available.")
        identifier = f"{host}:{port}"
        await self.pool.documents("music_lavalink_nodes").write({
            "identifier": identifier,
            "host": host,
            "port": int(port),
            "password": password,
            "secure": 1 if secure else 0,
            "label": label,
            "added_by": int(added_by),
            "added_at": _now(),
        })
        return identifier

    async def remove_lavalink_node(self, identifier: str) -> bool:
        """Forget a private node. The static catalogue is never affected."""
        if not await self.ensure():
            return False
        store = self.pool.documents("music_lavalink_nodes")
        if await store.read_one({"identifier": identifier}) is None:
            return False
        await store.delete({"identifier": identifier})
        return True

    async def get_playlist_tracks(self, user_id: int, name: str) -> list:
        if not await self.ensure():
            return []
        return await self.pool.documents("music_playlist_tracks").read(
            {"user_id": int(user_id), "name": name}, sort=[("position", 1)]
        )