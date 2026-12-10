"""The music database stores on the document API.

The music feature owns a separate pool (its own database on Mongo, its own
SQLite file), so these stores address collections rather than the main tables.
What matters here is key discipline: likes are per member and track, personal
playlists and their tracks are keyed by (member, name), shared playlists key
everything by playlist id, and renames ride along with the key columns.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import aiosqlite

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from database import SQLitePool  # noqa: E402
from database.documents import MongoDocuments  # noqa: E402
from mongo_fake import Collection  # noqa: E402
from utils.music.database import MusicDatabase, _TABLE_SQL  # noqa: E402


class FakePool:
    db_type = "mongodb"

    def __init__(self):
        self.collections = {}

    def documents(self, name):
        return MongoDocuments(name, self.collections.setdefault(name, Collection()))


def _track(key: str, title: str | None = None):
    return SimpleNamespace(
        uri=key,
        id=key,
        title=title or f"Song {key}",
        author="Artist",
        artwork="https://img/cover.jpg",
        length=123000,
        source="youtube",
    )


def _database(pool) -> MusicDatabase:
    database = MusicDatabase()
    database.pool = pool
    database._ready = True
    return database


def _rows(pool, name):
    return pool.documents(name).read()


def test_liked_songs_are_per_member_and_track():
    pool = FakePool()
    database = _database(pool)

    assert asyncio.run(database.add_liked(1, _track("a"))) is True
    assert asyncio.run(database.add_liked(1, _track("a"))) is False
    assert asyncio.run(database.add_liked(1, _track("b"))) is True
    assert asyncio.run(database.add_liked(2, _track("a"))) is True

    assert asyncio.run(database.count_liked(1)) == 2
    assert asyncio.run(database.is_liked(1, "a")) is True
    assert asyncio.run(database.is_liked(2, "b")) is False

    stored = asyncio.run(_rows(pool, "music_liked_songs"))
    assert len(stored) == 3
    row = next(item for item in stored if item["user_id"] == 1 and item["track_key"] == "a")
    assert row["title"] == "Song a"
    assert row["length_ms"] == 123000
    assert row["added_at"]

    assert asyncio.run(database.remove_liked(1, "a")) is True
    assert asyncio.run(database.is_liked(1, "a")) is False
    assert asyncio.run(database.clear_liked(1)) == 1
    assert asyncio.run(database.count_liked(1)) == 0
    assert asyncio.run(database.count_liked(2)) == 1


def test_play_history_counts_repeats_per_member():
    pool = FakePool()
    database = _database(pool)
    track = _track("a")

    assert asyncio.run(database.record_plays([1, 2], track)) == 2
    asyncio.run(database.record_plays([1], track))

    one = asyncio.run(database.get_plays(1))
    two = asyncio.run(database.get_plays(2))

    assert len(one) == 1 and one[0]["plays"] == 2
    assert len(two) == 1 and two[0]["plays"] == 1
    assert one[0]["title"] == "Song a"
    assert one[0]["last_played_at"]


def test_personal_playlists_append_in_order_and_delete_their_tracks():
    pool = FakePool()
    database = _database(pool)

    assert asyncio.run(database.create_playlist(1, "Road trip")) is True
    assert asyncio.run(database.create_playlist(1, "Road trip")) is True
    assert asyncio.run(_rows(pool, "music_playlists")).__len__() == 1

    asyncio.run(database.add_playlist_track(1, "Road trip", _track("a")))
    asyncio.run(database.add_playlist_track(1, "Road trip", _track("b")))
    asyncio.run(database.add_playlist_track(1, "Road trip", _track("a")))

    tracks = asyncio.run(database.get_playlist_tracks(1, "Road trip"))
    assert [row["track_key"] for row in tracks] == ["a", "b"]
    assert [row["position"] for row in tracks] == [0, 1]
    assert tracks[0]["added_at"]

    # Another member's playlist with the same name is a separate playlist.
    asyncio.run(database.create_playlist(2, "Road trip"))
    asyncio.run(database.add_playlist_track(2, "Road trip", _track("c")))
    assert [row["track_key"] for row in asyncio.run(database.get_playlist_tracks(1, "Road trip"))] == ["a", "b"]

    asyncio.run(database.delete_playlist(1, "Road trip"))
    assert asyncio.run(database.get_playlist_tracks(1, "Road trip")) == []
    assert [row["name"] for row in asyncio.run(database.get_playlists(1))] == []
    assert [row["track_key"] for row in asyncio.run(database.get_playlist_tracks(2, "Road trip"))] == ["c"]


def test_shared_playlists_key_everything_by_playlist_id():
    pool = FakePool()
    database = _database(pool)

    created = asyncio.run(database.create_shared_playlist(10, "Chill", 1))
    assert created["playlist_id"] == "10:chill"
    assert created["owner_id"] == 1
    assert asyncio.run(database.create_shared_playlist(10, "Chill", 9)) is None

    assert asyncio.run(database.is_playlist_editor("10:chill", 1)) is True
    asyncio.run(database.add_playlist_editor("10:chill", 2))
    asyncio.run(database.add_playlist_editor("10:chill", 2))
    assert [row["user_id"] for row in asyncio.run(database.playlist_editors("10:chill"))] == [1, 2]

    assert asyncio.run(database.add_shared_track("10:chill", _track("a"), added_by=2)) is True
    assert asyncio.run(database.add_shared_track("10:chill", _track("a"), added_by=2)) is False
    assert asyncio.run(database.add_shared_track("10:chill", _track("b"), added_by=1)) is True

    tracks = asyncio.run(database.shared_tracks("10:chill"))
    assert [row["track_key"] for row in tracks] == ["a", "b"]
    assert tracks[0]["added_by"] == 2

    listed = asyncio.run(database.shared_playlists(10))
    assert [(row["name"], row["track_count"]) for row in listed] == [("Chill", 2)]
    assert asyncio.run(database.shared_playlists(11)) == []

    assert asyncio.run(database.remove_shared_track("10:chill", "a")) is True
    assert asyncio.run(database.remove_shared_track("10:chill", "a")) is False

    asyncio.run(database.delete_shared_playlist("10:chill"))
    assert asyncio.run(database.shared_playlist(10, "Chill")) is None
    assert asyncio.run(_rows(pool, "music_shared_playlist_tracks")).__len__() == 0
    assert asyncio.run(_rows(pool, "music_shared_playlist_editors")).__len__() == 0


def test_the_dj_role_is_one_per_guild():
    pool = FakePool()
    database = _database(pool)

    assert asyncio.run(database.get_dj_role(5)) is None
    asyncio.run(database.set_dj_role(5, 100))
    asyncio.run(database.set_dj_role(5, 200))
    asyncio.run(database.set_dj_role(6, 300))

    assert asyncio.run(database.get_dj_role(5)) == 200
    assert asyncio.run(database.get_dj_role(6)) == 300
    assert len(asyncio.run(_rows(pool, "music_dj_roles"))) == 2

    asyncio.run(database.clear_dj_role(5))
    assert asyncio.run(database.get_dj_role(5)) is None
    assert asyncio.run(database.get_dj_role(6)) == 300


def test_lavalink_nodes_round_trip_and_remove():
    pool = FakePool()
    database = _database(pool)

    identifier = asyncio.run(database.save_lavalink_node(
        host="lavalink.example", port=443, password="secret", secure=True,
        label="private", added_by=7,
    ))
    assert identifier == "lavalink.example:443"
    asyncio.run(database.save_lavalink_node(
        host="other.example", port=2333, password="pw", added_by=7,
    ))

    nodes = asyncio.run(database.lavalink_nodes())
    assert [node["identifier"] for node in nodes] == ["lavalink.example:443", "other.example:2333"]
    assert nodes[0]["secure"] is True
    assert nodes[0]["label"] == "private"
    assert nodes[0]["version"] == "v4"
    assert nodes[1]["secure"] is False

    assert asyncio.run(database.remove_lavalink_node("other.example:2333")) is True
    assert asyncio.run(database.remove_lavalink_node("other.example:2333")) is False
    assert [node["identifier"] for node in asyncio.run(database.lavalink_nodes())] == ["lavalink.example:443"]


def test_the_sqlite_music_tables_serve_the_same_operations():
    async def scenario():
        connection = await aiosqlite.connect(":memory:")
        try:
            pool = SQLitePool(connection)
            for statement in _TABLE_SQL:
                await pool.execute(statement)
            database = _database(pool)
            await database.add_liked(1, _track("a"))
            await database.record_plays([1], _track("a"))
            await database.record_plays([1], _track("a"))
            await database.create_playlist(1, "Mix")
            await database.add_playlist_track(1, "Mix", _track("a"))
            await database.set_dj_role(5, 100)
            await database.save_lavalink_node(host="h", port=1, password="p")
            liked = await pool.fetchrow(
                "SELECT track_key, added_at FROM music_liked_songs WHERE user_id = $1", 1
            )
            track = await pool.fetchrow(
                "SELECT position FROM music_playlist_tracks WHERE user_id = $1 AND name = $2",
                1, "Mix",
            )
            plays = await database.get_plays(1)
            return liked, track, plays, await database.get_dj_role(5), await database.lavalink_nodes()
        finally:
            await connection.close()

    liked, track, plays, role, nodes = asyncio.run(scenario())
    assert liked["track_key"] == "a" and liked["added_at"]
    assert plays[0]["plays"] == 2
    assert track["position"] == 0
    assert role == 100
    assert nodes[0]["identifier"] == "h:1"
