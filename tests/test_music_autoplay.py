import asyncio
import contextlib
import sys
import unittest
from collections import deque
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from aiohttp import ClientTimeout

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import cogs.music.cog as music_cog
from cogs.music.cog import MusicSystem, _search_tracks
from utils.music import autoplay
from utils.music.autoplay import clean_seed, lastfm_similar, lastfm_similar_status


class _Response:
    def __init__(self, status=200, payload=None, text=""):
        self.status = status
        self._payload = payload
        self._text = text

    async def json(self, content_type=None):
        return self._payload

    async def text(self):
        return self._text

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _Session:
    """Stands in for aiohttp.ClientSession, serving canned responses in order."""

    def __init__(self, *responses):
        self._responses = list(responses)
        self.requests: list[dict] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def get(self, url, params=None, timeout=None):
        self.requests.append(params or {})
        return self._responses.pop(0) if self._responses else _Response(200, {})


def _similar(*names) -> dict:
    return {
        "similartracks": {
            "track": [
                {"name": name, "artist": {"name": artist}} for artist, name in names
            ]
        }
    }


class ListenerFilterTests(unittest.TestCase):
    """Who hears a track: bots, AFK and deafened members do not."""

    @staticmethod
    def _member(uid, **voice):
        state = SimpleNamespace(afk=False, deaf=False, self_deaf=False, channel=None)
        for key, value in voice.items():
            setattr(state, key, value)
        return SimpleNamespace(id=uid, bot=False, voice=state)

    def test_bots_and_afk_members_are_not_listeners(self):
        afk_channel = object()
        channel = SimpleNamespace(members=[
            self._member(1),
            SimpleNamespace(id=2, bot=True, voice=None),
            self._member(3, afk=True),
            self._member(4, self_deaf=True),
            self._member(5, deaf=True),
            self._member(6, channel=afk_channel),
            self._member(7),
        ])
        guild = SimpleNamespace(afk_channel=afk_channel)

        self.assertEqual(MusicSystem._listening_members(guild, channel), [1, 7])

    def test_loop_replay_is_not_a_second_play(self):
        track = SimpleNamespace(encoded="abc", author="A", title="T")
        state = {}

        MusicSystem._note_loop_replay(state, track)

        self.assertTrue(MusicSystem._is_loop_replay(state, track))
        # The marker is used once, so a later start counts again.
        self.assertFalse(MusicSystem._is_loop_replay(state, track))

    def test_an_unmarked_restart_still_counts(self):
        track = SimpleNamespace(encoded="abc", author="A", title="T")
        other = SimpleNamespace(encoded="def", author="B", title="U")
        state = {}

        MusicSystem._note_loop_replay(state, track)

        self.assertFalse(MusicSystem._is_loop_replay(state, other))


class AutoplayHelperTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        autoplay._last_failure = None

    def _patch_session(self, session):
        return patch.object(
            autoplay,
            "aiohttp",
            SimpleNamespace(ClientSession=lambda: session, ClientTimeout=ClientTimeout),
        )

    # ── seed cleanup ──────────────────────────────────────────────

    def test_upload_noise_is_stripped_from_the_seed(self):
        self.assertEqual(
            clean_seed("Rick Astley - Topic", "Rick Astley - Never Gonna Give You Up (Official Video)"),
            ("Rick Astley", "Never Gonna Give You Up"),
        )
        self.assertEqual(
            clean_seed("Daft Punk", "Daft Punk - One More Time [Official Audio]"),
            ("Daft Punk", "One More Time"),
        )
        # VEVO channels carry the artist name with no separator at all.
        self.assertEqual(
            clean_seed("RickAstleyVEVO", "Never Gonna Give You Up (Official Music Video)"),
            ("RickAstley", "Never Gonna Give You Up"),
        )

    def test_track_qualifiers_survive_the_cleanup(self):
        self.assertEqual(
            clean_seed("Radiohead", "Creep (Live)"),
            ("Radiohead", "Creep (Live)"),
        )
        self.assertEqual(
            clean_seed("Adele", "Hello (Remix)"),
            ("Adele", "Hello (Remix)"),
        )

    def test_featured_artists_are_dropped_from_the_title(self):
        self.assertEqual(clean_seed("Calvin Harris", "This Is What You Came For (feat. Rihanna)"),
                         ("Calvin Harris", "This Is What You Came For"))

    # ── Last.fm calls ─────────────────────────────────────────────

    async def test_similar_tracks_are_parsed_from_the_response(self):
        session = _Session(_Response(200, _similar(("Muse", "Starlight"), ("Keane", "Somewhere Only We Know"))))
        with self._patch_session(session):
            pairs = await lastfm_similar("key", "Coldplay - Topic", "Coldplay - Viva La Vida (Official Video)")

        self.assertEqual(pairs, [("Muse", "Starlight"), ("Keane", "Somewhere Only We Know")])
        # The lookup must use the cleaned seed, not YouTube's raw metadata.
        self.assertEqual(session.requests[0]["artist"], "Coldplay")
        self.assertEqual(session.requests[0]["track"], "Viva La Vida")
        self.assertEqual(session.requests[0]["api_key"], "key")

    async def test_a_rejected_key_is_reported_and_returns_nothing(self):
        session = _Session(_Response(403, text='{"error":10,"message":"Invalid API key"}'))
        with self._patch_session(session), patch.object(autoplay, "log") as fake_log:
            pairs = await lastfm_similar("wrong-key", "Radiohead", "Creep")

        self.assertEqual(pairs, [])
        fake_log.warning.assert_called_once()
        self.assertIn("403", fake_log.warning.call_args[0][1])
        # A credential failure must not be retried against the raw seed.
        self.assertEqual(len(session.requests), 1)

    async def test_an_error_body_is_not_a_crash(self):
        session = _Session(_Response(200, {"error": 6, "message": "Track not found"}))
        with self._patch_session(session), patch.object(autoplay, "log") as fake_log:
            pairs = await lastfm_similar("key", "Nobody", "Nothing")

        self.assertEqual(pairs, [])
        fake_log.warning.assert_called_once()

    async def test_the_raw_seed_is_retried_when_the_cleaned_one_misses(self):
        session = _Session(
            _Response(200, {"similartracks": {"track": []}}),
            _Response(200, _similar(("Blur", "Song 2"))),
        )
        with self._patch_session(session):
            pairs = await lastfm_similar("key", "Pulp", "Pulp - Common People (Official Video)")

        self.assertEqual(pairs, [("Blur", "Song 2")])
        self.assertEqual(len(session.requests), 2)
        self.assertEqual(session.requests[0]["track"], "Common People")
        self.assertEqual(session.requests[1]["track"], "Pulp - Common People (Official Video)")

    async def test_error_33_is_reported_as_the_paywall(self):
        """Last.fm's 1 December 2026 paywall is error 33, not a broken key."""
        session = _Session(_Response(200, {"error": 33, "message": "Method requires Pro"}))
        with self._patch_session(session):
            pairs, status = await lastfm_similar_status("key", "Radiohead", "Creep")

        self.assertEqual(pairs, [])
        self.assertEqual(status, "paywall")

    async def test_a_rejected_key_is_not_called_a_paywall(self):
        session = _Session(_Response(200, {"error": 10, "message": "Invalid API key"}))
        with self._patch_session(session), patch.object(autoplay, "log"):
            _pairs, status = await lastfm_similar_status("wrong-key", "Radiohead", "Creep")

        self.assertEqual(status, "error")

    async def test_a_persistent_failure_is_logged_once(self):
        session = _Session(_Response(500, text="boom"), _Response(500, text="boom"))
        with self._patch_session(session), patch.object(autoplay, "log") as fake_log:
            await lastfm_similar("key", "Radiohead", "Creep")
            await lastfm_similar("key", "Radiohead", "Creep")

        self.assertEqual(fake_log.warning.call_count, 1)


class SearchPrefixTests(unittest.IsolatedAsyncioTestCase):
    """Searches must not end up as ``ytmsearch:ytsearch:<song>``."""

    async def test_a_prefixed_query_is_sent_unchanged(self):
        with patch.object(music_cog.wavelink.Pool, "fetch_tracks", new=AsyncMock(return_value=[])) as fetch:
            await _search_tracks("ytsearch:Radiohead - Creep")
        self.assertEqual(fetch.await_args[0][0], "ytsearch:Radiohead - Creep")

    async def test_a_bare_query_gets_the_default_prefix(self):
        with patch.object(music_cog.wavelink.Pool, "fetch_tracks", new=AsyncMock(return_value=[])) as fetch:
            await _search_tracks("Radiohead - Creep")
        self.assertEqual(fetch.await_args[0][0], "ytmsearch:Radiohead - Creep")

    async def test_a_url_is_not_prefixed(self):
        url = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
        with patch.object(music_cog.wavelink.Pool, "fetch_tracks", new=AsyncMock(return_value=[])) as fetch:
            await _search_tracks(url)
        self.assertEqual(fetch.await_args[0][0], url)


class ProviderRelatedTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_search_query_is_the_seed_itself(self):
        cog, _, _ = _build_cog()
        seed = SimpleNamespace(title="Mirrors Demo", author="Overtonight")

        with patch.object(music_cog, "_search_tracks", new=AsyncMock(return_value=[])) as search:
            await cog._provider_related(seed, set())

        self.assertEqual(search.await_args[0][0], "ytsearch:Overtonight Mirrors Demo")

    async def test_already_played_tracks_are_skipped(self):
        cog, _, _ = _build_cog()
        seed = SimpleNamespace(title="Mirrors Demo", author="Overtonight")
        played = {("overtonight", "static")}
        results = [
            SimpleNamespace(title="Static", author="Overtonight"),
            SimpleNamespace(title="Neon", author="Overtonight"),
        ]

        with patch.object(music_cog, "_search_tracks", new=AsyncMock(return_value=results)):
            related = await cog._provider_related(seed, played)

        self.assertEqual([track.title for track in related], ["Neon"])

    async def test_a_failed_search_is_not_fatal(self):
        cog, _, _ = _build_cog()
        seed = SimpleNamespace(title="Mirrors Demo", author="Overtonight")

        with patch.object(music_cog, "_search_tracks", new=AsyncMock(side_effect=RuntimeError("boom"))):
            self.assertEqual(await cog._provider_related(seed, set()), [])


class _Queue:
    def __init__(self, items=()):
        self._items = list(items)

    @property
    def is_empty(self):
        return not self._items

    def get(self):
        return self._items.pop(0)

    def clear(self):
        self._items.clear()

    def put_at(self, index, item):
        self._items.insert(index, item)

    def __len__(self):
        return len(self._items)

    def __getitem__(self, index):
        return self._items[index]

    def __iter__(self):
        return iter(self._items)


class _Player:
    def __init__(self, track):
        self.guild = SimpleNamespace(id=1)
        self.guild.voice_client = self
        self.current = track
        self.queue = _Queue()
        self.node = SimpleNamespace(identifier="node-1")
        self.playing = False
        self.paused = False
        self.connected = True
        self.channel = SimpleNamespace(id=99)
        self.played = []

    async def play(self, track, **kwargs):
        self.played.append(track)
        self.current = track
        self.playing = True

    async def disconnect(self):
        self.connected = False


def _build_cog(ghost=()):
    seed = SimpleNamespace(
        title="Seed Song", author="Seed Artist", encoded="enc-seed",
        uri="", source="youtube", length=1, artwork=None,
    )
    player = _Player(seed)
    cog = object.__new__(MusicSystem)
    cog._lastfm_key = "key"
    cog._lastfm_paywalled = False
    cog._paywall_notified = set()
    cog._guild_states = {1: {
        "loop": False, "autoplay": True, "history": deque(), "np_message": None,
        "autoplay_channel": None,
        "last_track": None, "current_track": seed, "failed_track_retry": None,
        "stuck_track": None, "ghost_queue": deque(ghost, maxlen=5),
        "ghost_seed": None, "ghost_task": None,
    }}
    cog.bot = SimpleNamespace(
        get_guild=lambda _gid: player.guild,
        http=SimpleNamespace(edit_voice_channel_status=AsyncMock()),
    )
    cog._update_np_message = AsyncMock()
    return cog, player, seed


async def _end_track(cog, player, seed, reason="finished"):
    await asyncio.wait_for(
        cog.on_wavelink_track_end(
            SimpleNamespace(player=player, track=seed, reason=reason)
        ),
        timeout=3,
    )
    # The drain path schedules a background refill; stop it so it cannot leak
    # into the next test (or log after the loop closes).
    task = cog._guild_states[1].get("ghost_task")
    if task and not task.done():
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


class AutoplayDrainTests(unittest.IsolatedAsyncioTestCase):
    """When the manual queue drains, autoplay has to actually start a track."""

    async def test_a_pending_ghost_track_continues_playback(self):
        ghost = SimpleNamespace(title="Ghost Track", author="Other Artist", encoded="enc-ghost")
        cog, player, seed = _build_cog([ghost])

        with patch.object(music_cog, "_lastfm_similar_status", new=AsyncMock(return_value=([], ""))):
            await _end_track(cog, player, seed)

        self.assertEqual([track.title for track in player.played], ["Ghost Track"])

    async def test_an_empty_ghost_queue_falls_back_to_last_fm(self):
        found = SimpleNamespace(title="Fresh Track", author="Fresh Artist", encoded="enc-new")
        cog, player, seed = _build_cog()

        with patch.object(music_cog, "_lastfm_similar_status", new=AsyncMock(return_value=([("Fresh Artist", "Fresh Track")], ""))), \
                patch.object(music_cog, "_search_tracks", new=AsyncMock(return_value=[found])):
            await _end_track(cog, player, seed)

        self.assertEqual([track.title for track in player.played], ["Fresh Track"])

    async def test_a_seed_last_fm_has_never_seen_still_continues(self):
        """Obscure uploads have no Last.fm neighbours; provider results keep going."""
        seed = SimpleNamespace(title="overtonight - mirrors demo (official video)", author="overtonight")
        cog, player, _ = _build_cog()
        player.current = seed
        results = [
            SimpleNamespace(title="overtonight - mirrors demo (official video)", author="overtonight"),
            SimpleNamespace(title="Overtonight - Mirrors Demo", author="Some Reuploads"),
            SimpleNamespace(title="overtonight - static", author="overtonight"),
        ]

        with patch.object(music_cog, "_lastfm_similar_status", new=AsyncMock(return_value=([], ""))), \
                patch.object(music_cog, "_search_tracks", new=AsyncMock(return_value=results)):
            await _end_track(cog, player, seed)

        # The seed and its re-uploads are skipped; the artist's other track plays.
        self.assertEqual([track.title for track in player.played], ["overtonight - static"])

    async def test_a_stopped_player_does_not_start_autoplay(self):
        cog, player, seed = _build_cog()
        ghost = SimpleNamespace(title="Ghost Track", author="Other Artist", encoded="enc-ghost")
        cog._guild_states[1]["ghost_queue"].append(ghost)

        with patch.object(music_cog, "IDLE_TIMEOUT", 0):
            await _end_track(cog, player, seed, reason="stopped")

        self.assertEqual(player.played, [])
        self.assertEqual(list(cog._guild_states[1]["ghost_queue"]), [])


class PaywallNoticeTests(unittest.IsolatedAsyncioTestCase):
    """Autoplay must explain Last.fm's paywall instead of staying silent."""

    async def test_a_paywalled_refill_posts_the_slash_fm_notice_once(self):
        cog, _player, seed = _build_cog()
        channel = SimpleNamespace(send=AsyncMock())
        cog._guild_states[1]["autoplay_channel"] = channel

        with patch.object(
            music_cog,
            "_lastfm_similar_status",
            new=AsyncMock(return_value=([], "paywall")),
        ), patch.object(music_cog, "_search_tracks", new=AsyncMock(return_value=[])):
            await cog._fetch_ghost_candidates(1, seed)
            await cog._fetch_ghost_candidates(1, seed)

        # One explanation per guild, not one per refill.
        channel.send.assert_awaited_once()
        text = channel.send.await_args[0][0]
        self.assertIn("1 December 2026", text)
        self.assertIn("api-keys-will-require-pro-from-1st-december", text)
        self.assertTrue(cog._lastfm_paywalled)

    async def test_enabling_autoplay_reuses_the_slash_fm_notice(self):
        from cogs.lastfm.cog import paywall_notice

        cog, _player, _seed = _build_cog()
        cog._lastfm_paywalled = True
        guild = SimpleNamespace(id=1, preferred_locale=None)

        self.assertEqual(cog.autoplay_paywall_notice(guild), paywall_notice(guild))

    async def test_a_working_call_clears_the_paywall(self):
        cog, _player, _seed = _build_cog()
        cog._lastfm_paywalled = True

        await cog._note_lastfm_status(1, "")

        self.assertFalse(cog._lastfm_paywalled)
        self.assertIsNone(cog.autoplay_paywall_notice(SimpleNamespace(id=1)))


if __name__ == "__main__":
    unittest.main()
