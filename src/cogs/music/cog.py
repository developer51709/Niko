import asyncio
import ipaddress
import os
import random
import re
import time as _time
from collections import deque
from itertools import islice
from urllib.parse import urlparse

import aiohttp
import discord
import wavelink
from discord import app_commands
from discord.ext import commands

from config.emojis import get_emoji
from utils import logging as log
from utils.discord_extras import set_voice_status
from utils.music import (
    GHOST_QUEUE_LEN,
    HISTORY_LEN,
    IDLE_TIMEOUT,
    MAX_QUEUE_SHOW,
    SOURCE_COLOURS,
    _CONNECT_TIMEOUT,
    _START_DISCOVERY_DELAY,
    _MAX_CONNECT_NODES,
    _SPOTIFY_ALBUM_RE,
    _SPOTIFY_PLAYLIST_RE,
    _SPOTIFY_TRACK_RE,
    _SpotifyClient,
    _find_responsive_nodes,
    _fmt_dur,
    _lastfm_similar_status,
    _node_catalog,
    _node_identifier,
    _normalize_spotify_reference,
    _source_colour,
    clean_seed,
    msg,
)
from utils.lastfm.client import LastFmClient, LastFmError
from utils.music.database import MusicDatabase
from utils.music.nodes import close_node, close_pool, wait_for_bot_startup
from cogs.music.views import _build_np_view, _fill, _track_artwork
from utils.prefix_manager import resolve_prefix

from utils.command_locales import command_texts

CMDS = command_texts(__package__)


# ─── Retry helper for transient Lavalink failures ───────────────────────────
# Lavalink occasionally returns 500 Internal Server Error on player operations
# (e.g. /v4/sessions/.../players/...) when the node is momentarily overloaded
# or a session is stale.  This helper retries the operation a few times with
# a short back-off so the user sees a working result instead of an error.
_LAVELINK_500_RETRIES = 3
_LAVELINK_500_DELAY   = 1.0  # seconds between retries

# Playback start verification — a node accepting ``play()`` does not mean it
# actually began streaming (free nodes frequently accept and then never start).
_TRACK_START_TIMEOUT = 6.0  # wait for TrackStart before failing over
_TRACK_START_RETRY   = 8.0  # wait after switching to another node

# Lavalink search prefixes. ``wavelink.Playable.search`` prepends the ``source``
# prefix itself, so a query that already carries one has to be passed with
# ``source=None``. Without this, "ytsearch:Song" went out as
# "ytmsearch:ytsearch:Song": Lavalink searched YouTube Music for the literal text
# "ytsearch:Song", whose matches are empty or unrelated — which is why every
# autoplay candidate search came back with nothing to play.
#: Artwork is proxied through the site for the Activity, so the fetch is bounded
#: and cannot be pointed at the host's own network.
_ARTWORK_MAX_BYTES = 4 * 1024 * 1024
_ARTWORK_TIMEOUT = 8.0


def _safe_artwork_url(url: str) -> bool:
    """Only fetch public HTTPS artwork, never a local or private address."""
    try:
        parsed = urlparse(str(url or ""))
    except Exception:
        return False
    if parsed.scheme != "https" or not parsed.hostname:
        return False
    host = parsed.hostname.lower()
    if host in {"localhost", "localhost.localdomain"}:
        return False
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return True
    return not (
        address.is_private or address.is_loopback or address.is_link_local
        or address.is_reserved or address.is_multicast
    )


async def _fetch_artwork(url: str) -> tuple[bytes | None, str | None]:
    """Download one track's artwork, rejecting anything that is not an image."""
    if not _safe_artwork_url(url):
        return None, None
    timeout = aiohttp.ClientTimeout(total=_ARTWORK_TIMEOUT)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.get(url, headers={"User-Agent": "Niko music activity"}) as response:
            if response.status != 200:
                return None, None
            try:
                declared = int(response.headers.get("Content-Length") or 0)
            except (TypeError, ValueError):
                declared = 0
            if declared > _ARTWORK_MAX_BYTES:
                return None, None
            data = await response.read()
            if not data or len(data) > _ARTWORK_MAX_BYTES:
                return None, None
            content_type = (response.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if not content_type.startswith("image/"):
                if data[:3] == b"\xff\xd8\xff":
                    content_type = "image/jpeg"
                elif data[:8] == b"\x89PNG\r\n\x1a\n":
                    content_type = "image/png"
                elif data[:6] in (b"GIF87a", b"GIF89a"):
                    content_type = "image/gif"
                elif data[:4] == b"RIFF" and data[8:12] == b"WEBP":
                    content_type = "image/webp"
                else:
                    return None, None
            return data, content_type


def _scrobble_threshold_ms(length_ms: int) -> int:
    """How long Last.fm requires of a track before it counts as a play.

    Tracks shorter than 30 seconds never scrobble; longer ones need half their
    length, capped at four minutes.
    """
    if int(length_ms or 0) < 30_000:
        return 0
    return min(int(length_ms) // 2, 240_000)


#: Activity controls that are DJ-gated, matching the now-playing panel and the
#: commands. Pause/resume is deliberately not in the set.
_ACTIVITY_DJ_ACTIONS = frozenset({
    "skip", "previous", "stop", "toggle_loop", "toggle_autoplay", "volume",
    "queue_remove", "queue_move", "queue_jump", "queue_clear", "queue_shuffle",
    "playlist_play",
})

_SEARCH_PREFIXES = (
    "ytsearch:", "ytmsearch:", "scsearch:", "spsearch:", "amsearch:", "dzsearch:", "ymsearch:",
)


async def _search_tracks(query: str, node=None):
    """wavelink search that respects a source prefix already inside the query."""
    if query.strip().lower().startswith(_SEARCH_PREFIXES):
        return await wavelink.Playable.search(query, source=None, node=node)
    return await wavelink.Playable.search(query, node=node)


def _title_key(author: str, title: str) -> str:
    """Normalised title used to spot a re-upload of the same song.

    Upload noise is stripped and a leading "Artist - " is dropped, because
    re-uploads by other channels keep it even when the author does not match.
    """
    name = clean_seed(author or "", title or "")[1]
    if " - " in name:
        name = name.split(" - ", 1)[1]
    return "".join(ch for ch in name.lower() if ch.isalnum())


# Node pool maintenance.
_NODE_RESCAN_INTERVAL = 3600.0  # full pool: hourly top-up
_NODE_PARTIAL_INTERVAL = 600.0  # some capacity, but below the target
_NODE_RETRY_MIN       = 30.0    # empty pool: retry fast, then back off
_NODE_RETRY_MAX       = 300.0
# A node whose handshake fails (including one that opens a websocket but never
# reports ready) waits before another attempt. This stops a broken node from
# being retried every few seconds and flooding the logs.
_NODE_FAILURE_COOLDOWN     = 300.0   # first retry delay (seconds)
_NODE_FAILURE_COOLDOWN_MAX = 3600.0  # longest retry delay (seconds)

# /play resolution bounds. A playlist URL can expand to hundreds of tracks and
# every one of them costs a Lavalink search, so both the count and the total
# time spent resolving are capped.
_MAX_TRACKS_PER_PLAY  = 50
# Pacing 50 searches needs more than the old 45 s.
_PLAY_RESOLVE_BUDGET  = 60.0

# Lavalink rate-limits ``/loadtracks`` per node. Expanding a playlist used to
# fire one search per track back to back, which the public nodes answer with
# ``429 Too Many Requests``: nothing gets resolved and the wavelink logger
# floods. A short gap between searches, widened further after a 429, keeps
# resolution going while the first track is already playing.
_PLAY_RESOLVE_DELAY     = 0.35
_PLAY_RESOLVE_DELAY_MAX = 3.0

# Attempts per playlist entry when the node rate-limits the search.
_PLAY_SEARCH_ATTEMPTS = 3


def _is_rate_limited(exc: BaseException) -> bool:
    """True when Lavalink answered ``429`` to a loadtracks request.

    The status attribute is the only reliable signal. A node that answers with
    a plain-text body — serenetia replies ``Too many loadtrack requests`` —
    makes wavelink raise ``NodeException(status=429)`` with no message, so
    ``str(exc)`` is the literal ``"None"`` and matching on the text alone never
    fires. ``LavalinkException`` also carries ``status`` when the body is JSON.
    """
    if getattr(exc, "status", None) == 429:
        return True
    message = str(exc).lower()
    return (
        "429" in message
        or "too many loadtrack requests" in message
        or "too many requests" in message
    )


def _next_search_delay(delay: float, exc: BaseException | None = None) -> float:
    """Gap before the next Lavalink search while a playlist is expanded.

    A ``429`` doubles the gap, capped at ``_PLAY_RESOLVE_DELAY_MAX``; any other
    outcome eases it back towards ``_PLAY_RESOLVE_DELAY`` so a node that has
    recovered is not left permanently slow.
    """
    if exc is not None and _is_rate_limited(exc):
        return min(delay * 2, _PLAY_RESOLVE_DELAY_MAX)
    return max(_PLAY_RESOLVE_DELAY, delay / 2)


def _is_lavalink_500(exc: BaseException) -> bool:
    """Return True if the exception is a transient Lavalink 500 error."""
    status = getattr(exc, "status", None)
    if status == 500:
        return True
    # wavelink wraps the HTTP status in the exception args / message
    msg = str(exc).lower()
    return "status=500" in msg or "internal server error" in msg


def _player_gone(exc: BaseException) -> bool:
    """True when the node answered that it has no player for this guild.

    ``Player.connected`` only describes the Discord side. A node that
    reconnects without resuming starts a fresh Lavalink session and forgets
    every player, while the wavelink player object here still looks healthy;
    the node then answers ``404 Not Found`` on
    ``/v4/sessions/<id>/players/<guild>`` for every control. Retrying that can
    never succeed, so it is answered by clearing the dead session instead.
    """
    return getattr(exc, "status", None) in (404, 410)


def _next_rescan_delay(
    connected: int,
    previous: float,
    target: int = int(_MAX_CONNECT_NODES),
) -> float:
    """Seconds to wait before the next node rescan.

    * full pool — hourly top-up only;
    * partial pool — retry every ten minutes to fill the missing capacity;
    * empty pool — fast exponential backoff, so a boot where every public
      node is down does not leave music dead until the next hourly tick.

    ``target`` includes the extra slots reserved for private nodes. Without
    it, a pool with three public nodes connected looked full even when a
    private node was disconnected, so the private node stayed out for an hour.
    """
    if connected <= 0:
        return min(max(previous * 2, _NODE_RETRY_MIN), _NODE_RETRY_MAX)
    if connected < max(1, int(target)):
        return _NODE_PARTIAL_INTERVAL
    return _NODE_RESCAN_INTERVAL


def _node_outdated(node, entry: dict | None) -> bool:
    """True when a pooled node no longer matches its catalogue entry.

    A node that was removed from the catalogue is outdated, and so is one whose
    password the owner just changed — otherwise a fixed password would only
    take effect after a restart.
    """
    if entry is None:
        return True
    configured = str(getattr(node, "password", "") or "")
    return bool(configured) and configured != str(entry.get("password") or "")


async def _player_op(
    coro_factory,
    retries: int = _LAVELINK_500_RETRIES,
    failover=None,
):
    """Execute a player coroutine with automatic retry and node failover.

    ``coro_factory`` is a *callable* that returns a new coroutine each time
    it is called — this avoids ``RuntimeError: cannot reuse already awaited
    coroutine`` when retrying.

    ``failover`` is an optional async callable invoked after each Lavalink 500
    error to switch the player to a different node.  It receives no arguments
    and is expected to reassign ``player.node`` before the next retry.
    """
    last_exc: BaseException | None = None
    for attempt in range(retries):
        try:
            return await coro_factory()
        except Exception as exc:
            if _is_lavalink_500(exc) and attempt < retries - 1:
                last_exc = exc
                node_id = getattr(exc, "node", None)
                node_label = getattr(node_id, "identifier", "unknown") if node_id else "unknown"
                log.warning(
                    "Music",
                    f"Lavalink 500 on node {node_label} "
                    f"(attempt {attempt + 1}/{retries}), failing over…",
                )
                if failover:
                    try:
                        await failover()
                    except Exception as fo_exc:
                        log.warning("Music", f"Failover failed: {fo_exc}")
                await asyncio.sleep(_LAVELINK_500_DELAY)
            else:
                raise
    raise last_exc  # pragma: no cover


def _wavelink_player(player):
    """Return ``player`` only when it is a real :class:`wavelink.Player`.

    ``ctx.voice_client`` can instead be a plain ``discord.VoiceClient`` (for
    example when the bot was connected manually through an eval command);
    those objects have no ``playing``/``queue``/``current`` attributes and
    cannot run the music player.
    """
    return player if isinstance(player, wavelink.Player) else None


# ─── Voice handshake ────────────────────────────────────────────────────────
# A node can answer every REST call (info, loadtracks, player lookups) and
# still fail or stall on the player PATCH that opens the Discord voice socket.
# wavelink awaits that handshake without any timeout and answers a failure with
# a silent ``Player.disconnect()``, so the bot was pulled into the channel and
# straight back out of it while the only trace was a 20 second connect timeout
# and "not connected to any music servers" — even though every node was up.
_VOICE_HANDSHAKE_TIMEOUT = 6.0    # per node; public nodes answer in milliseconds
_VOICE_HANDSHAKE_BUDGET  = 13.0   # total, so the handshake finishes inside the 20s connect timeout
_VOICE_NUDGE_DELAY       = 5.0    # ask Discord for the voice update again after this long
_VOICE_NODE_BACKOFF      = 600.0  # keep a node out of the voice path this long

_voice_backoff_until: dict[str, float] = {}


class VoiceHandshakeError(wavelink.WavelinkException):
    """No node completed the Discord voice handshake for a player.

    Distinct from a pool problem: the nodes are connected and answering REST,
    they just could not open the voice socket. The music commands report that
    separately so a healthy pool is never described as empty.
    """


def _voice_error_text(exc: BaseException) -> str:
    """The node's own words for a rejected handshake, never a bare timeout."""
    status = getattr(exc, "status", None)
    detail = getattr(exc, "error", None) or str(exc) or type(exc).__name__
    if status:
        return f"HTTP {status} {detail}".strip()
    return f"{type(exc).__name__}: {detail}"


def _connected_nodes() -> list:
    return [
        node for node in wavelink.Pool.nodes.values()
        if node.status is wavelink.NodeStatus.CONNECTED
    ]


def _voice_blocked_identifiers() -> set[str]:
    now = _time.monotonic()
    return {ident for ident, until in _voice_backoff_until.items() if until > now}


def _mark_voice_blocked(node) -> None:
    _voice_backoff_until[node.identifier] = _time.monotonic() + _VOICE_NODE_BACKOFF


def _clear_voice_blocked(node) -> None:
    _voice_backoff_until.pop(node.identifier, None)


def _node_is_private(node) -> bool:
    """True for owner-added nodes, which take priority over public nodes."""
    return getattr(node, "_niko_private", False) is True


def _voice_candidates(current, nodes: list | None = None) -> list:
    """Nodes to try for the voice handshake, most likely to succeed first.

    Private nodes lead the handshake so the owner's faster nodes take new
    sessions. Within the same group the player's current node stays first, and
    nodes that recently failed the handshake are tried last.
    """
    blocked = _voice_blocked_identifiers()
    pool = _connected_nodes() if nodes is None else list(nodes)
    if current is not None and current not in pool:
        pool.append(current)

    def rank(node):
        return (
            node.identifier in blocked,   # known-bad nodes go last
            not _node_is_private(node),   # owner nodes before public nodes
            node is not current,          # keep a working session where it is
            len(node.players),
            node.identifier,
        )

    return sorted(pool, key=rank)


class MusicPlayer(wavelink.Player):
    """Wavelink player with a bounded, failover-aware voice handshake.

    Two wavelink 3.5 behaviours are corrected here:

    * A failed handshake is answered with a silent ``disconnect()`` — the bot
      left the channel with no explanation; the voice update is now sent to the
      next node instead, with the reason logged.
    * ``CancelledError`` is treated as its own connection timer expiring, which
      turned external cancellation into a misleading timeout message.
    """

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._voice_failure   = asyncio.Event()
        self._voice_dispatch  = asyncio.Event()   # a voice server update arrived
        self._voice_error: str | None = None

    async def _adopt_node(self, node) -> None:
        """Move the player's bookkeeping to the node that took the handshake."""
        if node is self.node:
            return
        previous = self.node
        previous._players.pop(self.guild.id, None)
        try:
            await previous._destroy_player(self.guild.id)
        except Exception:
            # The handshake never completed there, so a 404 is the normal
            # answer; the player must not stay behind on the old node.
            pass
        self._node = node
        node._players[self.guild.id] = self

    async def _dispatch_voice_update(self) -> None:
        """Hand Discord's voice credentials to a node that can actually use them.

        The payload is identical for every node, so one that cannot open the
        voice socket is skipped and the next one is asked instead of the player
        being dropped.
        """
        voice = self._voice_state.get("voice") or {}
        session_id = voice.get("session_id")
        token      = voice.get("token")
        endpoint   = voice.get("endpoint")
        channel_id = self._voice_state.get("channel_id")
        if not session_id or not token or not endpoint or self.guild is None:
            log.warning(
                "Music",
                "Voice update arrived without a token/endpoint — waiting for the next one.",
            )
            return

        payload = {"voice": {
            "sessionId": session_id,
            "token":     token,
            "endpoint":  endpoint,
            "channelId": channel_id,
        }}

        self._voice_dispatch.set()

        failures: list[str] = []
        deadline = _time.monotonic() + _VOICE_HANDSHAKE_BUDGET
        for node in _voice_candidates(self.node):
            budget = deadline - _time.monotonic()
            if budget <= 0.5:
                failures.append("ran out of time before trying another node")
                break
            attempt_timeout = min(_VOICE_HANDSHAKE_TIMEOUT, budget)
            started = _time.monotonic()
            try:
                await asyncio.wait_for(
                    node._update_player(self.guild.id, data=payload),
                    attempt_timeout,
                )
            except asyncio.TimeoutError:
                failures.append(
                    f"{node.identifier} did not answer within "
                    f"{attempt_timeout:.0f}s"
                )
            except Exception as exc:
                failures.append(
                    f"{node.identifier} refused it ({_voice_error_text(exc)})"
                )
            else:
                await self._adopt_node(node)
                self._connected = True
                self._connection_event.set()
                _clear_voice_blocked(node)
                log.info(
                    "Music",
                    f"Voice handshake accepted by {node.identifier} in "
                    f"{(_time.monotonic() - started) * 1000:.0f}ms.",
                )
                return

            _mark_voice_blocked(node)
            log.warning(
                "Music",
                f"Voice handshake failed — {failures[-1]}; trying the next node.",
            )

        self._voice_error = "; ".join(failures) or "no connected music server answered"
        self._voice_failure.set()
        log.warning(
            "Music", f"Voice handshake failed on every node: {self._voice_error}"
        )

    async def _nudge_voice_state(self, *, self_mute: bool, self_deaf: bool) -> None:
        """Ask Discord for the voice credentials again when none arrived.

        Discord drops a voice-state change that lands too close to the previous
        one — leaving a player the node no longer had and rejoining on the next
        tick is exactly that case. No voice server update follows, so the
        handshake never starts and the join waits out the whole connect timeout
        without a reason. One repeat produces a fresh update.
        """
        try:
            await asyncio.wait_for(self._voice_dispatch.wait(), _VOICE_NUDGE_DELAY)
            return
        except asyncio.TimeoutError:
            pass
        if self._connected or self._voice_failure.is_set():
            return
        log.warning(
            "Music",
            f"Discord sent no voice update for {self.channel} — asking once more.",
        )
        try:
            await self.guild.change_voice_state(
                channel=self.channel, self_mute=self_mute, self_deaf=self_deaf
            )
        except Exception as exc:
            log.warning("Music", f"Voice state retry failed: {exc}")

    async def connect(
        self,
        *,
        timeout: float = 10.0,
        reconnect: bool,
        self_deaf: bool = False,
        self_mute: bool = False,
    ) -> None:
        if self.channel is discord.utils.MISSING:
            raise wavelink.InvalidChannelStateException(
                'Use "discord.VoiceChannel.connect(cls=...)" to connect a Player.'
            )

        if not self._guild:
            self._guild = self.channel.guild

        # Choose the node before Discord is asked to move the bot: a node whose
        # voice path is broken would otherwise pull it into the channel and out
        # again, and a working node had to clean that up afterwards.
        blocked = _voice_blocked_identifiers()
        for node in _voice_candidates(self.node):
            if node.identifier in blocked:
                continue
            if node is not self.node:
                log.info(
                    "Music",
                    f"Voice handshake routed to {node.identifier} instead of "
                    f"{self.node.identifier}.",
                )
            self._node = node
            break

        self.node._players[self._guild.id] = self
        assert self.guild is not None
        await self.guild.change_voice_state(
            channel=self.channel,
            self_mute=self_mute,
            self_deaf=self_deaf,
        )

        connected_waiter = asyncio.create_task(self._connection_event.wait())
        failure_waiter   = asyncio.create_task(self._voice_failure.wait())
        nudge_waiter     = asyncio.create_task(
            self._nudge_voice_state(self_mute=self_mute, self_deaf=self_deaf)
        )
        try:
            done, pending = await asyncio.wait(
                {connected_waiter, failure_waiter},
                timeout=timeout,
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
            if self._connection_event.is_set():
                return
            if failure_waiter in done:
                # Nothing more will arrive: leave the channel here so the bot
                # does not sit in it while the command reports the failure.
                await self.disconnect(force=True)
                raise VoiceHandshakeError(
                    self._voice_error or "no node accepted the voice handshake"
                )
            raise asyncio.TimeoutError(
                f"Unable to connect to {self.channel} as it exceeded the timeout "
                f"of {timeout} seconds."
            )
        except asyncio.CancelledError:
            await self.disconnect(force=True)
            raise
        finally:
            nudge_waiter.cancel()
            await asyncio.gather(nudge_waiter, return_exceptions=True)


class MusicSystem(commands.Cog):
    """Music system — artwork cards, control panel, multi-source, autoplay."""

    def __init__(self, bot: commands.Bot):
        self.bot        = bot
        self.connected  = False
        self._connecting = False
        # Set during unload so node-closed events do not schedule reconnects or
        # top-ups while the process is shutting down.
        self._closing = False
        # Labels of Lavalink nodes currently in the pool (host:port).
        self._node_labels: list[str] = []
        # Owner-saved nodes by identifier (host:port). The public status page
        # needs to know which pool entries are private so it can withhold their
        # hosts; keeping the mapping here means it does not have to read the
        # music database on every status poll.
        self._private_nodes: dict[str, dict] = {}
        # Connected nodes the pool should hold, including one extra slot for
        # each private node. Updated every rescan so loss of a private node is
        # noticed while public nodes are still connected.
        self._pool_target = int(_MAX_CONNECT_NODES)
        self._rescan_task: asyncio.Task | None = None
        # Failed node handshakes by identifier: (retry_after monotonic, count).
        self._node_failures: dict[str, tuple[float, int]] = {}
        # Candidates being closed after a failed handshake. Their close events
        # must not count as losing a pool node or schedule a top-up.
        self._discarding_nodes: set[str] = set()

        # { guild_id: { loop, autoplay, history, np_message, last_track } }
        self._guild_states: dict[int, dict] = {}

        # DJ role per guild, read once and cached until this process changes
        # it. ``None`` means the guild has no DJ role, so everyone may control.
        self._dj_roles: dict[int, int | None] = {}

        # YouTube autocomplete cache: { lower_query: (monotonic_ts, [Choice, ...]) }
        self._autocomplete_cache: dict[str, tuple[float, list]] = {}

        # Per-guild TrackStart waiters used by /play to verify that the node
        # really started streaming before the now-playing panel is sent.
        self._track_start_events: dict[int, asyncio.Event] = {}

        # Spotify links resolve without credentials (public embed page); the
        # Web API is only used when both env vars are present, as an extra hop
        # that still works for tracks and albums.
        sp_id     = os.environ.get("SPOTIFY_CLIENT_ID")
        sp_secret = os.environ.get("SPOTIFY_CLIENT_SECRET")
        self._spotify = _SpotifyClient(sp_id or "", sp_secret or "")
        log.debug(
            "Music",
            "Spotify URL support enabled"
            + (" (Web API + embed fallback)." if self._spotify.has_credentials else " (embed lookup only)."),
        )

        self._lastfm_key: str | None = os.environ.get("LASTFM_API_KEY")
        if self._lastfm_key:
            log.debug("Music", "Last.fm autoplay enabled.")
        # Last.fm's 1 December 2026 paywall answers error 33 for every read.
        # Once that is known, autoplay says why instead of sitting silent, and
        # the flag clears by itself if the key ever gets a Pro subscription.
        self._lastfm_paywalled = False
        # Guilds already told about the paywall, so a refill per track cannot
        # turn the explanation into a wall of the same message.
        self._paywall_notified: set[int] = set()

        # Scrobbling writes to the member's linked account, so it needs both the
        # API key and the shared secret (to sign the write). Opt-in is stored in
        # the music database and only ever covers tracks that member requested.
        self._lastfm_writer: LastFmClient | None = None
        lastfm_secret = os.environ.get("LASTFM_API_SECRET", "")
        if self._lastfm_key and lastfm_secret:
            self._lastfm_writer = LastFmClient(self._lastfm_key, api_secret=lastfm_secret)
        self._scrobble_tasks: set[asyncio.Task] = set()

        # Experimental: show the panel's "Open Player" button. Discord only
        # accepts LAUNCH_ACTIVITY for an app with Activities enabled and a URL
        # mapping in the Developer Portal, so this stays off until the owner
        # turns it on.
        self.activity_enabled = os.environ.get(
            "MUSIC_ACTIVITY_ENABLED", ""
        ).strip().lower() in {"1", "true", "yes", "on"}

        # Wire the slash autocomplete callback to the /play search parameter
        try:
            self.play.autocomplete("search")(self._play_autocomplete)
        except Exception as exc:
            log.warning("Music", f"Could not attach play autocomplete: {exc}")

    async def cog_load(self):
        # Start after the cog is registered so shutdown can cancel the task
        # cleanly instead of leaving an orphaned reconnect loop behind.
        self._rescan_task = asyncio.create_task(self._node_rescan_loop())

    async def cog_unload(self):
        self._closing = True
        if self._lastfm_writer is not None:
            try:
                await self._lastfm_writer.close()
            except Exception:
                pass
        for task in list(self._scrobble_tasks):
            task.cancel()
        if self._rescan_task and not self._rescan_task.done():
            self._rescan_task.cancel()
            try:
                await self._rescan_task
            except asyncio.CancelledError:
                pass
        # Close the nodes and their HTTP sessions; wavelink's own close leaves
        # each node's aiohttp session open for the process to warn about.
        await close_pool()

    async def _node_rescan_loop(self):
        # Discovery is optional during startup: it waits for the bot's own
        # startup chain to finish, then gives the post-ready background work
        # (command feed, presence) a head start before probing public nodes.
        await wait_for_bot_startup(self.bot)
        delay = _START_DISCOVERY_DELAY
        while not self.bot.is_closed():
            if delay:
                await asyncio.sleep(delay)
            try:
                await self.startup_connect()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("Lavalink", f"Node rescan failed: {exc}")
            # Rescans are deliberately long-running and bounded: they top up
            # missing capacity without needlessly reconnecting healthy nodes.
            delay = _next_rescan_delay(len(self._node_labels), delay, self._pool_target)

    def _state(self, guild_id: int) -> dict:
        if guild_id not in self._guild_states:
            self._guild_states[guild_id] = {
                "loop":        False,
                "autoplay":    False,
                "history":     deque(maxlen=HISTORY_LEN),
                "np_message":  None,
                # Text channel to explain a failed autoplay refill in. The
                # panel message wins when it exists; this covers a channel
                # whose panel has been deleted.
                "autoplay_channel": None,
                # Set when the member who switched autoplay on has beta mode
                # enabled: the refill then uses the local algorithm. The member
                # is kept so switching beta mode off takes effect on the next
                # refill, without waiting for autoplay to be toggled.
                "autoplay_beta": False,
                "autoplay_beta_user": None,
                "last_track":  None,
                # Track selected for playback. This remains available while
                # Wavelink is processing a node handoff or event update.
                "current_track": None,
                # Track/node pair already retried after a Lavalink load failure.
                "failed_track_retry": None,
                # Track already skipped once after Lavalink reported it stuck.
                "stuck_track": None,
                # Autoplay "ghost queue": pre-resolved Last.fm suggestions
                # that play only when the manual queue runs dry. It never
                # feeds tracks into player.queue, so manual queue changes
                # are never disturbed by autoplay.
                "ghost_queue": deque(maxlen=GHOST_QUEUE_LEN),
                "ghost_seed":  None,   # (artist, title) it was seeded from
                "ghost_task":  None,   # pending background refill task
            }
        return self._guild_states[guild_id]

    # ─── AUTOPLAY GHOST QUEUE ────────────────────

    def _clear_ghost(self, guild_id: int):
        """Drop all autoplay suggestions and cancel any pending refill.

        Called on /stop, disconnect, and when autoplay is toggled off, so a
        stale ghost queue can never leak into a fresh listening session.
        """
        state = self._guild_states.get(guild_id)
        if not state:
            return
        task = state.get("ghost_task")
        if task and not task.done():
            task.cancel()
        state["ghost_task"] = None
        state["ghost_queue"].clear()
        state["ghost_seed"] = None

    def _ghost_seed_from_player(self, player, fallback=None):
        """Pick the track the next ghost-queue refill should follow.

        Priority: the last manually queued track (the queue tail, i.e. what
        will be playing when the manual queue finally drains) → the currently
        playing track → the caller-provided fallback.
        """
        if player is not None:
            try:
                if not player.queue.is_empty:
                    return player.queue[-1]
            except Exception:
                pass
            if getattr(player, "current", None):
                return player.current
        return fallback

    def _remember_autoplay_channel(self, guild_id: int, channel) -> None:
        """Keep the channel whose members asked for autoplay."""
        if channel is not None:
            self._state(guild_id)["autoplay_channel"] = channel

    def autoplay_paywall_notice(self, source=None) -> str | None:
        """The ``/fm`` paywall notice, when Last.fm has refused with error 33.

        Returns ``None`` until a call has actually been refused, so autoplay
        never claims a paywall on a key that works.
        """
        if not getattr(self, "_lastfm_paywalled", False):
            return None
        from cogs.lastfm.cog import paywall_notice

        return paywall_notice(source)

    async def _note_lastfm_status(self, guild_id: int, status: str) -> None:
        """Track the paywall and explain it once per guild.

        ``status`` comes from :func:`utils.music.autoplay.lastfm_similar_status`:
        ``"paywall"`` is error 33, ``""`` is an answer that also proves the
        subscription is active again.
        """
        if status == "paywall":
            self._lastfm_paywalled = True
            await self._announce_autoplay_paywall(guild_id)
        elif status == "":
            self._lastfm_paywalled = False

    async def _announce_autoplay_paywall(self, guild_id: int) -> None:
        """Post the ``/fm`` paywall notice once in the channel that enabled it."""
        if guild_id in self._paywall_notified:
            return
        state = self._state(guild_id)
        channel = getattr(state.get("np_message"), "channel", None) or state.get(
            "autoplay_channel"
        )
        if channel is None:
            return
        guild = self.bot.get_guild(guild_id) if getattr(self, "bot", None) else None
        from cogs.lastfm.cog import paywall_notice

        try:
            await channel.send(paywall_notice(guild))
        except Exception as exc:  # a notice must never break playback
            log.debug("Music", f"Autoplay paywall notice failed: {exc}")
            return
        self._paywall_notified.add(guild_id)

    def _schedule_ghost_refill(
        self,
        guild_id: int,
        seed_track=None,
        delay: float = 1.0,
    ):
        """Queue a background refill of the autoplay ghost queue.

        Coalesced per guild: scheduling a new refill cancels any pending one,
        so a burst of manual /play adds only triggers one Last.fm round trip.
        """
        state = self._state(guild_id)
        if not (self._lastfm_key and state.get("autoplay")):
            return
        task = state.get("ghost_task")
        if task and not task.done():
            task.cancel()
        state["ghost_task"] = asyncio.create_task(
            self._ghost_refill_task(guild_id, seed_track, delay)
        )

    async def _ghost_refill_task(self, guild_id: int, seed_track, delay: float):
        """Background refill: resolve similar tracks for the current seed and
        replace the ghost queue with them (deduped against history)."""
        try:
            await asyncio.sleep(delay)
            state = self._state(guild_id)
            if not (self._lastfm_key and state.get("autoplay")):
                return

            guild  = self.bot.get_guild(guild_id)
            player = guild.voice_client if guild else None
            seed   = self._ghost_seed_from_player(player, seed_track)
            if seed is None:
                return
            seed_key = ((seed.author or "").lower(), (seed.title or "").lower())
            if seed_key == ("", ""):
                return

            # Nothing changed since the last fill — don't burn a Last.fm call.
            if state.get("ghost_seed") == seed_key and state.get("ghost_queue"):
                return

            candidates = await self._fetch_ghost_candidates(guild_id, seed)
            if not candidates:
                return
            state["ghost_queue"].clear()
            state["ghost_queue"].extend(candidates)
            state["ghost_seed"] = seed_key
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            log.error("Music", f"Ghost queue refill failed: {exc}")
        finally:
            state = self._guild_states.get(guild_id)
            if state:
                state["ghost_task"] = None

    async def _beta_autoplay_enabled(self, user_id: int, guild_id: int | None = None) -> bool:
        """Whether *user_id* has early access: premium server or beta mode."""
        try:
            from utils.premium import has_early_access

            return await has_early_access(self.bot.cxn, guild_id, int(user_id))
        except Exception as exc:
            log.debug("Music", f"Early access check failed: {exc}")
            return False

    async def _beta_autoplay_candidates(self, guild_id: int, seed) -> list:
        """The local algorithm's picks, resolved to playable tracks.

        Reads the liked songs of the members in the voice channel, scores them
        against the playing artist, and keeps at most two tracks per artist and
        one per song. A pick is only queued when a search result matches it.
        """
        from utils.music import beta_autoplay as beta
        from utils.music.database import MusicDatabase

        guild = self.bot.get_guild(guild_id)
        player = guild.voice_client if guild else None
        channel = getattr(player, "channel", None)
        listeners = self._listening_members(guild, channel, 25)
        if not listeners:
            return []

        likes: list = []
        history: list = []
        try:
            db = MusicDatabase()
            await db.ensure(self.bot)
            for user_id in listeners:
                likes.extend(await db.get_liked(user_id, limit=50))
                history.extend(await db.get_plays(user_id, limit=50))
        except Exception as exc:
            log.debug("Music", f"Beta autoplay taste read failed: {exc}")
            return []
        if not likes and not history:
            return []

        seed_identity = beta.song_identity(seed.author, seed.title)
        picks = beta.select(
            beta.score_taste(likes, history, seed_identity), GHOST_QUEUE_LEN
        )
        tracks: list = []
        for pick in picks:
            row = pick.row
            uri = str(row.get("uri") or "").strip()
            query = uri or f"ytsearch:{row.get('author', '')} - {row.get('title', '')}"
            try:
                results = await asyncio.wait_for(_search_tracks(query), timeout=10)
            except Exception:
                continue
            track = beta.pick_result(results, pick.song, int(row.get("length_ms") or 0))
            if track is not None:
                tracks.append(track)
        return tracks

    @staticmethod
    def _track_identity(track):
        """Stable identity for one track, across a loop replay."""
        return (
            getattr(track, "encoded", None)
            or (getattr(track, "author", ""), getattr(track, "title", ""))
        )

    @classmethod
    def _note_loop_replay(cls, state, track) -> None:
        """Mark the start that loop mode will produce for this track."""
        state["loop_replay"] = cls._track_identity(track)

    @classmethod
    def _is_loop_replay(cls, state, track) -> bool:
        """Whether this start is loop mode replaying the track it marked."""
        replay = state.pop("loop_replay", None)
        return replay is not None and replay == cls._track_identity(track)

    @staticmethod
    def _listening_members(guild, channel, limit: int = 50) -> list[int]:
        """The members who can hear the track: no bots, AFK or deafened members."""
        afk_channel = getattr(guild, "afk_channel", None)
        listeners: list[int] = []
        for member in (getattr(channel, "members", None) or ()):
            if getattr(member, "bot", False):
                continue
            voice = getattr(member, "voice", None)
            if voice is not None:
                if (
                    getattr(voice, "afk", False)
                    or getattr(voice, "deaf", False)
                    or getattr(voice, "self_deaf", False)
                ):
                    continue
                if (
                    afk_channel is not None
                    and getattr(voice, "channel", None) == afk_channel
                ):
                    continue
            listeners.append(member.id)
            if len(listeners) >= limit:
                break
        return listeners

    def _record_plays(self, guild, track) -> None:
        """Add one play of *track* to every listener's history.

        A track counts as played for the members who were in the voice channel
        and could hear it when it started. The write runs in the background: a
        slow database must never delay playback.
        """
        player = self._player_for_guild(guild)
        channel = getattr(player, "channel", None)
        listeners = self._listening_members(guild, channel, 50)
        if not listeners:
            return

        async def _write() -> None:
            try:
                db = MusicDatabase()
                await db.ensure(self.bot)
                await db.record_plays(listeners, track)
            except Exception as exc:
                log.debug("Music", f"Play history write failed: {exc}")

        asyncio.create_task(_write())

    async def _fetch_ghost_candidates(self, guild_id: int, seed) -> list:
        """Resolve up to GHOST_QUEUE_LEN Last.fm-similar tracks for the seed,
        skipping anything already played or already suggested."""
        artist_raw = (seed.author or "").strip()
        title_raw  = (seed.title  or "").strip()
        if not artist_raw and not title_raw:
            return []

        state = self._state(guild_id)
        played: set[tuple[str, str]] = set()
        for item in state["history"]:
            key = ((item.author or "").lower(), (item.title or "").lower())
            if key != ("", ""):
                played.add(key)
        if state.get("last_track"):
            played.add((
                (state["last_track"].author or "").lower(),
                (state["last_track"].title  or "").lower(),
            ))
        for item in state.get("ghost_queue", ()):
            played.add(((item.author or "").lower(), (item.title or "").lower()))
        played.add((artist_raw.lower(), title_raw.lower()))

        # Beta mode replaces Last.fm as the source of picks. Last.fm stays the
        # fallback, so an empty or thin result never stops the queue. The mode
        # is re-checked here, so `.beta disable` applies to the next refill.
        beta_user = state.get("autoplay_beta_user")
        if beta_user:
            state["autoplay_beta"] = await self._beta_autoplay_enabled(beta_user, guild_id)
        if state.get("autoplay_beta"):
            beta_found = await self._beta_autoplay_candidates(guild_id, seed)
            if beta_found:
                return beta_found

        similars, status = await _lastfm_similar_status(
            self._lastfm_key, artist_raw, title_raw
        )
        await self._note_lastfm_status(guild_id, status)
        found: list = []
        for similar_artist, similar_title in similars:
            if (similar_artist.lower(), similar_title.lower()) in played:
                continue
            try:
                # Bound the search: a hung request would keep this background
                # refill alive forever and block every later refill.
                results = await asyncio.wait_for(
                    _search_tracks(f"ytsearch:{similar_artist} - {similar_title}"),
                    timeout=10,
                )
            except Exception:
                continue
            if not results:
                continue
            track = results[0] if isinstance(results, list) else results
            found.append(track)
            played.add((similar_artist.lower(), similar_title.lower()))
            if len(found) >= GHOST_QUEUE_LEN:
                break

        if not found:
            # Last.fm has never scrobbled this upload (demos, local edits,
            # small artists), so there is nothing to be "similar" to. Continue
            # from the provider's own related results instead of dead-airing.
            found = await self._provider_related(seed, played)
        return found

    async def _provider_related(self, seed, played: set, node=None) -> list:
        """Continuation candidates when Last.fm knows nothing about the seed.

        The search results for the seed itself always include its neighbours.
        Candidates whose cleaned title matches the seed are dropped, which
        leaves the same artist's other uploads rather than a re-upload of the
        track that just ended.
        """
        artist = (seed.author or "").strip()
        title = (seed.title or "").strip()
        # Search the cleaned seed: "(Official Video)" and a repeated artist
        # prefix only dilute relevance.
        query = " ".join(part for part in clean_seed(artist, title) if part)
        if not query:
            return []

        try:
            results = await asyncio.wait_for(
                _search_tracks(f"ytsearch:{query}", node=node), timeout=10
            )
        except Exception as exc:
            log.warning("Music", f"Autoplay related search failed: {exc}")
            return []
        if not results:
            return []

        seed_title = _title_key(artist, title)
        related: list = []
        for track in list(results):
            key = ((track.author or "").lower(), (track.title or "").lower())
            if key in played:
                continue
            if _title_key(track.author or "", track.title or "") == seed_title:
                continue
            related.append(track)
            played.add(key)
            if len(related) >= GHOST_QUEUE_LEN:
                break
        return related

    # ─── NODE FAILOVER ──────────────────────────

    def _get_alt_node(self, exclude=None):
        """Return the best connected node, optionally excluding one.

        Used by the retry helper to switch to a different Lavalink node when
        the current one returns a transient 500 error. Private nodes come
        first, then the least busy node.
        """
        candidates = [
            node for node in wavelink.Pool.nodes.values()
            if node.status is wavelink.NodeStatus.CONNECTED
            and node is not exclude
        ]
        if not candidates:
            return None
        candidates.sort(key=lambda node: (
            not _node_is_private(node),
            len(node.players),
            node.identifier,
        ))
        return candidates[0]

    async def _failover_player(self, player, track=None):
        """Move a player onto a different Lavalink node, resuming playback.

        ``Player.node`` is read-only in wavelink 3, so the live switch has to go
        through :meth:`wavelink.Player.switch_node`, which tears down the old
        session, re-dispatches the voice state and replays the current track.
        Returns True when the player is streaming on the new node again.
        """
        old_node = getattr(player, "node", None)
        new_node = self._get_alt_node(exclude=old_node)
        if not new_node:
            log.warning("Music", "No alternative Lavalink node available for failover.")
            return False

        if not getattr(player, "connected", False):
            # Nothing to carry over — the next /play opens a fresh session.
            return False

        log.info(
            "Music",
            f"Failing over from {getattr(old_node, 'identifier', '?')} "
            f"to {new_node.identifier}.",
        )

        try:
            await player.switch_node(new_node)
        except Exception as exc:
            log.warning("Music", f"Failover to {new_node.identifier} failed: {exc}")
            # A failed live switch leaves the player half-migrated (wavelink
            # warns about stale state), so drop it rather than keep a player
            # that no node can drive.
            try:
                await player.disconnect()
            except Exception:
                pass
            return False

        # switch_node already replays the current track; only push the track
        # explicitly when the node never had it loaded.
        if track is not None and track != player.current:
            try:
                await player.play(track)
            except Exception as exc:
                log.warning("Music", f"Failover playback resume failed: {exc}")
                return False

        return True

    def _make_failover(self, player, track=None):
        """Create a failover callable for _player_op."""
        async def _do_failover():
            return await self._failover_player(player, track)
        return _do_failover

    async def _await_track_start(self, event: asyncio.Event, timeout: float) -> bool:
        """Wait for :meth:`on_wavelink_track_start` to confirm real playback."""
        try:
            await asyncio.wait_for(event.wait(), timeout=timeout)
            return True
        except asyncio.TimeoutError:
            return False

    async def cog_before_invoke(self, ctx: commands.Context) -> None:
        """Acknowledge slash invocations up front.

        Voice connects and node switching routinely take longer than Discord's
        three-second window, and an unacknowledged interaction cannot be
        answered at all. Deferring here covers every music command at once.
        """
        interaction = getattr(ctx, "interaction", None)
        if interaction is None or interaction.response.is_done():
            return
        try:
            await interaction.response.defer()
        except Exception as exc:
            log.debug("Music", f"Could not defer the interaction: {exc}")

    # ─── DJ ROLE ──────────────────────────────────

    async def _dj_role(self, guild_id: int) -> int | None:
        """The guild's DJ role, cached until this process changes it.

        A music-database outage must not lock every control for everyone, so a
        failed read behaves like a guild with no DJ role.
        """
        if guild_id in self._dj_roles:
            return self._dj_roles[guild_id]
        try:
            db = MusicDatabase()
            await db.ensure(self.bot)
            role_id = await db.get_dj_role(guild_id)
        except Exception as exc:
            log.warning("Music", f"Could not read the DJ role for {guild_id}: {exc}")
            return None
        self._dj_roles[guild_id] = role_id
        return role_id

    async def is_dj(self, member) -> bool:
        """Whether a member may use the playback controls.

        Managers keep access on purpose: a guild whose DJ role was deleted or
        left unassigned would otherwise have no way back into its own controls.
        """
        guild = getattr(member, "guild", None)
        if guild is None:
            return True
        role_id = await self._dj_role(guild.id)
        if role_id is None:
            return True
        permissions = getattr(member, "guild_permissions", None)
        if permissions is not None and (permissions.manage_guild or permissions.administrator):
            return True
        return any(getattr(role, "id", None) == role_id for role in getattr(member, "roles", ()))

    async def _require_dj(self, ctx: commands.Context) -> bool:
        """Gate a command; sends the refusal when the member is not a DJ."""
        if await self.is_dj(ctx.author):
            return True
        await ctx.send(msg(ctx, "dj_only"))
        return False

    async def panel_allowed(self, interaction: discord.Interaction) -> bool:
        """Gate a panel button press, answering with an ephemeral refusal."""
        if await self.is_dj(interaction.user):
            return True
        try:
            await interaction.response.send_message(msg(interaction, "dj_only"), ephemeral=True)
        except Exception:
            pass
        return False

    async def _can_configure_dj(self, ctx: commands.Context) -> bool:
        permissions = getattr(ctx.author, "guild_permissions", None)
        if permissions is not None and (permissions.manage_guild or permissions.administrator):
            return True
        await ctx.send(msg(ctx, "dj_manage_only"))
        return False

    # ─── WEB ACTIVITY PANEL ───────────────────────

    def _activity_member(self, guild_id, user_id, channel_id):
        """Resolve the guild and member the Activity claims to act for.

        The client only supplies ids; membership, the voice channel and the DJ
        decision are all read from the bot's own cache on every call.
        """
        guild = self.bot.get_guild(int(guild_id)) if getattr(self, "bot", None) else None
        if guild is None:
            return None, None, {"ok": False, "error": "guild_unavailable"}
        member = guild.get_member(int(user_id))
        if member is None:
            return None, None, {"ok": False, "error": "not_a_member"}
        expected = self._activity_voice_channel(guild, channel_id)
        voice_state = getattr(member, "voice", None)
        member_channel = getattr(voice_state, "channel", None) if voice_state else None
        if expected and member_channel is not None and member_channel.id != expected:
            return None, None, {"ok": False, "error": "not_in_channel"}
        return guild, member, None

    def _activity_voice_channel(self, guild, channel_id) -> int | None:
        """The voice channel a panel belongs to, or ``None`` when it names none.

        The Activity is launched from the now-playing panel, which lives in a
        text channel, so the ``channel_id`` it reports is that text channel and
        no member is ever "in" it. Comparing it with the member's voice channel
        refused every launch and left the panel on its loading screen. When the
        reported channel is not a voice channel, the room to compare is the one
        the bot is playing in.
        """
        if not channel_id:
            return None
        try:
            wanted = int(channel_id)
        except (TypeError, ValueError):
            return None
        lookup = getattr(guild, "get_channel", None)
        if lookup is None:
            return wanted
        channel = lookup(wanted)
        voice_kinds = (discord.ChannelType.voice, discord.ChannelType.stage_voice)
        if getattr(channel, "type", None) in voice_kinds:
            return wanted
        player = self._player_for_guild(guild)
        return getattr(getattr(player, "channel", None), "id", None)

    async def activity_artwork(self, guild_id, user_id, channel_id=None) -> dict:
        """The current track's artwork bytes, for the Activity's image proxy."""
        guild, member, problem = self._activity_member(guild_id, user_id, channel_id)
        if problem:
            return problem
        player = self._player_for_guild(guild)
        track = getattr(player, "current", None) or self._state(guild.id).get("current_track")
        url = _track_artwork(track) if track is not None else None
        if not url:
            return {"ok": False, "error": "no_artwork"}
        try:
            data, content_type = await _fetch_artwork(url)
        except Exception as exc:
            log.debug("Music", f"Activity artwork fetch failed: {exc}")
            return {"ok": False, "error": "artwork_unavailable"}
        if not data:
            return {"ok": False, "error": "artwork_unavailable"}
        return {"ok": True, "data": data, "content_type": content_type}

    # ────────────────────────────────────────────── Last.fm scrobbling ──
    def _mark_requester(self, track, user_id: int | None) -> None:
        """Remember who asked for this track without disturbing other extras."""
        if user_id is None:
            return
        try:
            extras = dict(getattr(track, "extras", None) or {})
            extras["requester_id"] = int(user_id)
            track.extras = extras
        except Exception:
            pass

    def _schedule_scrobble(self, coroutine) -> None:
        task = asyncio.create_task(coroutine)
        self._scrobble_tasks.add(task)
        task.add_done_callback(self._scrobble_tasks.discard)

    async def _lastfm_session_key(self, user_id: int) -> str | None:
        """The member's linked Last.fm session key, if the site stored one."""
        pool = getattr(self.bot, "cxn", None)
        if pool is None:
            return None
        try:
            from cogs.lastfm import _store

            row = await _store.get_account_row(pool, int(user_id))
        except Exception:
            return None
        key = str((row or {}).get("session_key") or "").strip()
        return key or None

    async def _scrobble_session(self, user_id: int) -> str | None:
        """The session key to scrobble with, or ``None`` when not permitted."""
        if self._lastfm_writer is None:
            return None
        try:
            if not await MusicDatabase().scrobble_enabled(int(user_id)):
                return None
        except Exception:
            return None
        return await self._lastfm_session_key(user_id)

    async def _notify_now_playing(self, track, user_id: int) -> None:
        try:
            session_key = await self._scrobble_session(user_id)
            if not session_key:
                return
            await self._lastfm_writer.update_now_playing(
                session_key,
                artist=track.author or "Unknown",
                title=track.title or "Unknown",
                duration=(int(track.length // 1000) if track.length else None),
            )
        except Exception as exc:
            log.debug("Music", f"Last.fm now-playing update skipped: {exc}")

    async def _scrobble_track(self, track, user_id: int, played_at: int) -> None:
        try:
            session_key = await self._scrobble_session(user_id)
            if not session_key:
                return
            await self._lastfm_writer.scrobble(
                session_key,
                artist=track.author or "Unknown",
                title=track.title or "Unknown",
                timestamp=played_at,
                duration=(int(track.length // 1000) if track.length else None),
            )
        except Exception as exc:
            log.debug("Music", f"Last.fm scrobble skipped: {exc}")

    def _scrobble_started(self, guild, track) -> None:
        # Wavelink stores extras as an attribute namespace, not a dict, so a
        # plain ``.get`` raised AttributeError on every track start.
        extras = getattr(track, "extras", None)
        requester = getattr(extras, "requester_id", None)
        if requester is None and isinstance(extras, dict):
            requester = extras.get("requester_id")
        self._state(guild.id)["scrobble"] = (
            {
                "track": track,
                "user_id": int(requester),
                "started_at": _time.time(),
                # Playback progress, not wall-clock time: a paused track must
                # not earn a scrobble by sitting paused for minutes.
                "progress_ms": 0,
            }
            if requester
            else None
        )
        if requester and self._lastfm_writer is not None:
            self._schedule_scrobble(self._notify_now_playing(track, int(requester)))

    def _scrobble_progress(self, player, position: int) -> None:
        """Record the furthest position Lavalink reported for the active track."""
        guild = getattr(player, "guild", None)
        if guild is None:
            return
        candidate = self._state(guild.id).get("scrobble")
        if not candidate or candidate.get("track") != getattr(player, "current", None):
            return
        length = int(getattr(candidate["track"], "length", 0) or 0)
        listened = int(position or 0)
        if length:
            listened = min(listened, length)
        if listened > candidate.get("progress_ms", 0):
            candidate["progress_ms"] = listened

    def _scrobble_finished(self, guild, track, reason: str) -> None:
        """Scrobble a naturally finished track once it passed Last.fm's threshold."""
        candidate = self._state(guild.id).get("scrobble")
        self._state(guild.id)["scrobble"] = None
        if not candidate or candidate.get("track") != track or reason != "finished":
            return
        listened_ms = int(candidate.get("progress_ms", 0) or 0)
        threshold = _scrobble_threshold_ms(int(getattr(track, "length", 0) or 0))
        if threshold <= 0 or listened_ms < threshold:
            return
        self._schedule_scrobble(
            self._scrobble_track(track, candidate["user_id"], int(candidate["started_at"]))
        )

    async def activity_snapshot(self, guild_id, user_id, channel_id=None) -> dict:
        """Everything the Activity panel draws, read fresh from the player."""
        guild, member, problem = self._activity_member(guild_id, user_id, channel_id)
        if problem:
            return problem

        player = self._player_for_guild(guild)
        state = self._state(guild.id)
        track = (player.current if player else None) or state.get("current_track")
        voice_channel = getattr(player, "channel", None) if player else None
        dj_role = await self._dj_role(guild.id)
        is_dj = await self.is_dj(member)

        queue = []
        if player is not None:
            queue = [
                {
                    "index": index,
                    "title": getattr(item, "title", "") or "Unknown",
                    "author": getattr(item, "author", "") or "",
                    "uri": getattr(item, "uri", "") or "",
                    "length": int(getattr(item, "length", 0) or 0),
                }
                for index, item in enumerate(islice(player.queue, 30))
            ]

        autoplay_queue = []
        if state.get("autoplay"):
            autoplay_queue = [
                {
                    "title": getattr(item, "title", "") or "Unknown",
                    "author": getattr(item, "author", "") or "",
                    "length": int(getattr(item, "length", 0) or 0),
                }
                for item in islice(state.get("ghost_queue") or (), 8)
            ]

        playlists = []
        try:
            db = MusicDatabase()
            if await db.ensure(self.bot):
                for row in (await db.shared_playlists(guild.id))[:20]:
                    playlists.append({
                        "id": row["playlist_id"],
                        "name": row["name"],
                        "count": int(row.get("track_count") or 0),
                        "owner_id": str(row["owner_id"]),
                        "can_edit": (
                            row["owner_id"] == member.id
                            or bool(await db.is_playlist_editor(
                                row["playlist_id"], member.id,
                            ))
                        ),
                    })
        except Exception as exc:
            log.debug("Music", f"Activity playlist list skipped: {exc}")

        listeners = 0
        if voice_channel is not None:
            listeners = len([
                seen for seen in getattr(voice_channel, "members", [])
                if not getattr(seen, "bot", False)
            ])

        return {
            "ok": True,
            "guild": {"id": str(guild.id), "name": guild.name},
            "channel": (
                {"id": str(voice_channel.id), "name": voice_channel.name}
                if voice_channel is not None else None
            ),
            "track": {
                "title": getattr(track, "title", "") or "Unknown",
                "author": getattr(track, "author", "") or "",
                "uri": getattr(track, "uri", "") or "",
                "artwork": _track_artwork(track) or "",
                "length": int(getattr(track, "length", 0) or 0),
                "source": getattr(track, "source", "") or "",
            } if track else None,
            "position": int(getattr(player, "position", 0) or 0) if player else 0,
            "playing": bool(getattr(player, "playing", False)) if player else False,
            "paused": bool(getattr(player, "paused", False)) if player else False,
            "volume": int(getattr(player, "volume", 100) or 0) if player else 100,
            "loop": bool(state.get("loop")),
            "autoplay": bool(state.get("autoplay")),
            "queue": queue,
            "queue_count": len(player.queue) if player is not None else 0,
            "autoplay_queue": autoplay_queue,
            "playlists": playlists,
            "listeners": listeners,
            "dj_required": dj_role is not None,
            "user": {"id": str(member.id), "is_dj": is_dj},
            # The Activity's own presence uses the bot's picture as its small
            # badge, so every listening status carries Niko's identity.
            "bot_avatar_url": str(
                getattr(getattr(getattr(self.bot, "user", None), "display_avatar", None), "url", "") or ""
            ),
            "updated_at": int(_time.time() * 1000),
        }

    async def activity_playlist(self, guild_id, user_id, channel_id, name) -> dict:
        """One shared playlist and its tracks, for the Activity's expandable cards.

        The playlist is looked up by name inside the member's guild, so a name
        from another server can never expose its rows. Each track carries the
        member id that added it for the Activity to render as a mention.
        """
        guild, member, problem = self._activity_member(guild_id, user_id, channel_id)
        if problem:
            return problem
        name = str(name or "").strip()
        if not name:
            return {"ok": False, "error": "playlist_not_found"}
        db = MusicDatabase()
        if not await db.ensure(self.bot):
            return {"ok": False, "error": "db_unavailable"}
        try:
            playlist = await db.shared_playlist(guild.id, name)
            if playlist is None:
                return {"ok": False, "error": "playlist_not_found"}
            rows = await db.shared_tracks(playlist["playlist_id"])
        except Exception as exc:
            log.debug("Music", f"Activity playlist lookup failed for {name!r}: {exc}")
            return {"ok": False, "error": "db_unavailable"}
        tracks = []
        for row in rows:
            added_by = int(row["added_by"] or 0)
            added_member = guild.get_member(added_by) if added_by else None
            added_by_name = (
                getattr(added_member, "display_name", None)
                or getattr(added_member, "global_name", None)
                or getattr(added_member, "name", None)
            )
            tracks.append({
                "title": row["title"] or "Unknown",
                "author": row["author"] or "",
                "uri": row["uri"] or "",
                "length": int(row["length_ms"] or 0),
                "added_by": str(added_by) if added_by else None,
                # The mention renders with this name even when the Activity's
                # separate name-resolver endpoint is unavailable in the iframe.
                "added_by_name": str(added_by_name) if added_by_name else None,
            })
        return {
            "ok": True,
            "playlist": {
                "id": playlist["playlist_id"],
                "name": playlist["name"],
                "owner_id": str(playlist["owner_id"]),
                "count": len(tracks),
            },
            "tracks": tracks,
        }

    async def _queue_playlist_rows(self, player, guild, rows, requester_id: int) -> int:
        """Resolve a shared playlist's rows and queue them, Activity-style."""
        state = self._state(guild.id)
        added = 0
        deadline = _time.monotonic() + _PLAY_RESOLVE_BUDGET
        for row in rows[:_MAX_TRACKS_PER_PLAY]:
            if _time.monotonic() >= deadline:
                break
            query = (row.get("uri") or "").strip() or (
                f"{row['title']} {row.get('author') or ''}"
            ).strip()
            try:
                results = await _search_tracks(query, node=player.node)
            except Exception as exc:
                log.debug("Music", f"Activity playlist search failed for {query!r}: {exc}")
                continue
            if not results:
                continue
            try:
                track = next(iter(results))
            except StopIteration:
                continue
            self._mark_requester(track, requester_id)
            if not player.playing and added == 0:
                await _player_op(
                    lambda t=track: player.play(t),
                    failover=self._make_failover(player, track),
                )
                state["current_track"] = track
            else:
                player.queue.put(track)
            added += 1
        return added

    async def activity_control(self, guild_id, user_id, action, value=None, channel_id=None) -> dict:
        """Apply one Activity control, then return the fresh snapshot.

        Pause/resume stays open to everyone, matching the now-playing panel.
        Everything that changes what is playing or how loud is DJ-gated.
        """
        guild, member, problem = self._activity_member(guild_id, user_id, channel_id)
        if problem:
            return problem
        player = self._player_for_guild(guild)
        if player is None:
            return {"ok": False, "error": "no_player"}
        if action in _ACTIVITY_DJ_ACTIONS and not await self.is_dj(member):
            return {"ok": False, "error": "dj_only"}

        state = self._state(guild.id)
        try:
            if action == "toggle_pause":
                await _player_op(lambda: player.pause(not player.paused))
            elif action == "skip":
                if not getattr(player, "playing", False):
                    return {"ok": False, "error": "nothing_playing"}
                await _player_op(lambda: player.skip(force=True))
            elif action == "previous":
                history = state.get("history") or deque()
                if not history:
                    return {"ok": False, "error": "no_history"}
                previous = history.pop()
                if player.current is not None:
                    player.queue.put_at(0, player.current)
                try:
                    await _player_op(lambda t=previous: player.play(t))
                except Exception:
                    # Give the entry back so a failed replay does not eat history.
                    history.append(previous)
                    raise
                state["current_track"] = previous
                self._schedule_ghost_refill(guild.id)
            elif action == "stop":
                state["loop"] = False
                state["current_track"] = None
                self._clear_ghost(guild.id)
                player.queue.clear()
                await _player_op(lambda: player.stop())
            elif action == "toggle_loop":
                state["loop"] = not state["loop"]
            elif action == "toggle_autoplay":
                if not self._lastfm_key:
                    return {"ok": False, "error": "autoplay_unavailable"}
                state["autoplay"] = not state["autoplay"]
                if state["autoplay"]:
                    state["autoplay_beta_user"] = member.id
                    state["autoplay_beta"] = await self._beta_autoplay_enabled(member.id, guild.id)
                    self._schedule_ghost_refill(guild.id)
                    if self._lastfm_paywalled:
                        await self._announce_autoplay_paywall(guild.id)
                else:
                    self._clear_ghost(guild.id)
                    self._paywall_notified.discard(guild.id)
            elif action == "volume":
                try:
                    volume = int(value)
                except (TypeError, ValueError):
                    return {"ok": False, "error": "bad_volume"}
                volume = max(0, min(100, volume))
                await _player_op(lambda v=volume: player.set_volume(v))
            elif action in {"queue_remove", "queue_jump"}:
                try:
                    index = int(value)
                except (TypeError, ValueError):
                    return {"ok": False, "error": "bad_index"}
                if index < 0 or index >= len(player.queue):
                    return {"ok": False, "error": "bad_index"}
                if action == "queue_remove":
                    player.queue.delete(index)
                else:
                    target = player.queue.peek(index)
                    player.queue.delete(index)
                    requeued_current = player.current is not None
                    if requeued_current:
                        player.queue.put_at(0, player.current)
                    try:
                        await _player_op(lambda t=target: player.play(t))
                    except Exception:
                        if requeued_current:
                            player.queue.delete(0)
                        player.queue.put_at(min(index, len(player.queue)), target)
                        raise
                    state["current_track"] = target
                    self._schedule_ghost_refill(guild.id)
            elif action == "queue_move":
                if not isinstance(value, dict):
                    return {"ok": False, "error": "bad_index"}
                try:
                    source = int(value.get("from"))
                    target_index = int(value.get("to"))
                except (TypeError, ValueError):
                    return {"ok": False, "error": "bad_index"}
                count = len(player.queue)
                if not (0 <= source < count and 0 <= target_index < count):
                    return {"ok": False, "error": "bad_index"}
                if source != target_index:
                    track = player.queue.peek(source)
                    player.queue.delete(source)
                    player.queue.put_at(target_index, track)
            elif action == "queue_shuffle":
                player.queue.shuffle()
            elif action == "queue_clear":
                player.queue.clear()
            elif action == "playlist_play":
                db = MusicDatabase()
                if not await db.ensure(self.bot):
                    return {"ok": False, "error": "db_unavailable"}
                playlist = await db.shared_playlist(guild.id, str(value or ""))
                if playlist is None:
                    return {"ok": False, "error": "playlist_not_found"}
                rows = await db.shared_tracks(playlist["playlist_id"])
                if not rows:
                    return {"ok": False, "error": "playlist_empty"}
                added = await self._queue_playlist_rows(player, guild, rows, member.id)
                if not added:
                    return {"ok": False, "error": "playlist_empty"}
            elif action == "playlist_add":
                db = MusicDatabase()
                if not await db.ensure(self.bot):
                    return {"ok": False, "error": "db_unavailable"}
                playlist = await db.shared_playlist(guild.id, str(value or ""))
                if playlist is None:
                    return {"ok": False, "error": "playlist_not_found"}
                if not await db.is_playlist_editor(playlist["playlist_id"], member.id):
                    return {"ok": False, "error": "playlist_editor_only"}
                track = getattr(player, "current", None) or state.get("current_track")
                if track is None:
                    return {"ok": False, "error": "nothing_playing"}
                if not await db.add_shared_track(playlist["playlist_id"], track, member.id):
                    return {"ok": False, "error": "playlist_duplicate"}
            else:
                return {"ok": False, "error": "unknown_action"}
        except Exception as exc:
            log.warning("Music", f"Activity control {action} failed for {guild.id}: {exc}")
            return {"ok": False, "error": "node_unavailable"}

        await self._update_np_message(guild)
        return await self.activity_snapshot(guild_id, user_id, channel_id)

    # ─── NP MESSAGE UPDATE ────────────────────────

    async def _update_np_message(self, guild: discord.Guild):
        state   = self._state(guild.id)
        message: discord.Message | None = state.get("np_message")
        if not message:
            return
        player = self._player_for_guild(guild)
        if player is None:
            return
        state_track = state.get("current_track")
        view = _build_np_view(
            player,
            guild,
            self,
            is_playing=bool(player.playing or player.paused or state_track),
            prefix=await resolve_prefix(self.bot, guild),
        )
        try:
            await message.edit(view=view)
        except discord.NotFound:
            state["np_message"] = None
        except Exception as exc:
            # Rate limits and transient 5xx are expected on a button-heavy
            # panel; only a genuinely broken view is worth a warning.
            log.debug("Music", f"Now-playing panel update failed: {exc}")

    async def _send_np(self, ctx: commands.Context, player: wavelink.Player):
        """Send (or update) the now-playing control panel."""
        state  = self._state(ctx.guild.id)
        state["current_track"] = player.current or state.get("current_track")
        old_msg: discord.Message | None = state.get("np_message")

        view = _build_np_view(
            player, ctx.guild, self, prefix=await resolve_prefix(self.bot, ctx))
        new_msg = await ctx.send(view=view)
        state["np_message"] = new_msg

        # Clean up the previous control panel quietly
        if old_msg:
            try:
                await old_msg.delete()
            except Exception:
                pass

    # ─── LAVALINK CONNECTION ──────────────────────

    async def startup_connect(self, *, retry_delay: float = 0):
        """Rescan candidates and top up the pool without restarting healthy nodes."""
        if self._closing or self._connecting:
            return
        self._connecting = True
        try:
            if retry_delay:
                await asyncio.sleep(retry_delay)
            await self.bot.wait_until_ready()

            # Keep connected nodes first, then add responsive candidates from
            # the catalogue until the pool reaches its target size.
            await self._eject_stale_nodes()
            pool_nodes = list(wavelink.Pool.nodes.values())
            connected = [
                node for node in pool_nodes
                if node.status is wavelink.NodeStatus.CONNECTED
            ]
            pending = [
                node for node in pool_nodes
                if node.status is wavelink.NodeStatus.CONNECTING
            ]
            # A handshake already in flight owns its identifier. Trying to add
            # a second Node with the same identifier makes wavelink skip it
            # and log "already have a node with identifier".
            occupied_ids = {node.identifier for node in (*connected, *pending)}
            catalog = await self._node_catalog()
            # Every private node the owner added always gets a slot on top of
            # the public pool, so a newly saved node joins without waiting for a
            # public node to drop.
            target = int(_MAX_CONNECT_NODES) + sum(1 for n in catalog if n.get("private"))
            self._pool_target = target
            capacity = max(0, target - len(connected) - len(pending))
            if capacity <= 0:
                # Probing ~30 public nodes to fill capacity that does not exist
                # wasted a round of requests on every rescan; the pool is full.
                self._node_labels = sorted(node.identifier for node in connected)
                self.connected = bool(connected)
                log.debug(
                    "Lavalink",
                    f"Node pool healthy ({len(connected)}/{target} connected); skipping discovery.",
                )
                return

            responsive = await _find_responsive_nodes(catalog) if catalog else []
            responsive = [
                node for node in responsive
                if f"{node['host']}:{node['port']}" not in occupied_ids
                and not self._node_in_cooldown(f"{node['host']}:{node['port']}")
            ]
            targets = []
            for node_info in responsive[:capacity]:
                host = node_info["host"]
                port = node_info["port"]
                secure = node_info.get("secure", False)
                node = wavelink.Node(
                    uri=f"{'https' if secure else 'http'}://{host}:{port}",
                    password=node_info["password"],
                    identifier=f"{host}:{port}",
                    retries=3,
                )
                # Wavelink has no private flag on Node; keep our own marker so
                # voice handshakes and failover can prefer private nodes.
                node._niko_private = bool(node_info.get("private"))
                targets.append(node)

            if targets:
                # Never hand the whole batch to one Pool.connect: it connects
                # them one after another, so a single hanging node made the
                # surrounding timeout cancel the nodes queued behind it. That
                # left the pool on serenetia alone (every search answered 429)
                # and /play found nothing at all.
                await asyncio.gather(
                    *(self._connect_candidate(node) for node in targets),
                    return_exceptions=True,
                )

            connected = [
                node for node in wavelink.Pool.nodes.values()
                if node.status is wavelink.NodeStatus.CONNECTED
            ]
            self._node_labels = sorted(node.identifier for node in connected)
            self.connected = bool(connected)
            if connected:
                log.debug(
                    "Lavalink",
                    f"Node rescan complete: {len(connected)} connected "
                    f"({', '.join(self._node_labels)}).",
                )
            else:
                log.warning("Lavalink", "No Lavalink node completed the handshake.")
        finally:
            self._connecting = False

    async def _node_catalog(self) -> list[dict]:
        """The static catalogue plus the owner's private nodes from the database."""
        private: list[dict] = []
        try:
            db = MusicDatabase()
            if await db.ensure(self.bot):
                private = await db.lavalink_nodes()
                # Union, not replace, and only after a successful read: a node
                # deleted from the database stays in the live pool until the
                # rescan closes it, and a database hiccup leaves the previous
                # copy in place. Both would otherwise let the public status page
                # start naming a host that is the owner's own server.
                self._private_nodes.update({_node_identifier(node): node for node in private})
        except Exception as exc:
            # A database hiccup must not keep the public nodes from connecting.
            log.warning("Lavalink", f"Private nodes unavailable: {exc!r}")
        if private:
            # The owner needs to see which endpoint each private node is probed
            # on; a saved port the host does not serve was previously invisible
            # outside the per-probe rejection line.
            described = ", ".join(
                f"{_node_identifier(node)} ({'TLS' if node.get('secure') else 'plain'}"
                f"{', ' + node['label'] if node.get('label') else ''})"
                for node in private
            )
            log.debug("Lavalink", f"Private nodes loaded: {described}.")
        return _node_catalog(private)

    async def apply_lavalink_changes(self) -> None:
        """Re-read the node list after an owner edit and adjust the live pool.

        Called by the dashboard: a removed private node is closed and a new one
        is probed and connected right away instead of waiting for the hourly
        rescan.
        """
        catalog = {_node_identifier(node): node for node in await self._node_catalog()}
        for node in list(wavelink.Pool.nodes.values()):
            if not _node_outdated(node, catalog.get(node.identifier)):
                continue
            try:
                await close_node(node)
                log.info(
                    "Lavalink",
                    f"Dropped node {node.identifier} — it was removed or reconfigured.",
                )
            except Exception as exc:
                log.warning("Lavalink", f"Could not drop node {node.identifier}: {exc!r}")
        await self.startup_connect()

    def pool_snapshot(self) -> dict:
        """Live pool state for the owner dashboard (no passwords leave here)."""
        nodes = []
        for node in wavelink.Pool.nodes.values():
            private = self._private_nodes.get(node.identifier) or {}
            nodes.append({
                "identifier": node.identifier,
                "private": bool(private),
                "label": private.get("label") or "",
                "status": getattr(node.status, "name", str(node.status)).lower(),
                "players": len(node.players),
                "heartbeat": round(float(node.heartbeat or 0), 1),
                "session": bool(node.session_id),
            })
        nodes.sort(key=lambda row: row["identifier"])
        connected = sum(1 for row in nodes if row["status"] == "connected")
        return {
            "nodes": nodes,
            "connected": connected,
            "target": int(_MAX_CONNECT_NODES),
            "labels": list(self._node_labels),
        }

    def _node_in_cooldown(self, identifier: str) -> bool:
        """True while a recently failed node must not be tried again."""
        failures = getattr(self, "_node_failures", None)
        if not failures:
            return False
        entry = failures.get(identifier)
        if entry is None:
            return False
        expires, _ = entry
        if _time.monotonic() >= expires:
            failures.pop(identifier, None)
            return False
        return True

    def _remember_node_failure(self, identifier: str) -> None:
        """Put a failed node into an exponentially growing cooldown."""
        failures = getattr(self, "_node_failures", None)
        if failures is None:
            failures = {}
            self._node_failures = failures
        entry = failures.get(identifier)
        count = (entry[1] if entry else 0) + 1
        delay = min(
            _NODE_FAILURE_COOLDOWN * (2 ** (count - 1)),
            _NODE_FAILURE_COOLDOWN_MAX,
        )
        failures[identifier] = (_time.monotonic() + delay, count)

    def _clear_node_failure(self, identifier: str) -> None:
        failures = getattr(self, "_node_failures", None)
        if failures:
            failures.pop(identifier, None)

    async def _discard_candidate(self, node) -> None:
        """Close a failed candidate so it does not stay stuck in the pool."""
        discarding = getattr(self, "_discarding_nodes", None)
        if discarding is None:
            discarding = set()
            self._discarding_nodes = discarding
        discarding.add(node.identifier)
        try:
            await close_node(node)
        except Exception as exc:
            log.debug(
                "Lavalink", f"Could not close failed candidate {node.identifier}: {exc!r}"
            )
        finally:
            discarding.discard(node.identifier)

    async def _connect_candidate(self, node) -> bool:
        """Connect a single candidate, bounded and isolated from the others.

        ``Pool.connect`` walks the nodes it is given one at a time, so a node
        whose handshake hangs holds up every node behind it; the outer timeout
        then cancels them all and their sockets are left open (the
        "Unclosed client session" lines in the log). Each candidate now gets
        its own attempt, and a failure names the node and the reason.

        ``Pool.connect`` also registers a node whose retries ran out even when
        its status is still DISCONNECTED. Removing the failed candidate here
        keeps the dashboard honest and stops it blocking the next retry.
        """
        try:
            await asyncio.wait_for(
                wavelink.Pool.connect(nodes=[node], client=self.bot),
                timeout=_CONNECT_TIMEOUT,
            )
            connected = await self._wait_for_connected_nodes({node.identifier})
        except asyncio.TimeoutError:
            log.warning(
                "Lavalink",
                f"Node top-up: {node.identifier} did not finish its handshake "
                f"within {_CONNECT_TIMEOUT:.0f}s — left out of the pool.",
            )
            self._remember_node_failure(node.identifier)
            await self._discard_candidate(node)
            return False
        except Exception as exc:
            log.warning("Lavalink", f"Node top-up: {node.identifier} failed: {exc!r}")
            self._remember_node_failure(node.identifier)
            await self._discard_candidate(node)
            return False
        if not connected:
            log.warning(
                "Lavalink",
                f"Node top-up: {node.identifier} opened its websocket but never "
                "reported ready — left out of the pool.",
            )
            self._remember_node_failure(node.identifier)
            await self._discard_candidate(node)
            return False
        self._clear_node_failure(node.identifier)
        log.debug("Lavalink", f"Node top-up: {node.identifier} connected.")
        return True

    async def _eject_stale_nodes(self):
        """Remove dead nodes from the pool so they can be re-registered.

        Only DISCONNECTED nodes are ejected: a node that is still CONNECTING
        belongs to a handshake that is already in flight and closing it here
        would kill a connection that was about to succeed.
        """
        for node in list(wavelink.Pool.nodes.values()):
            if node.status is wavelink.NodeStatus.DISCONNECTED:
                try:
                    await close_node(node)
                except Exception:
                    pass

    async def _wait_for_connected_nodes(
        self, identifiers: set[str], timeout: float = 8.0
    ) -> list:
        """Poll the pool until any of the given nodes report CONNECTED.

        wavelink registers a node as soon as its websocket opens; the actual
        Lavalink 'ready' opcode is handled by the node's background task a
        moment later. Polling avoids declaring a failed connect from a status
        snapshot taken before the handshake lands.
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            connected = [
                n for n in wavelink.Pool.nodes.values()
                if n.identifier in identifiers
                and n.status is wavelink.NodeStatus.CONNECTED
            ]
            if connected or loop.time() >= deadline:
                return connected
            await asyncio.sleep(0.2)

    # ─── WAVELINK EVENTS ──────────────────────────

    @commands.Cog.listener()
    async def on_wavelink_node_ready(self, payload: wavelink.NodeReadyEventPayload):
        node_id = payload.node.identifier
        self._clear_node_failure(node_id)
        log.debug("Lavalink", f"Node '{node_id}' ready (resumed={payload.resumed})")

        # Ready events can land after startup_connect's decision window (the
        # handshake completes on the node's background task), so keep the cog's
        # state in sync with nodes that are genuinely up.
        if node_id not in self._node_labels:
            self._node_labels = sorted(set(self._node_labels) | {node_id})
        if not self.connected:
            self.connected = True
            log.info("Lavalink", f"Node '{node_id}' ready — Lavalink back online.")

    @commands.Cog.listener()
    async def on_wavelink_node_disconnected(self, payload):
        """Reconnect a node whose websocket gave up after cleanup."""
        if self._closing or self._connecting:
            return
        node = getattr(payload, "node", None)
        if node is None or node.status is not wavelink.NodeStatus.DISCONNECTED:
            return
        if node.identifier in getattr(self, "_discarding_nodes", ()):
            return
        if self._node_in_cooldown(node.identifier):
            log.debug(
                "Lavalink",
                f"Node '{node.identifier}' disconnected while in cooldown; "
                "waiting before retry.",
            )
            return
        log.warning(
            "Lavalink",
            f"Node '{node.identifier}' disconnected — reconnecting in 5s…",
        )
        self.bot.loop.create_task(self.startup_connect(retry_delay=5))

    @commands.Cog.listener()
    async def on_wavelink_node_closed(self, node: wavelink.Node, disconnected: list):
        """Handle node loss: keep playing while other nodes remain; only
        re-run the full connect cycle when every node is gone."""
        if self._closing:
            return
        if node.identifier in getattr(self, "_discarding_nodes", ()):
            log.debug(
                "Lavalink",
                f"Node '{node.identifier}' closed after a failed handshake.",
            )
            return
        if self._node_in_cooldown(node.identifier):
            log.debug(
                "Lavalink",
                f"Node '{node.identifier}' closed while in cooldown; waiting before retry.",
            )
            return
        try:
            remaining = [
                n for n in wavelink.Pool.nodes.values()
                if n is not node and n.status is wavelink.NodeStatus.CONNECTED
            ]
        except Exception:
            remaining = []

        if remaining:
            self._node_labels = sorted(n.identifier for n in remaining)
            self.connected    = True
            log.warning(
                "Lavalink",
                f"Node '{node.identifier}' closed — {len(remaining)} node(s) still "
                "connected, continuing playback.",
            )
            # Top the pool back up instead of waiting for the hourly rescan;
            # every player still lives on the surviving nodes, so this only
            # replaces lost capacity.
            if len(remaining) < self._pool_target and not self._connecting:
                self.bot.loop.create_task(self.startup_connect(retry_delay=5))
            return

        self._node_labels = []
        self.connected    = False
        if self._connecting:
            return  # a reconnect cycle is already running
        log.warning(
            "Lavalink",
            f"Node '{node.identifier}' closed — no nodes left. Reconnecting in 10s…",
        )
        self.bot.loop.create_task(self.startup_connect(retry_delay=10))

    @commands.Cog.listener()
    async def on_wavelink_inactive_player(self, player: wavelink.Player) -> None:
        """Leave the channel once wavelink declares the player inactive.

        wavelink fires this after ``inactive_player_timeout`` with nothing
        playing, and after ``inactive_channel_tokens`` consecutive tracks with
        no listeners. The event only *announces* the state — nothing in
        wavelink disconnects the player — so without this handler the bot sat
        in an empty voice channel indefinitely, holding a session on a public
        Lavalink node for no one.
        """
        guild = getattr(player, "guild", None)
        if guild is None:
            return
        state = self._guild_states.get(guild.id)
        if state is not None:
            state["current_track"] = None
            state["np_message"]    = None
            state["last_track"]    = None
        self._clear_ghost(guild.id)
        log.info(
            "Music",
            f"Player in guild {guild.id} went inactive — leaving the voice channel.",
        )
        try:
            await player.disconnect()
        except Exception as exc:
            log.warning("Music", f"Idle disconnect failed for guild {guild.id}: {exc}")

    @commands.Cog.listener()
    async def on_voice_state_update(
        self,
        member: discord.Member,
        before: discord.VoiceState,
        after: discord.VoiceState,
    ) -> None:
        """Forget player state when the bot is disconnected from outside.

        A moderator kicking the bot, a deleted channel or a Lavalink cleanup
        closes the voice connection without going through ``/disconnect``, so
        the panel and ghost queue would otherwise point at a dead session.
        """
        if self.bot.user is None or member.id != self.bot.user.id:
            return
        if before.channel is None or after.channel is not None:
            return
        state = self._guild_states.get(member.guild.id)
        if state is None:
            return
        state["current_track"] = None
        state["np_message"]    = None
        self._clear_ghost(member.guild.id)
        log.info(
            "Music",
            f"Voice connection in guild {member.guild.id} was closed externally "
            "— cleared player state.",
        )

    @commands.Cog.listener()
    async def on_wavelink_track_exception(
        self, payload: wavelink.TrackExceptionEventPayload
    ) -> None:
        """Log the Lavalink error behind a failed track.

        The failing track is recovered by the ``loadFailed`` branch of
        :meth:`on_wavelink_track_end`; this listener keeps the reason visible
        instead of letting the play simply stop.
        """
        player = payload.player
        guild  = getattr(player, "guild", None)
        track  = getattr(payload, "track", None)
        detail = getattr(getattr(payload, "exception", None), "message", "") or "unknown error"
        log.warning(
            "Music",
            f"Track exception in guild {getattr(guild, 'id', '?')} "
            f"({getattr(track, 'title', 'unknown')!r}): {detail}",
        )

    @commands.Cog.listener()
    async def on_wavelink_track_start(self, payload: wavelink.TrackStartEventPayload) -> None:
        """Auto-set voice channel status to the current track title when a song starts."""
        player = payload.player
        if player is None:
            return

        # Keep the track visible to the panel even if Wavelink clears and
        # repopulates ``player.current`` during a node transition.
        guild = getattr(player, "guild", None)
        if guild is not None and payload.track:
            state = self._state(guild.id)
            state["current_track"] = payload.track
            # A fresh start clears the stuck marker for the previous track.
            state["stuck_track"] = None
            # Loop mode starts the same track again: one play, not two.
            if not self._is_loop_replay(state, payload.track):
                self._record_plays(guild, payload.track)
            self._scrobble_started(guild, payload.track)

        # Wake any /play start-verification waiter — the node is streaming.
        started = self._track_start_events.get(guild.id) if guild else None
        if started is not None:
            started.set()

        if not getattr(player, "channel", None):
            return
        track = payload.track
        if not track:
            return
        title  = (track.title  or "Unknown")[:80]
        artist = (track.author or "")[:40]
        status = f"🎵 {title}" + (f" · {artist}" if artist else "")
        asyncio.create_task(set_voice_status(self.bot, player.channel.id, status))

    @commands.Cog.listener()
    async def on_wavelink_player_update(
        self, payload: wavelink.PlayerUpdateEventPayload
    ) -> None:
        """Track real playback progress for scrobbling, ignoring paused time."""
        player = payload.player
        if player is not None:
            self._scrobble_progress(player, int(getattr(payload, "position", 0) or 0))

    @commands.Cog.listener()
    async def on_wavelink_track_stuck(
        self, payload: wavelink.TrackStuckEventPayload
    ) -> None:
        """Record a stall without treating it as failed playback.

        Free Lavalink nodes routinely emit ``TrackStuck`` while the stream is
        still playing normally, so skipping on this event cut songs short for
        no reason. The audio pipeline advances the track on its own when it
        really ends; until then, a stall report is only a debug note.
        """
        player = payload.player
        guild = getattr(player, "guild", None)
        if player is None or guild is None:
            return
        log.debug(
            "Music",
            f"Track {getattr(payload.track, 'title', 'unknown')!r} reported a "
            f"stall in guild {guild.id} — ignored.",
        )

    @commands.Cog.listener()
    async def on_wavelink_track_end(self, payload: wavelink.TrackEndEventPayload):
        player = payload.player
        if player is None:
            return

        guild_id = player.guild.id
        state    = self._state(guild_id)

        # A TrackEnd event for the track we just replaced can arrive after a
        # newer TrackStart (notably during Lavalink node handoff). It must not
        # clear the newer track's state, consume its queue, or idle its panel.
        active_track = getattr(player, "current", None) or state.get("current_track")
        if payload.track and active_track and payload.track != active_track:
            log.debug(
                "Music",
                f"Ignoring stale TrackEnd for {payload.track.title!r}; "
                f"{active_track.title!r} is active.",
            )
            return

        reason = str(getattr(payload, "reason", "") or "")
        if payload.track:
            self._scrobble_finished(player.guild, payload.track, reason)
        if reason == "loadFailed" and payload.track:
            track_key = getattr(payload.track, "encoded", None) or (
                getattr(payload.track, "author", ""),
                getattr(payload.track, "title", ""),
            )
            retry = state.get("failed_track_retry")
            current_node = getattr(getattr(player, "node", None), "identifier", None)
            if not retry or retry[0] != track_key:
                state["failed_track_retry"] = (track_key, current_node)
                log.warning(
                    "Music",
                    f"Lavalink failed to load {payload.track.title!r} on "
                    f"{current_node or 'unknown'}; trying another node.",
                )
                if await self._failover_player(player, payload.track):
                    await self._update_np_message(player.guild)
                    return

        # Push finished track to history and remove it from the live panel.
        if payload.track:
            state["history"].append(payload.track)
            state["failed_track_retry"] = None

            state["last_track"] = payload.track
            if state.get("current_track") is payload.track or state.get("current_track") == payload.track:
                state["current_track"] = None

        # Loop mode — replay the same track
        if state.get("loop") and payload.track:
            self._note_loop_replay(state, payload.track)
            await _player_op(
                lambda t=payload.track: player.play(t),
                failover=self._make_failover(player, payload.track),
            )
            await self._update_np_message(player.guild)
            return

        natural = reason in ("finished", "replaced")

        # Queue has more tracks — manual queue always wins over autoplay.
        # A node that refuses one track usually still plays the next, so a
        # failed start advances down the queue instead of stalling playback
        # (and instead of raising out of this listener).
        if not player.queue.is_empty:
            for _ in range(3):
                if player.queue.is_empty:
                    break
                next_track = player.queue.get()
                try:
                    await _player_op(
                        lambda t=next_track: player.play(t),
                        failover=self._make_failover(player, next_track),
                    )
                except Exception as exc:
                    log.error(
                        "Music",
                        f"Could not start queued track {next_track.title!r}: {exc}",
                    )
                    continue
                await self._update_np_message(player.guild)
                # Near the end of a manual queue, keep the autoplay
                # suggestions following the new queue tail (coalesced).
                try:
                    if len(player.queue) <= GHOST_QUEUE_LEN:
                        self._schedule_ghost_refill(guild_id)
                except Exception:
                    pass
                return

        # Queue exhausted — continue via the autoplay ghost queue (Last.fm
        # suggestions pre-resolved in the background, never mixed into the
        # manual queue). Only continue when the previous track ended naturally
        # or was skipped forward; never after /stop or a channel cleanup,
        # which fire 'stopped'/'cleanup' reasons.
        if natural and state.get("autoplay") and self._lastfm_key and payload.track:
            ghost = state.get("ghost_queue")
            if ghost:
                # Instant pop — no network in the hot path.
                nxt = ghost.popleft()
                # Force a re-seed so the top-up refill below actually runs.
                state["ghost_seed"] = None
                try:
                    await _player_op(lambda t=nxt: player.play(t))
                    await self._update_np_message(player.guild)
                    self._schedule_ghost_refill(guild_id, seed_track=nxt, delay=0.5)
                    return
                except Exception as exc:
                    log.error("Music", f"Autoplay ghost play failed: {exc}")

            # No suggestions ready yet (e.g. autoplay was just switched on) —
            # fall back to a direct fetch so playback never dead-airs.
            try:
                track      = payload.track
                artist_raw = track.author or ""
                title_raw  = track.title  or ""
                similars, status = await _lastfm_similar_status(
                    self._lastfm_key, artist_raw, title_raw
                )
                await self._note_lastfm_status(guild_id, status)

                # Skip candidates we have just played — Last.fm "similar" lists
                # frequently include the source track, which would otherwise
                # loop two songs forever.
                played = set()
                for item in state["history"]:
                    key = ((item.author or "").lower(), (item.title or "").lower())
                    if key != ("", ""):
                        played.add(key)
                played.add((artist_raw.lower(), title_raw.lower()))

                for similar_artist, similar_title in similars:
                    if (similar_artist.lower(), similar_title.lower()) in played:
                        continue
                    query = f"ytsearch:{similar_artist} - {similar_title}"
                    try:
                        # Search on the player's node so the encoded result is
                        # guaranteed to be playable there, and bound the wait so
                        # a stuck node cannot stall the queue forever.
                        results = await asyncio.wait_for(
                            _search_tracks(query, node=player.node),
                            timeout=10,
                        )
                    except Exception as exc:
                        log.warning("Music", f"Autoplay search failed: {exc}")
                        continue
                    if not results:
                        continue
                    nxt = results[0] if isinstance(results, list) else results
                    await _player_op(
                        lambda t=nxt: player.play(t),
                        failover=self._make_failover(player, nxt),
                    )
                    await self._update_np_message(player.guild)
                    self._schedule_ghost_refill(guild_id, seed_track=nxt, delay=0.5)
                    return

                # Last.fm returned nothing for this seed — either it never
                # scrobbled the upload or the track is too obscure to have
                # neighbours. Keep the session alive with the provider's own
                # related results; only report a dead end when even those are
                # empty.
                related = await self._provider_related(track, played, node=player.node)
                if related:
                    log.info(
                        "Music",
                        f"Autoplay: Last.fm had no suggestions for {title_raw!r} "
                        f"({len(similars)}); continuing with provider results.",
                    )
                    nxt = related[0]
                    await _player_op(
                        lambda t=nxt: player.play(t),
                        failover=self._make_failover(player, nxt),
                    )
                    await self._update_np_message(player.guild)
                    self._schedule_ghost_refill(guild_id, seed_track=nxt, delay=0.5)
                    return

                # Nothing could be found at all. Say so: otherwise "autoplay did
                # nothing" is indistinguishable from an idle bot in the logs.
                log.info(
                    "Music",
                    f"Autoplay found nothing playable for {title_raw!r} "
                    f"({len(similars)} Last.fm suggestions) in guild {guild_id}.",
                )
            except Exception as exc:
                log.error("Music", f"Autoplay failed: {exc}")
        else:
            # Stopped/cleanup, or autoplay off — drop pending suggestions so
            # they can't leak into the next listening session.
            self._clear_ghost(guild_id)

        # Nothing more will play — flip the now-playing panel to its idle
        # state immediately. Without this the panel keeps showing the finished
        # track until someone presses a button, which looks like a stuck card.
        await self._update_np_message(player.guild)

        # Nothing more to play — idle grace period then disconnect
        await asyncio.sleep(IDLE_TIMEOUT)
        if not player.playing and getattr(player, "connected", False):
            if getattr(player, "channel", None):
                await set_voice_status(self.bot, player.channel.id, None)
            try:
                await player.disconnect()
            except Exception:
                pass
            state["np_message"] = None

    # ─── SOURCE RESOLUTION ────────────────────────

    async def _resolve_query(self, query: str) -> list[str] | None:
        """
        Returns a list of wavelink-ready search strings.
        Handles Spotify URLs (single track → 1 item; album/playlist → multiple).
        Returns None on unrecoverable failure.
        """
        q = query.strip()

        # ── Spotify ───────────────────────────────
        if "open.spotify.com" in q or q.startswith("spotify:"):
            normalized = _normalize_spotify_reference(q)
            if not normalized:
                return None
            q = normalized

            m_track = _SPOTIFY_TRACK_RE.search(q)
            if m_track:
                search = await self._spotify.resolve_track(m_track.group(1))
                return [f"ytsearch:{search}"] if search else None

            m_album = _SPOTIFY_ALBUM_RE.search(q)
            if m_album:
                queries = await self._spotify.resolve_album(m_album.group(1))
                return [f"ytsearch:{s}" for s in queries] if queries else None

            m_playlist = _SPOTIFY_PLAYLIST_RE.search(q)
            if m_playlist:
                queries = await self._spotify.resolve_playlist(m_playlist.group(1))
                return [f"ytsearch:{s}" for s in queries] if queries else None

            return None

        # ── SoundCloud prefix ─────────────────────
        if q.lower().startswith("sc:"):
            return [f"scsearch:{q[3:].strip()}"]

        # ── YouTube prefix ────────────────────────
        if q.lower().startswith("yt:"):
            return [f"ytsearch:{q[3:].strip()}"]

        # ── Raw URL (YouTube, SoundCloud, etc.) ───
        if q.startswith("http://") or q.startswith("https://"):
            return [q]

        # ── Default: YouTube text search ──────────
        return [f"ytsearch:{q}"]

    # ─── PLAYER HELPER ────────────────────────────

    async def get_player(self, ctx: commands.Context) -> wavelink.Player | None:
        if not ctx.author.voice:
            await ctx.send(msg(ctx, "get_player_not_in_voice"))
            return None
        channel = ctx.author.voice.channel
        player = _wavelink_player(ctx.voice_client)
        if ctx.voice_client is not None:
            # ``is_connected`` was renamed to the ``connected`` property in
            # wavelink 3; the old getattr default made every stale player look
            # healthy, so a dead player was reused instead of replaced.
            healthy = player is not None and bool(player.connected)
            if not healthy:
                # Either a stale client left behind by a node outage or a
                # manually-created VoiceClient (e.g. an eval command) that
                # cannot run the music player — drop it before reconnecting.
                if player is None:
                    log.warning(
                        "Music",
                        "Replacing non-wavelink voice client with a music player.",
                    )
                try:
                    await asyncio.wait_for(
                        ctx.voice_client.disconnect(force=True), timeout=5
                    )
                except Exception:
                    pass
                player = None
                await asyncio.sleep(0.5)
        if player is None:
            try:
                # Pass an explicit timeout so wavelink raises
                # ChannelTimeoutException itself.  If we cancel the coroutine
                # from outside instead, wavelink converts the cancellation
                # into its misleading "exceeded the timeout of 30.0 seconds"
                # error, which escaped uncaught.  Wavelink exceptions are now
                # caught here too, so any connect timeout shows a friendly
                # message instead of reaching the global error handler.
                player = await asyncio.wait_for(
                    _player_op(
                        lambda: channel.connect(cls=MusicPlayer, timeout=20)
                    ),
                    timeout=25,
                )
            except VoiceHandshakeError as exc:
                log.warning("Music", f"Voice connection failed: {exc}")
                await ctx.send(msg(ctx, "music_voice_failed"))
                return None
            except (
                asyncio.TimeoutError,
                discord.DiscordException,
                wavelink.WavelinkException,
            ) as exc:
                log.warning("Music", f"Voice connection failed: {exc}")
                # Only claim the pool is empty when it really is: every node
                # being up but unable to take the handshake is a voice
                # problem, and telling the user otherwise sent them looking
                # for a node outage that did not exist.
                key = "music_voice_failed" if _connected_nodes() else "music_not_connected"
                await ctx.send(msg(ctx, key))
                return None
        return player

    # ─── COMMANDS ─────────────────────────────────

    def _player_for_guild(self, guild: discord.Guild) -> wavelink.Player | None:
        """Return the guild's Wavelink player, never a plain VoiceClient."""
        return _wavelink_player(getattr(guild, "voice_client", None))

    async def drop_dead_session(self, guild, player, exc=None) -> bool:
        """Forget a player the node no longer has.

        Returns False when ``exc`` is some other failure: a transient error
        must never throw a working session away. The panel used to answer this
        with "the music server didn't respond — try again in a moment", which
        was wrong twice over (the server did answer, and retrying never works).
        """
        if exc is not None and not _player_gone(exc):
            return False

        node_id = getattr(getattr(player, "node", None), "identifier", "?")
        log.warning(
            "Music",
            f"Node {node_id} no longer holds the player for guild {guild.id} "
            f"({exc or 'stale session'}) — clearing the dead session so the "
            "next /play reconnects.",
        )

        state = self._guild_states.get(guild.id)
        panel = None
        if state is not None:
            state["current_track"] = None
            state["last_track"]    = None
            panel                  = state.get("np_message")
            state["np_message"]    = None
        self._clear_ghost(guild.id)

        try:
            await player.disconnect()
        except Exception as disconnect_exc:
            log.debug("Music", f"Dead session disconnect failed: {disconnect_exc}")

        node = getattr(player, "node", None)
        if node is not None:
            # A node that accepted the player and then forgot it cannot hold a
            # voice session (Lavalink destroys players whose voice connection
            # dropped), so keep it out of the voice rotation instead of handing
            # it the next /play and losing that one too.
            _mark_voice_blocked(node)
            log.warning(
                "Music",
                f"Node {node_id} is out of the voice rotation for "
                f"{_VOICE_NODE_BACKOFF / 60:.0f} minutes.",
            )

        if panel is not None:
            try:
                await panel.delete()
            except Exception:
                pass
        return True

    async def _recover_stale_player(self, ctx: commands.Context, player):
        """Replace a player whose Lavalink session no longer exists.

        ``get_player`` only checks the Discord side, so a player orphaned by a
        node that reconnected without resuming was reused and every track was
        refused with a ``404``. Ask the node before trusting it.
        """
        guild = getattr(player, "guild", None)
        node  = getattr(player, "node", None)
        if guild is None or node is None:
            return player
        if getattr(node, "session_id", None) is None:
            # The node is between sessions, so it has nothing to answer with;
            # its own reconnect loop owns the player until it is back.
            return player
        try:
            info = await node.fetch_player_info(guild.id)
        except Exception as exc:
            # The node could not answer; keep the player rather than
            # reconnecting on a guess.
            log.debug("Music", f"Player lookup failed: {exc!r}")
            return player
        if info is not None:
            return player
        if await self.drop_dead_session(guild, player):
            # Discord drops a voice-state change that lands in the same tick as
            # the leave it follows, and then sends no voice server update at
            # all — which used to make this reconnect wait out the whole 20s
            # connect timeout. Give the guild's voice state a beat to settle.
            await asyncio.sleep(1.5)
        return await self.get_player(ctx)

    async def _play_autocomplete(
        self,
        interaction: discord.Interaction,
        current: str,
    ) -> list[app_commands.Choice[str]]:
        """Live YouTube search suggestions for the slash version of /play."""
        current = (current or "").strip()
        if len(current) < 2:
            return []
        # If the user already pasted a URL, just echo it back so they can submit.
        if current.startswith(("http://", "https://")):
            return [app_commands.Choice(name=current[:100], value=current[:100])]

        # Cheap in-memory cache to avoid hammering Lavalink for every keystroke.
        cache_key = current.lower()
        cached = self._autocomplete_cache.get(cache_key)
        now = _time.monotonic()
        if cached and now - cached[0] < 30:
            return cached[1]

        try:
            results = await asyncio.wait_for(
                _search_tracks(f"ytsearch:{current}"),
                timeout=2.5,
            )
        except (asyncio.TimeoutError, Exception):
            return []

        if not results:
            return []

        choices: list[app_commands.Choice[str]] = []
        for track in (results if isinstance(results, list) else [results])[:25]:
            label = track.title
            if getattr(track, "author", None):
                label = f"{track.title} — {track.author}"
            label = label[:100]
            value = (getattr(track, "uri", None) or track.title)[:100]
            choices.append(app_commands.Choice(name=label, value=value))

        self._autocomplete_cache[cache_key] = (now, choices)
        # Keystrokes are unbounded, so drop stale entries instead of keeping one
        # per query the bot has ever autocompleted.
        if len(self._autocomplete_cache) > 256:
            cutoff = now - 300
            self._autocomplete_cache = {
                key: value
                for key, value in self._autocomplete_cache.items()
                if value[0] >= cutoff
            }
        return choices

    async def _search_for_play(self, query: str, node, delay: float):
        """Search one playlist entry, hopping nodes when a node is rate-limited.

        A 429 is per node (and per IP) and Lavalink's encoded tracks are
        portable between nodes, so a throttled node is swapped for another one
        instead of the track being dropped. Dropping is what turned a 22-track
        playlist into seven songs: the pool's first node blocks after a handful
        of ``loadtracks`` calls and answers 429 for the rest of the burst.

        Returns ``(results, delay, node)`` where ``delay`` is the gap to leave
        before the next search and ``node`` the node to search on next.
        """
        # Search on the player's own node first: the encoded track is then
        # guaranteed to be decodable by the node that must stream it.
        for attempt in range(_PLAY_SEARCH_ATTEMPTS):
            try:
                results = await asyncio.wait_for(
                    _search_tracks(query, node=node), timeout=15
                )
            except asyncio.TimeoutError:
                # A hung node is the same class of failure as a throttled one:
                # the track must not be lost over it.
                log.warning("Music", "Lavalink search timed out.")
                alt = self._get_alt_node(exclude=node)
                if alt is None or attempt + 1 >= _PLAY_SEARCH_ATTEMPTS:
                    return None, delay, node
                node = alt
            except Exception as exc:
                if not _is_rate_limited(exc):
                    # A node whose source plugin is failing ("Something went
                    # wrong while looking up the track") answers this query
                    # with a fault while another node resolves it fine, so a
                    # load failure is hopped like a throttled node instead of
                    # being reported as "I couldn't find that track".
                    alt = self._get_alt_node(exclude=node)
                    log.warning(
                        "Music",
                        f"Lavalink search failed on {node.identifier}: {exc!r}"
                        + (f" — retrying on {alt.identifier}." if alt is not None else "."),
                    )
                    if alt is None or attempt + 1 >= _PLAY_SEARCH_ATTEMPTS:
                        return None, delay, node
                    node = alt
                    continue
                delay = _next_search_delay(delay, exc)
                alt = self._get_alt_node(exclude=node)
                log.warning(
                    "Music",
                    "Lavalink rate-limited the search — spacing tracks "
                    f"{delay:.1f}s apart"
                    + (f", searching on {alt.identifier} instead" if alt else "")
                    + ".",
                )
                if alt is not None:
                    # Retry immediately on a node that is not throttled.
                    node = alt
                elif attempt + 1 < _PLAY_SEARCH_ATTEMPTS:
                    await asyncio.sleep(delay)
            else:
                # The node answered, so it is not rate-limiting: ease the gap
                # back towards the base value.
                return results, _next_search_delay(delay), node
        return None, delay, node

    @commands.hybrid_command(
        name="play", aliases=["p"],
        description=CMDS.text("play.description"),
        help=CMDS.help("play"),
    )
    @app_commands.describe(search=CMDS.arg("play", "search"))
    async def play(self, ctx: commands.Context, *, search: str):
        # Slash invocations are acknowledged by cog_before_invoke; resolution
        # can take much longer than Discord's three-second window.
        player = await self.get_player(ctx)
        if not player:
            return
        player = await self._recover_stale_player(ctx, player)
        if not player:
            return

        # Handle Spotify URL feedback before long resolution
        is_spotify = "open.spotify.com" in search or search.startswith("spotify:")

        if is_spotify:
            resolving = discord.ui.LayoutView()
            resolving.add_item(discord.ui.Container(
                discord.ui.TextDisplay(content=f"### {msg(ctx, 'spotify_resolving')}"),
                accent_colour=SOURCE_COLOURS["spotify"],
            ))
            status_msg = await ctx.send(view=resolving)
        else:
            status_msg = None

        # Resolve to wavelink search strings
        searches = await self._resolve_query(search)

        if status_msg:
            try:
                await status_msg.delete()
            except Exception:
                pass

        if not searches:
            return await ctx.send(msg(ctx, "play_not_found" if not is_spotify else "spotify_fail"))

        queued_count = 0
        added        = 0          # first track + everything queued
        first_track  = None
        cap_reached  = False
        start_event: asyncio.Event | None = None
        deadline = _time.monotonic() + _PLAY_RESOLVE_BUDGET
        delay = _PLAY_RESOLVE_DELAY
        # Hopping off a throttled node is sticky for the rest of the playlist.
        node = player.node

        for index, query in enumerate(searches):
            # A playlist can resolve to hundreds of searches; stop before the
            # command sits there for minutes.
            if _time.monotonic() >= deadline:
                log.warning(
                    "Music",
                    "Playlist resolution hit its time budget — stopping early.",
                )
                break
            if index:
                # The first search is never delayed: it is the one that starts
                # playback. The gap only paces the rest of the playlist so the
                # node's per-route limit is not tripped.
                await asyncio.sleep(delay)
            results, delay, node = await self._search_for_play(query, node, delay)
            if not results:
                continue

            # A playlist URL expands into every track it holds; a plain search
            # only ever contributes its best match.
            if isinstance(results, wavelink.Playlist):
                candidates = list(results)
            else:
                candidates = [results[0]]

            for track in candidates:
                if added >= _MAX_TRACKS_PER_PLAY:
                    cap_reached = True
                    break
                self._mark_requester(track, getattr(ctx.author, "id", None))
                if not player.playing and first_track is None:
                    # Arm the start waiter *before* play so a fast TrackStart
                    # can never race past it.
                    start_event = asyncio.Event()
                    self._track_start_events[ctx.guild.id] = start_event
                    try:
                        await _player_op(
                            lambda t=track: player.play(t),
                            failover=self._make_failover(player, track),
                        )
                    except Exception as exc:
                        log.warning("Music", f"Lavalink refused a track: {exc}")
                        self._track_start_events.pop(ctx.guild.id, None)
                        start_event = None
                        continue
                    first_track = track
                    added += 1
                    self._state(ctx.guild.id)["current_track"] = track
                else:
                    player.queue.put(track)
                    queued_count += 1
                    added += 1
            if cap_reached:
                break

        if added == 0:
            self._track_start_events.pop(ctx.guild.id, None)
            return await ctx.send(msg(ctx, "play_not_found"))

        if cap_reached:
            await ctx.send(msg(ctx, "music_playlist_capped", count=_MAX_TRACKS_PER_PLAY))

        # The node accepting the track does not mean audio is streaming.
        # Wait for the TrackStart event; if it never comes, fail over to a
        # different node once and retry, otherwise tell the truth instead of
        # sending a now-playing panel for music that never began.
        if start_event is not None and not start_event.is_set():
            started = await self._await_track_start(start_event, _TRACK_START_TIMEOUT)
            if not started:
                log.warning(
                    "Music",
                    "Track never started on the current node — failing over…",
                )
                try:
                    failed_over = await self._failover_player(player, first_track)
                except Exception as exc:
                    log.warning("Music", f"Failover replay failed: {exc}")
                    failed_over = False
                started = failed_over and await self._await_track_start(
                    start_event, _TRACK_START_RETRY
                )
            if not started:
                self._track_start_events.pop(ctx.guild.id, None)
                return await ctx.send(msg(ctx, "music_start_failed"))
        if start_event is not None:
            # Also covers the fast path where TrackStart already fired.
            self._track_start_events.pop(ctx.guild.id, None)

        # Manual tracks were added — re-seed the autoplay suggestions so they
        # follow the newest additions (background, coalesced; never touches the
        # manual queue itself).
        self._schedule_ghost_refill(ctx.guild.id)

        if queued_count:
            now_playing = first_track or player.current
            if now_playing is not None:
                # Multiple tracks added (album / playlist)
                multi = discord.ui.LayoutView()
                multi.add_item(discord.ui.Container(
                    discord.ui.TextDisplay(
                        content=(
                            f"{msg(ctx, 'queue_added_multi_title', count=queued_count)}\n"
                            f"{msg(ctx, 'queue_added_multi_body', title=now_playing.title, count=queued_count)}"
                        )
                    ),
                    accent_colour=_source_colour(now_playing),
                ))
                await ctx.send(view=multi)

        # Send / replace now-playing control panel
        if first_track and not queued_count:
            await self._send_np(ctx, player)

    # ─── DJ ROLE COMMANDS ─────────────────────────

    @commands.group(name="dj", invoke_without_command=True, help=CMDS.help("dj"))
    async def dj(self, ctx: commands.Context):
        """Show whether this server's playback controls are DJ-only."""
        if ctx.guild is None:
            return
        role_id = await self._dj_role(ctx.guild.id)
        if role_id is None:
            prefix = await resolve_prefix(self.bot, ctx)
            return await ctx.send(msg(ctx, "dj_status_off", prefix=prefix))
        role = ctx.guild.get_role(role_id)
        await ctx.send(msg(
            ctx, "dj_status_on",
            role=role.mention if role else f"<@&{role_id}>",
        ))

    @dj.command(name="role", help=CMDS.help("djrole"))
    async def dj_role(self, ctx: commands.Context, role: discord.Role):
        """Restrict skip, stop, loop, volume and autoplay to `role`."""
        if not await self._can_configure_dj(ctx):
            return
        if role.is_default():
            return await ctx.send(msg(ctx, "dj_role_everyone"))
        try:
            db = MusicDatabase()
            await db.ensure(self.bot)
            await db.set_dj_role(ctx.guild.id, role.id)
        except Exception as exc:
            log.error("Music", f"Could not save the DJ role for {ctx.guild.id}: {exc}")
            return await ctx.send(msg(ctx, "music_db_error"))
        self._dj_roles[ctx.guild.id] = role.id
        await ctx.send(msg(ctx, "dj_role_set", role=role.mention))

    @dj.command(name="clear", aliases=["off"], help=CMDS.help("djclear"))
    async def dj_clear(self, ctx: commands.Context):
        """Let everyone control playback again."""
        if not await self._can_configure_dj(ctx):
            return
        try:
            db = MusicDatabase()
            await db.ensure(self.bot)
            await db.clear_dj_role(ctx.guild.id)
        except Exception as exc:
            log.error("Music", f"Could not clear the DJ role for {ctx.guild.id}: {exc}")
            return await ctx.send(msg(ctx, "music_db_error"))
        self._dj_roles[ctx.guild.id] = None
        await ctx.send(msg(ctx, "dj_role_cleared"))

    @commands.command(
        name="pause",
        help=CMDS.help("pause"),
    )
    async def pause(self, ctx: commands.Context):
        player = _wavelink_player(ctx.voice_client)
        if not player or not player.playing:
            return await ctx.send(msg(ctx, "pause_nothing"))
        # Control operations retry on the same node: switching nodes would
        # interrupt playback just to change a volume or a pause state.
        await _player_op(lambda: player.pause(True))
        await ctx.send(msg(ctx, "pause_ok"))
        await self._update_np_message(ctx.guild)

    @commands.command(
        name="resume",
        help=CMDS.help("resume"),
    )
    async def resume(self, ctx: commands.Context):
        player = _wavelink_player(ctx.voice_client)
        if not player or not player.paused:
            return await ctx.send(msg(ctx, "resume_nothing"))
        await _player_op(lambda: player.pause(False))
        await ctx.send(msg(ctx, "resume_ok"))
        await self._update_np_message(ctx.guild)

    @commands.command(
        name="skip", aliases=["sk"],
        help=CMDS.help("skip"),
    )
    async def skip(self, ctx: commands.Context):
        if not await self._require_dj(ctx):
            return
        player = _wavelink_player(ctx.voice_client)
        if not player or not player.playing:
            return await ctx.send(msg(ctx, "skip_nothing"))
        await _player_op(lambda: player.skip(force=True))
        await ctx.send(msg(ctx, "skip_ok"))

    @commands.command(
        name="stop",
        help=CMDS.help("stop"),
    )
    async def stop(self, ctx: commands.Context):
        if not await self._require_dj(ctx):
            return
        player = _wavelink_player(ctx.voice_client)
        if not player:
            return await ctx.send(msg(ctx, "stop_nothing"))
        state = self._state(ctx.guild.id)
        state["loop"] = False
        state["current_track"] = None
        self._clear_ghost(ctx.guild.id)
        player.queue.clear()
        await _player_op(lambda: player.stop())
        await ctx.send(msg(ctx, "stop_ok"))
        await self._update_np_message(ctx.guild)

    @commands.command(
        name="loop", aliases=["repeat"],
        help=CMDS.help("loop"),
    )
    async def loop(self, ctx: commands.Context):
        if not await self._require_dj(ctx):
            return
        state = self._state(ctx.guild.id)
        state["loop"] = not state["loop"]
        key = "loop_on" if state["loop"] else "loop_off"
        await ctx.send(msg(ctx, key))
        await self._update_np_message(ctx.guild)

    @commands.command(
        name="autoplay", aliases=["ap"],
        help=CMDS.help("autoplay"),
    )
    async def autoplay(self, ctx: commands.Context):
        if not await self._require_dj(ctx):
            return
        if not self._lastfm_key:
            return await ctx.send(msg(ctx, "autoplay_unavailable"))
        state = self._state(ctx.guild.id)
        state["autoplay"] = not state["autoplay"]
        if state["autoplay"]:
            state["autoplay_beta_user"] = ctx.author.id
            state["autoplay_beta"] = await self._beta_autoplay_enabled(ctx.author.id, ctx.guild.id)
            self._remember_autoplay_channel(ctx.guild.id, ctx.channel)
            self._schedule_ghost_refill(ctx.guild.id)
            # A known paywall is answered here instead of the hopeful
            # "Autoplay enabled" line; the refill explains it otherwise.
            await ctx.send(
                self.autoplay_paywall_notice(ctx) or msg(ctx, "autoplay_on")
            )
        else:
            self._clear_ghost(ctx.guild.id)
            self._paywall_notified.discard(ctx.guild.id)
            await ctx.send(msg(ctx, "autoplay_off"))
        await self._update_np_message(ctx.guild)

    def _format_queue_lines(
        self,
        player: wavelink.Player,
        guild_id: int,
        header: str = "",
        ctx=None,
    ) -> list[str]:
        """Shared queue display — used by the /queue command and the Queue
        button on the now-playing panel."""
        state = self._state(guild_id)
        ghost = list(state["ghost_queue"])
        lines = [header or msg(ctx, "queue_header")]
        unknown = msg(ctx, "queue_unknown")
        for i, track in enumerate(player.queue, start=1):
            lines.append(_fill(
                msg(ctx, "queue_track"),
                i=i,
                title=track.title,
                author=track.author or unknown,
                dur=_fmt_dur(track.length) if track.length else "?",
            ))
            if i >= MAX_QUEUE_SHOW:
                remaining = len(player.queue) - MAX_QUEUE_SHOW
                if remaining > 0:
                    key = "queue_more_one" if remaining == 1 else "queue_more_other"
                    lines.append(_fill(msg(ctx, key), count=remaining))
                break

        # Show the autoplay suggestions separately — they are NOT part of the
        # manual queue and only play when it runs dry.
        if ghost:
            lines.append("")
            lines.append(msg(ctx, "queue_ghost_header"))
            for i, track in enumerate(ghost[:3], start=1):
                lines.append(_fill(
                    msg(ctx, "queue_ghost_track"),
                    i=i,
                    title=track.title,
                    author=track.author or unknown,
                    dur=_fmt_dur(track.length) if track.length else "?",
                ))
        return lines

    @commands.command(
        name="queue", aliases=["q"],
        help=CMDS.help("queue"),
    )
    async def queue(self, ctx: commands.Context):
        player = _wavelink_player(ctx.voice_client)
        state  = self._state(ctx.guild.id) if ctx.guild else None
        ghost  = list(state["ghost_queue"]) if state else []
        if not player or (player.queue.is_empty and not ghost):
            return await ctx.send(msg(ctx, "queue_empty"))

        lines = self._format_queue_lines(
            player, ctx.guild.id, msg(ctx, "queue_header"), ctx)
        view = discord.ui.LayoutView()
        view.add_item(discord.ui.Container(
            discord.ui.TextDisplay(content="\n".join(lines)),
            accent_colour=discord.Colour(0x5865F2),
        ))
        await ctx.send(view=view)

    # ─── LIKED SONGS (dedicated music database) ─────

    @commands.command(
        name="like",
        help=CMDS.help("like"),
    )
    async def like(self, ctx: commands.Context):
        """Like (or unlike) the currently playing track. Saved in the music
        database, so likes survive restarts and work in every server."""
        player = _wavelink_player(ctx.voice_client)
        if not player or not player.current:
            return await ctx.send(msg(ctx, "like_nothing"))
        track = player.current
        try:
            db = MusicDatabase()
            await db.ensure(self.bot)
            now_liked = await db.toggle_liked(ctx.author.id, track)
        except Exception as exc:
            log.error("Music", f"Like failed for {ctx.author.id}: {exc}")
            return await ctx.send(msg(ctx, "music_db_error"))
        key = "like_on" if now_liked else "like_off"
        await ctx.send(msg(ctx, key, title=track.title or msg(ctx, "np_unknown_track")))

    @commands.command(
        name="liked", aliases=["likes"],
        help=CMDS.help("liked"),
    )
    async def liked(self, ctx: commands.Context):
        """List your liked songs (newest first). Use `.unlike <number>` to
        remove one, or `.unlike all` to clear the whole library."""
        try:
            db = MusicDatabase()
            await db.ensure(self.bot)
            rows  = await db.get_liked(ctx.author.id, limit=10)
            total = await db.count_liked(ctx.author.id)
        except Exception as exc:
            log.error("Music", f"Liked list failed for {ctx.author.id}: {exc}")
            return await ctx.send(msg(ctx, "music_db_error"))

        if not rows:
            return await ctx.send(msg(ctx, "liked_empty"))

        lines = [msg(ctx, "liked_header")]
        for i, row in enumerate(rows, start=1):
            dur  = _fmt_dur(row["length_ms"]) if row.get("length_ms") else "?"
            link = (row.get("uri") or "")[:60]
            lines.append(f"{i}. **{row['title']}** — {row.get('author') or 'Unknown'} `[{dur}]`")
            if link:
                lines.append(f"   -# {link}")
        if total > len(rows):
            lines.append(f"\n*…and {total - len(rows)} more — use `.unlike <number>` to remove*")

        view = discord.ui.LayoutView()
        view.add_item(discord.ui.Container(
            discord.ui.TextDisplay(content="\n".join(lines)),
            accent_colour=discord.Colour(0xE91E63),
        ))
        await ctx.send(view=view)

    @commands.command(
        name="unlike",
        help=CMDS.help("unlike"),
    )
    async def unlike(self, ctx: commands.Context, index: str = None):
        """Remove a liked song by its `.liked` number, or pass `all` to clear."""
        db = MusicDatabase()
        try:
            await db.ensure(self.bot)
            if index is not None and index.lower() in ("all", "*"):
                count = await db.clear_liked(ctx.author.id)
                return await ctx.send(msg(ctx, "likes_cleared", count=count))

            try:
                idx = int(index)
            except (TypeError, ValueError):
                return await ctx.send(msg(ctx, "unlike_invalid"))

            rows = await db.get_liked(ctx.author.id, limit=100)
            if not rows:
                return await ctx.send(msg(ctx, "unlike_nothing"))
            if idx < 1 or idx > len(rows):
                return await ctx.send(msg(ctx, "unlike_invalid"))

            target = rows[idx - 1]
            await db.remove_liked(ctx.author.id, target["track_key"])
            await ctx.send(msg(ctx, "unlike_ok", title=target["title"]))
        except Exception as exc:
            log.error("Music", f"Unlike failed for {ctx.author.id}: {exc}")
            await ctx.send(msg(ctx, "music_db_error"))

    # ─── COLLABORATIVE PLAYLISTS (music database) ───

    async def _playlist_db(self) -> MusicDatabase:
        db = MusicDatabase()
        await db.ensure(self.bot)
        return db

    async def _playlist_or_none(self, ctx: commands.Context, name: str):
        """The named playlist plus a DB handle, or ``None`` after answering."""
        try:
            db = await self._playlist_db()
            playlist = await db.shared_playlist(ctx.guild.id, name)
        except Exception as exc:
            log.error("Music", f"Playlist lookup failed for {ctx.guild.id}: {exc}")
            await ctx.send(msg(ctx, "music_db_error"))
            return None
        if playlist is None:
            await ctx.send(msg(ctx, "playlist_not_found", name=name))
            return None
        return db, playlist

    @commands.group(name="playlist", aliases=["pl"], invoke_without_command=True, help=CMDS.help("playlist"))
    async def playlist(self, ctx: commands.Context):
        """List this server's collaborative playlists."""
        if ctx.guild is None:
            return await ctx.send(msg(ctx, "playlist_dm"))
        try:
            db = await self._playlist_db()
            rows = await db.shared_playlists(ctx.guild.id)
        except Exception as exc:
            log.error("Music", f"Playlist list failed for {ctx.guild.id}: {exc}")
            return await ctx.send(msg(ctx, "music_db_error"))
        if not rows:
            prefix = await resolve_prefix(self.bot, ctx)
            return await ctx.send(msg(ctx, "playlist_empty", prefix=prefix))
        lines = [msg(ctx, "playlist_header")]
        for row in rows:
            lines.append(msg(
                ctx, "playlist_line",
                name=row["name"], count=row.get("track_count") or 0,
                owner=f"<@{row['owner_id']}>",
            ))
        view = discord.ui.LayoutView()
        view.add_item(discord.ui.Container(
            discord.ui.TextDisplay(content="\n".join(lines)),
            accent_colour=discord.Colour(0x8F6D5B),
        ))
        await ctx.send(view=view)

    @playlist.command(name="create", help=CMDS.help("playlistcreate"))
    async def playlist_create(self, ctx: commands.Context, *, name: str):
        """Create a playlist the creator owns and can share with others."""
        if ctx.guild is None:
            return await ctx.send(msg(ctx, "playlist_dm"))
        name = name.strip()
        if not name or len(name) > 60:
            return await ctx.send(msg(ctx, "playlist_name_invalid"))
        try:
            db = await self._playlist_db()
            playlist = await db.create_shared_playlist(ctx.guild.id, name, ctx.author.id)
        except Exception as exc:
            log.error("Music", f"Playlist create failed for {ctx.guild.id}: {exc}")
            return await ctx.send(msg(ctx, "music_db_error"))
        if playlist is None:
            return await ctx.send(msg(ctx, "playlist_exists", name=name))
        await ctx.send(msg(ctx, "playlist_created", name=playlist["name"]))

    @playlist.command(name="add", help=CMDS.help("playlistadd"))
    async def playlist_add(self, ctx: commands.Context, *, name: str):
        """Add the current track to a shared playlist."""
        if ctx.guild is None:
            return await ctx.send(msg(ctx, "playlist_dm"))
        found = await self._playlist_or_none(ctx, name)
        if not found:
            return
        db, playlist = found
        try:
            if not await db.is_playlist_editor(playlist["playlist_id"], ctx.author.id):
                return await ctx.send(msg(ctx, "playlist_editor_only"))
        except Exception as exc:
            log.error("Music", f"Playlist editor check failed: {exc}")
            return await ctx.send(msg(ctx, "music_db_error"))
        player = self._player_for_guild(ctx.guild)
        track = player.current if player else None
        if track is None:
            return await ctx.send(msg(ctx, "playlist_add_nothing"))
        try:
            added = await db.add_shared_track(playlist["playlist_id"], track, ctx.author.id)
        except Exception as exc:
            log.error("Music", f"Playlist add failed for {playlist['playlist_id']}: {exc}")
            return await ctx.send(msg(ctx, "music_db_error"))
        key = "playlist_added" if added else "playlist_duplicate"
        await ctx.send(msg(ctx, key, title=track.title, name=playlist["name"]))

    @playlist.command(name="remove", help=CMDS.help("playlistremove"))
    async def playlist_remove(self, ctx: commands.Context, index: int, *, name: str):
        """Remove a track by the number shown in ``playlist show``."""
        if ctx.guild is None:
            return await ctx.send(msg(ctx, "playlist_dm"))
        found = await self._playlist_or_none(ctx, name)
        if not found:
            return
        db, playlist = found
        try:
            if not await db.is_playlist_editor(playlist["playlist_id"], ctx.author.id):
                return await ctx.send(msg(ctx, "playlist_editor_only"))
            rows = await db.shared_tracks(playlist["playlist_id"])
        except Exception as exc:
            log.error("Music", f"Playlist remove failed for {playlist['playlist_id']}: {exc}")
            return await ctx.send(msg(ctx, "music_db_error"))
        if index < 1 or index > len(rows):
            prefix = await resolve_prefix(self.bot, ctx)
            return await ctx.send(msg(ctx, "playlist_remove_invalid", prefix=prefix))
        target = rows[index - 1]
        try:
            await db.remove_shared_track(playlist["playlist_id"], target["track_key"])
        except Exception as exc:
            log.error("Music", f"Playlist remove failed for {playlist['playlist_id']}: {exc}")
            return await ctx.send(msg(ctx, "music_db_error"))
        await ctx.send(msg(ctx, "playlist_removed", title=target["title"], name=playlist["name"]))

    @playlist.command(name="show", help=CMDS.help("playlistshow"))
    async def playlist_show(self, ctx: commands.Context, *, name: str):
        """List a shared playlist's tracks."""
        if ctx.guild is None:
            return await ctx.send(msg(ctx, "playlist_dm"))
        found = await self._playlist_or_none(ctx, name)
        if not found:
            return
        db, playlist = found
        rows = await db.shared_tracks(playlist["playlist_id"])
        if not rows:
            prefix = await resolve_prefix(self.bot, ctx)
            return await ctx.send(msg(ctx, "playlist_show_empty", name=playlist["name"], prefix=prefix))
        lines = [msg(ctx, "playlist_show_header", name=playlist["name"], count=len(rows))]
        for position, row in enumerate(rows, start=1):
            lines.append(msg(
                ctx, "playlist_show_line",
                i=position, title=row["title"],
                author=row.get("author") or msg(ctx, "queue_unknown"),
                dur=_fmt_dur(row.get("length_ms")) if row.get("length_ms") else "?",
            ))
        view = discord.ui.LayoutView()
        view.add_item(discord.ui.Container(
            discord.ui.TextDisplay(content="\n".join(lines)),
            accent_colour=discord.Colour(0x8F6D5B),
        ))
        await ctx.send(view=view)

    @playlist.command(name="share", help=CMDS.help("playlistshare"))
    async def playlist_share(self, ctx: commands.Context, member: discord.Member, *, name: str):
        """Let another member add and remove tracks in a playlist."""
        if ctx.guild is None:
            return await ctx.send(msg(ctx, "playlist_dm"))
        found = await self._playlist_or_none(ctx, name)
        if not found:
            return
        db, playlist = found
        try:
            if not await db.is_playlist_editor(playlist["playlist_id"], ctx.author.id):
                return await ctx.send(msg(ctx, "playlist_editor_only"))
            await db.add_playlist_editor(playlist["playlist_id"], member.id)
        except Exception as exc:
            log.error("Music", f"Playlist share failed for {playlist['playlist_id']}: {exc}")
            return await ctx.send(msg(ctx, "music_db_error"))
        await ctx.send(msg(ctx, "playlist_shared", member=member.mention, name=playlist["name"]))

    @playlist.command(name="delete", help=CMDS.help("playlistdelete"))
    async def playlist_delete(self, ctx: commands.Context, *, name: str):
        """Delete a playlist; only its owner may do this."""
        if ctx.guild is None:
            return await ctx.send(msg(ctx, "playlist_dm"))
        found = await self._playlist_or_none(ctx, name)
        if not found:
            return
        db, playlist = found
        if playlist["owner_id"] != ctx.author.id:
            return await ctx.send(msg(ctx, "playlist_owner_only"))
        try:
            await db.delete_shared_playlist(playlist["playlist_id"])
        except Exception as exc:
            log.error("Music", f"Playlist delete failed for {playlist['playlist_id']}: {exc}")
            return await ctx.send(msg(ctx, "music_db_error"))
        await ctx.send(msg(ctx, "playlist_deleted", name=playlist["name"]))

    @playlist.command(name="play", help=CMDS.help("playlistplay"))
    async def playlist_play(self, ctx: commands.Context, *, name: str):
        """Queue the tracks in a shared playlist."""
        if ctx.guild is None:
            return await ctx.send(msg(ctx, "playlist_dm"))
        found = await self._playlist_or_none(ctx, name)
        if not found:
            return
        db, playlist = found
        rows = await db.shared_tracks(playlist["playlist_id"])
        if not rows:
            return await ctx.send(msg(ctx, "playlist_play_empty", name=playlist["name"]))

        player = await self.get_player(ctx)
        if not player:
            return
        player = await self._recover_stale_player(ctx, player)
        if not player:
            return

        state = self._state(ctx.guild.id)
        added = 0
        queued = 0
        first = None
        deadline = _time.monotonic() + _PLAY_RESOLVE_BUDGET
        for row in rows[:_MAX_TRACKS_PER_PLAY]:
            if _time.monotonic() >= deadline:
                break
            query = (row.get("uri") or "").strip() or f"{row['title']} {row.get('author') or ''}".strip()
            try:
                results = await _search_tracks(query, node=player.node)
            except Exception as exc:
                log.debug("Music", f"Playlist search failed for {query!r}: {exc}")
                continue
            if not results:
                continue
            try:
                track = next(iter(results))
            except StopIteration:
                continue
            self._mark_requester(track, getattr(ctx.author, "id", None))
            if not player.playing and first is None:
                try:
                    await _player_op(lambda t=track: player.play(t))
                except Exception as exc:
                    log.warning("Music", f"Playlist could not start a track: {exc}")
                    continue
                first = track
                added += 1
                state["current_track"] = track
            else:
                player.queue.put(track)
                queued += 1
                added += 1

        if not added:
            return await ctx.send(msg(ctx, "playlist_play_empty", name=playlist["name"]))
        if first is not None and not queued:
            await self._send_np(ctx, player)
            return
        await ctx.send(msg(ctx, "playlist_play_added", count=added, name=playlist["name"]))
        await self._update_np_message(ctx.guild)

    @commands.command(
        name="scrobble", aliases=["scrobbling"],
        help=CMDS.help("scrobble"),
    )
    async def scrobble(self, ctx: commands.Context, state: str | None = None):
        """Opt in or out of scrobbling the tracks you request.

        Linking Last.fm only proves the account exists; scrobbling changes a
        public profile, so it stays off until this command is used.
        """
        prefix = await resolve_prefix(self.bot, ctx)
        if state is None:
            enabled = False
            try:
                enabled = await MusicDatabase().scrobble_enabled(ctx.author.id)
            except Exception:
                pass
            key = "scrobble_status_on" if enabled else "scrobble_status_off"
            return await ctx.send(msg(ctx, key, prefix=prefix))

        value = state.strip().lower()
        if value not in {"on", "off", "true", "false", "yes", "no"}:
            return await ctx.send(msg(ctx, "scrobble_bad_arg", prefix=prefix))
        enabled = value in {"on", "true", "yes"}
        if enabled:
            if self._lastfm_writer is None:
                return await ctx.send(msg(ctx, "scrobble_unavailable"))
            if not await self._lastfm_session_key(ctx.author.id):
                return await ctx.send(msg(ctx, "scrobble_link_first"))
        try:
            await MusicDatabase().set_scrobble_enabled(ctx.author.id, enabled)
        except Exception as exc:
            log.error("Music", f"Could not save the scrobble setting: {exc}")
            return await ctx.send(msg(ctx, "scrobble_save_failed"))
        key = "scrobble_enabled" if enabled else "scrobble_disabled"
        await ctx.send(msg(ctx, key))

    @commands.command(
        name="nowplaying", aliases=["np"],
        help=CMDS.help("nowplaying"),
    )
    async def nowplaying(self, ctx: commands.Context):
        player = _wavelink_player(ctx.voice_client)
        if not player or (not player.playing and not player.paused):
            return await ctx.send(msg(ctx, "pause_nothing"))
        await self._send_np(ctx, player)

    @commands.command(
        name="volume", aliases=["vol"],
        help=CMDS.help("volume"),
    )
    async def volume(self, ctx: commands.Context, vol: int):
        if not await self._require_dj(ctx):
            return
        player = _wavelink_player(ctx.voice_client)
        if not player:
            return await ctx.send(msg(ctx, "volume_nothing"))
        vol = max(0, min(vol, 100))
        await _player_op(lambda v=vol: player.set_volume(v))
        await ctx.send(msg(ctx, "volume_set", vol=vol))
        await self._update_np_message(ctx.guild)

    @commands.command(
        name="disconnect", aliases=["dc", "leave"],
        help=CMDS.help("disconnect"),
    )
    async def disconnect(self, ctx: commands.Context):
        if not await self._require_dj(ctx):
            return
        player = ctx.voice_client
        if not player:
            return await ctx.send(msg(ctx, "disconnect_nothing"))
        state = self._state(ctx.guild.id)
        state["np_message"] = None
        state["current_track"] = None
        self._clear_ghost(ctx.guild.id)
        if getattr(player, "channel", None):
            asyncio.create_task(set_voice_status(self.bot, player.channel.id, None))
        await player.disconnect()
        await ctx.send(msg(ctx, "disconnect_ok"))

    @commands.command(
        name="musicstatus",
        help=CMDS.help("musicstatus"),
    )
    async def music_status(self, ctx: commands.Context):
        sp_line = ""
        if self._spotify:
            sp_line = "\n-# 🎧 Spotify URL support enabled"
        if self._lastfm_key:
            sp_line += "\n-# 📻 Last.fm autoplay available"
        if self.connected and self._node_labels:
            sp_line += (
                "\n-# 🎛 "
                + str(len(self._node_labels))
                + " node(s): "
                + ", ".join(self._node_labels)
            )

        view = discord.ui.LayoutView()
        container = discord.ui.Container(
            discord.ui.TextDisplay(content=f"### {msg(ctx, 'music_player_status_title')}"),
            discord.ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small),
            discord.ui.TextDisplay(
                content=(
                    msg(ctx, "music_connected" if self.connected else "music_not_connected")
                    + sp_line
                    + f"\n-# {get_emoji('wavelink')} Powered by Wavelink"
                )
            ),
            accent_colour=discord.Colour(0x57F287) if self.connected else discord.Colour(0xED4245),
        )
        view.add_item(container)
        await ctx.send(view=view)


async def setup(bot: commands.Bot):
    await bot.add_cog(MusicSystem(bot))
