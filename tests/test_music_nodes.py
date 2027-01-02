"""Regression checks for resilient Lavalink discovery, failover and rescans.

The music cog talks to a pool of *public* Lavalink nodes, so most of its
resilience lives in retries, failover and reconnect pacing. These tests pin
that behaviour down without a live node.
"""

import asyncio
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from cogs.music import cog as music_cog  # noqa: E402

COG_SOURCE = (ROOT / "src/cogs/music/cog.py").read_text(encoding="utf-8")


class _NodeDown(Exception):
    """Stand-in for a Lavalink 500 as wavelink surfaces it."""

    status = 500


class HardcodedCatalogTests(unittest.TestCase):
    def test_hardcoded_lavalink_catalog_is_available(self):
        source = (ROOT / "src/config/lavalink.py").read_text(encoding="utf-8")
        assert "LAVALINK_NODES" in source
        assert '"host":' in source
        assert '"password":' in source


class StartupDeferralTests(unittest.IsolatedAsyncioTestCase):
    async def test_node_discovery_waits_for_the_startup_chain(self):
        """Probing ~30 public nodes must not compete with the bot's own boot."""
        complete = asyncio.Event()

        class _Bot:
            def __init__(self):
                self.ready_waits = 0

            async def wait_until_ready(self):
                self.ready_waits += 1

            startup_complete = complete

        bot = _Bot()
        waiter = asyncio.create_task(music_cog.wait_for_bot_startup(bot))
        await asyncio.sleep(0.05)
        assert not waiter.done()

        complete.set()
        await asyncio.wait_for(waiter, timeout=1.0)
        assert bot.ready_waits == 1


class _FakeResponse:
    def __init__(self, status, payload=None, headers=None):
        self.status = status
        self._payload = payload
        self.headers = dict(headers or {})

    async def json(self, content_type=None):
        if isinstance(self._payload, BaseException):
            raise self._payload
        return self._payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _FakeSession:
    """Answers like a Lavalink node that only serves /v4/info with a password."""

    def __init__(self, status, payload=None, *, password=None, headers=None):
        self.status = status
        self.payload = payload
        self.password = password
        self.headers = dict(headers or {})
        self.calls = []

    def get(self, url, headers=None, timeout=None):
        self.calls.append((url, dict(headers or {})))
        authorized = self.password is not None and (headers or {}).get(
            "Authorization"
        ) == self.password
        if self.password is not None and not authorized:
            return _FakeResponse(401, {"error": "Unauthorized"})
        return _FakeResponse(self.status, self.payload, self.headers)


class NodeProbeTests(unittest.TestCase):
    """The probe decides which hardcoded nodes the pool is allowed to use.

    It used to call an unauthenticated ``/version`` and require a 200, which
    only the two serenetia twins answer: everything else — including nodes that
    serve the API fine with their password — was discarded as "failed" with no
    reason logged, leaving the pool on the one host with the tightest
    loadtracks rate limit.
    """

    def setUp(self):
        from utils.music import nodes as nodes_mod

        self.nodes = nodes_mod
        self.node = {
            "host": "lava2.kasawa.pro",
            "port": 2334,
            "password": "youshallnotpass",
            "secure": False,
            "version": "v4",
        }

    def _probe(self, session):
        return asyncio.run(
            self.nodes._probe_node(session, self.node, asyncio.Semaphore(1))
        )

    def test_probe_authenticates_against_the_v4_api(self):
        session = _FakeSession(200, {"version": {"semver": "4.2.2"}})

        result = self._probe(session)

        self.assertIsNotNone(result)
        url, headers = session.calls[0]
        self.assertTrue(url.endswith("/v4/info"), url)
        self.assertEqual(headers["Authorization"], "youshallnotpass")
        self.assertFalse(
            [u for u, _ in session.calls if "/version" in u],
            "the unauthenticated /version route must not decide the pool",
        )

    def test_a_node_that_401s_without_a_password_is_usable(self):
        # millohost and kasawa answer "Who are you??" to unauthenticated calls.
        session = _FakeSession(
            200, {"version": {"semver": "4.2.2"}}, password="youshallnotpass"
        )

        self.assertIsNotNone(self._probe(session))

    def test_nodelink_is_accepted_with_its_own_v3_version(self):
        # NodeLink speaks the Lavalink v4 API but reports its own 3.x version.
        session = _FakeSession(
            200,
            {
                "version": {"semver": "3.8.1", "major": 3},
                "isNodelink": True,
            },
            headers={"iamnodelink": "true", "nodelink-api-version": "4"},
        )

        self.assertIsNotNone(self._probe(session))

    def test_nodelink_is_detected_from_response_headers(self):
        session = _FakeSession(
            200,
            {"version": {"semver": "3.8.1"}},
            headers={"IAMNodeLink": "true", "NodeLink-API-Version": "4"},
        )

        self.assertIsNotNone(self._probe(session))

    def test_an_older_nodelink_api_is_rejected(self):
        session = _FakeSession(
            200,
            {"version": {"semver": "2.9.0"}, "isNodelink": True},
            headers={"iamnodelink": "true", "nodelink-api-version": "3"},
        )

        with mock.patch.object(self.nodes.log, "debug") as log_debug:
            self.assertIsNone(self._probe(session))

        logged = " ".join(str(c) for c in log_debug.call_args_list)
        self.assertIn("NodeLink API 3 is not v4", logged)

    def test_a_lavalink_v3_node_is_rejected(self):
        session = _FakeSession(200, {"version": {"semver": "3.7.0", "major": 3}})

        with mock.patch.object(self.nodes.log, "debug") as log_debug:
            self.assertIsNone(self._probe(session))

        logged = " ".join(str(c) for c in log_debug.call_args_list)
        self.assertIn("needs Lavalink v4", logged)

    def test_a_wrong_password_is_rejected(self):
        session = _FakeSession(200, {"version": {}}, password="something-else")

        with mock.patch.object(self.nodes.log, "debug") as log_debug:
            self.assertIsNone(self._probe(session))

        logged = " ".join(str(c) for c in log_debug.call_args_list)
        self.assertIn("Probe rejected lava2.kasawa.pro:2334", logged)
        self.assertIn("401", logged)

    def test_a_200_that_is_not_lavalink_is_rejected(self):
        session = _FakeSession(200, ValueError("not json"))

        self.assertIsNone(self._probe(session))

        session = _FakeSession(200, {"hello": "cloudflare"})
        with mock.patch.object(self.nodes.log, "info"):
            self.assertIsNone(self._probe(session))

    def test_every_rejection_is_logged_with_its_reason(self):
        with mock.patch.object(self.nodes.log, "debug") as log_debug:
            self.assertIsNone(self._probe(_FakeSession(530, {})))

        logged = " ".join(str(c) for c in log_debug.call_args_list)
        self.assertIn("Probe rejected lava2.kasawa.pro:2334", logged)
        self.assertIn("530", logged)

    def test_rejections_stay_out_of_the_info_log(self):
        """An unreachable node is expected, so its probe is debug noise."""
        with mock.patch.object(self.nodes.log, "debug") as log_debug, \
                mock.patch.object(self.nodes.log, "info") as log_info:
            self.assertIsNone(self._probe(_FakeSession(530, {})))

        self.assertTrue(log_debug.called)
        self.assertFalse(log_info.called)


class RescanBackoffTests(unittest.TestCase):
    """An empty pool must not wait an hour before trying again."""

    def test_full_pool_rescans_hourly(self):
        full = music_cog._MAX_CONNECT_NODES
        self.assertEqual(music_cog._next_rescan_delay(full, 0), 3600)
        self.assertEqual(music_cog._next_rescan_delay(full + 2, 45), 3600)

    def test_partial_pool_retries_sooner_than_a_full_one(self):
        partial = music_cog._MAX_CONNECT_NODES - 1
        self.assertEqual(
            music_cog._next_rescan_delay(partial, 0), music_cog._NODE_PARTIAL_INTERVAL
        )

    def test_private_pool_target_stays_partial_until_private_slots_fill(self):
        full_public = music_cog._MAX_CONNECT_NODES
        self.assertEqual(
            music_cog._next_rescan_delay(full_public, 0, target=full_public + 1),
            music_cog._NODE_PARTIAL_INTERVAL,
        )
        self.assertEqual(
            music_cog._next_rescan_delay(full_public + 1, 0, target=full_public + 1),
            3600,
        )

    def test_empty_pool_starts_at_the_minimum(self):
        self.assertEqual(
            music_cog._next_rescan_delay(0, 0), music_cog._NODE_RETRY_MIN
        )

    def test_empty_pool_backs_off_then_caps(self):
        self.assertEqual(music_cog._next_rescan_delay(0, 30), 60)
        self.assertEqual(music_cog._next_rescan_delay(0, 120), 240)
        self.assertEqual(
            music_cog._next_rescan_delay(0, 3600), music_cog._NODE_RETRY_MAX
        )


class PlayerOpRetryTests(unittest.TestCase):
    """`_player_op` is the single retry/failover wrapper for player actions."""

    def test_retries_transient_500_with_failover(self):
        attempts = {"count": 0}
        failovers = {"count": 0}

        async def operation():
            attempts["count"] += 1
            if attempts["count"] < 3:
                raise _NodeDown("status=500")
            return "played"

        async def failover():
            failovers["count"] += 1

        with mock.patch.object(music_cog, "_LAVELINK_500_DELAY", 0):
            result = asyncio.run(
                music_cog._player_op(operation, failover=failover)
            )

        self.assertEqual(result, "played")
        self.assertEqual(attempts["count"], 3)
        self.assertEqual(failovers["count"], 2)

    def test_gives_up_after_the_retry_budget(self):
        attempts = {"count": 0}

        async def operation():
            attempts["count"] += 1
            raise _NodeDown("status=500")

        with mock.patch.object(music_cog, "_LAVELINK_500_DELAY", 0):
            with self.assertRaises(_NodeDown):
                asyncio.run(music_cog._player_op(operation))

        self.assertEqual(attempts["count"], music_cog._LAVELINK_500_RETRIES)

    def test_non_transient_errors_are_not_retried(self):
        attempts = {"count": 0}

        async def operation():
            attempts["count"] += 1
            raise ValueError("bad track identifier")

        with self.assertRaises(ValueError):
            asyncio.run(music_cog._player_op(operation))

        self.assertEqual(attempts["count"], 1)

    def test_detects_the_wrapped_error_shapes(self):
        self.assertTrue(music_cog._is_lavalink_500(_NodeDown("status=500")))
        self.assertTrue(
            music_cog._is_lavalink_500(RuntimeError("500 Internal Server Error"))
        )
        self.assertFalse(music_cog._is_lavalink_500(ValueError("nope")))


class ConnectCandidateTests(unittest.IsolatedAsyncioTestCase):
    """A node that hangs must not cost the rest of the pool.

    ``Pool.connect`` walks the nodes it is given one after another, so a batch
    call plus one timeout cancelled every node queued behind the hanging one.
    That left the pool on serenetia alone, where every search is answered with
    429, and /play resolved nothing at all.
    """

    async def test_a_hanging_candidate_does_not_block_the_others(self):
        cog  = object.__new__(music_cog.MusicSystem)
        cog.bot = object()
        slow = mock.Mock(identifier="slow.example:2333")
        fast = mock.Mock(identifier="fast.example:2333")

        async def fake_connect(*, nodes, client=None):
            if nodes[0].identifier == slow.identifier:
                await asyncio.sleep(60)      # handshake that never completes
            return {}

        async def fake_wait(identifiers, timeout=8.0):
            return [n for n in (slow, fast) if n.identifier in identifiers]

        cog._wait_for_connected_nodes = fake_wait

        closed = []
        async def fake_close(node):
            closed.append(node)

        with mock.patch.object(music_cog.wavelink.Pool, "connect", fake_connect), \
                mock.patch.object(music_cog, "close_node", fake_close), \
                mock.patch.object(music_cog, "_CONNECT_TIMEOUT", 0.05):
            results = await asyncio.gather(
                cog._connect_candidate(slow),
                cog._connect_candidate(fast),
            )

        self.assertEqual(results, [False, True])
        self.assertEqual(closed, [slow])

    async def test_a_candidate_that_never_reports_ready_is_not_counted(self):
        cog  = object.__new__(music_cog.MusicSystem)
        cog.bot = object()
        node = mock.Mock(identifier="quiet.example:2333")

        async def fake_connect(*, nodes, client=None):
            return {}

        async def fake_wait(identifiers, timeout=8.0):
            return []

        cog._wait_for_connected_nodes = fake_wait

        closed = []
        async def fake_close(node):
            closed.append(node)

        with mock.patch.object(music_cog.wavelink.Pool, "connect", fake_connect), \
                mock.patch.object(music_cog, "close_node", fake_close):
            self.assertFalse(await cog._connect_candidate(node))
        self.assertEqual(closed, [node])

    def test_the_pool_is_never_filled_by_one_batch_call(self):
        self.assertIn("self._connect_candidate(node) for node in targets", COG_SOURCE)
        self.assertNotIn("Pool.connect(nodes=targets", COG_SOURCE)


class NodeFailureCooldownTests(unittest.IsolatedAsyncioTestCase):
    """A failed handshake must wait before another attempt, not loop."""

    async def test_a_candidate_that_never_reports_ready_enters_cooldown(self):
        cog = object.__new__(music_cog.MusicSystem)
        cog.bot = object()
        node = mock.Mock(identifier="quiet.example:2333")

        async def fake_connect(*, nodes, client=None):
            return {}

        async def fake_wait(identifiers, timeout=8.0):
            return []

        async def fake_close(node):
            pass

        cog._wait_for_connected_nodes = fake_wait
        with mock.patch.object(music_cog.wavelink.Pool, "connect", fake_connect), \
                mock.patch.object(music_cog, "close_node", fake_close):
            self.assertFalse(await cog._connect_candidate(node))
        self.assertTrue(cog._node_in_cooldown("quiet.example:2333"))

    def test_cooldown_expires_and_allows_a_retry(self):
        cog = object.__new__(music_cog.MusicSystem)
        with mock.patch.object(music_cog._time, "monotonic", return_value=1000.0):
            cog._remember_node_failure("quiet.example:2333")
            self.assertTrue(cog._node_in_cooldown("quiet.example:2333"))
        with mock.patch.object(
            music_cog._time, "monotonic",
            return_value=1000.0 + music_cog._NODE_FAILURE_COOLDOWN + 1,
        ):
            self.assertFalse(cog._node_in_cooldown("quiet.example:2333"))
        self.assertNotIn("quiet.example:2333", cog._node_failures)

    async def test_failed_candidate_events_do_not_schedule_another_top_up(self):
        cog = object.__new__(music_cog.MusicSystem)
        cog._closing = False
        cog._connecting = False
        cog._discarding_nodes = {"quiet.example:2333"}
        cog._node_failures = {}
        cog.bot = mock.Mock()
        node = mock.Mock(identifier="quiet.example:2333")
        node.status = music_cog.wavelink.NodeStatus.DISCONNECTED

        await cog.on_wavelink_node_closed(node, [])
        await cog.on_wavelink_node_disconnected(mock.Mock(node=node))

        self.assertFalse(cog.bot.loop.create_task.called)

    async def test_a_cooled_down_node_disconnect_does_not_reconnect(self):
        cog = object.__new__(music_cog.MusicSystem)
        cog._closing = False
        cog._connecting = False
        cog._discarding_nodes = set()
        cog._node_failures = {"quiet.example:2333": (1e18, 1)}
        cog.bot = mock.Mock()
        node = mock.Mock(identifier="quiet.example:2333")
        node.status = music_cog.wavelink.NodeStatus.DISCONNECTED

        await cog.on_wavelink_node_disconnected(mock.Mock(node=node))

        self.assertFalse(cog.bot.loop.create_task.called)


class WavelinkApiTests(unittest.TestCase):
    """Guards against drifting back onto wavelink 2 API names."""

    def test_failover_uses_the_live_node_switch(self):
        self.assertIn("await player.switch_node(new_node)", COG_SOURCE)
        # `Player.node` is read-only in wavelink 3; assigning it raised
        # AttributeError, which silently disabled every failover path.
        self.assertNotIn("player.node = new_node", COG_SOURCE)

    def test_player_health_uses_the_connected_property(self):
        self.assertIn("bool(player.connected)", COG_SOURCE)
        self.assertNotIn('"is_connected"', COG_SOURCE)

    def test_full_pool_skips_discovery(self):
        self.assertIn("skipping discovery", COG_SOURCE)
        self.assertIn("if capacity <= 0:", COG_SOURCE)

    def test_lost_nodes_top_the_pool_back_up(self):
        self.assertIn("self.startup_connect(retry_delay=5)", COG_SOURCE)
        self.assertIn("async def on_wavelink_node_disconnected", COG_SOURCE)
        self.assertIn("occupied_ids", COG_SOURCE)

    def test_inactive_and_external_disconnects_are_handled(self):
        self.assertIn("async def on_wavelink_inactive_player", COG_SOURCE)
        self.assertIn("async def on_voice_state_update", COG_SOURCE)

    def test_playlist_results_queue_every_track(self):
        self.assertIn("isinstance(results, wavelink.Playlist)", COG_SOURCE)
        self.assertIn("_MAX_TRACKS_PER_PLAY", COG_SOURCE)

    def test_only_play_is_exposed_as_a_slash_command(self):
        """Discord caps global application commands at 100.

        This bot already sits at that ceiling: exposing the music controls as
        hybrid commands pushed ``cogs.notifier`` over the limit and stopped it
        from loading. Only ``/play`` may be a slash command; the rest stay
        prefix commands (and buttons on the panel).
        """
        import re

        self.assertIn('@commands.hybrid_command(\n        name="play"', COG_SOURCE)
        for name in (
            "pause", "resume", "skip", "stop", "loop", "autoplay", "queue",
            "like", "liked", "unlike", "nowplaying", "volume", "disconnect",
            "musicstatus",
        ):
            pattern = re.compile(rf'@commands\.command\(\s*name="{name}"')
            self.assertTrue(pattern.search(COG_SOURCE), f"{name} should stay prefix-only")

    def test_slash_invocations_are_deferred(self):
        self.assertIn("async def cog_before_invoke", COG_SOURCE)
        self.assertIn("await interaction.response.defer()", COG_SOURCE)
