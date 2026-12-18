"""
Music System — Lavalink and NodeLink node catalogue.

The catalogue has exactly two sources: the hardcoded list in
``src/config/lavalink.py`` and the private nodes the bot owner saved from the
dashboard (stored in the music database, never in the repository). Nothing is
fetched from a public node list, so the pool is predictable and no third-party
markdown can inject — or withdraw — a node.

Both Lavalink v4 and NodeLink nodes are supported. NodeLink speaks the
Lavalink v4 protocol, but reports its own NodeLink version in ``/v4/info`` and
marks its responses with ``isNodelink`` / ``iamnodelink`` headers.

Candidates are probed for responsiveness and deduped by unique host (an SSL
twin and a non-SSL twin of the same server count as one physical node).
"""

import asyncio
import contextlib
import re
import time as _time

import aiohttp

from config.lavalink import LAVALINK_NODES
from utils import logging as log
from utils.music.constants import _MAX_PROBERS, _PROBE_TIMEOUT

_FALLBACK_NODES: list[dict] = list(LAVALINK_NODES)


def node_identifier(node: dict) -> str:
    """``host:port`` — the pool key wavelink uses for a node."""
    return f"{node['host']}:{node['port']}"


async def wait_for_bot_startup(bot) -> None:
    """Hold node discovery until the bot itself has finished starting.

    Discovery probes ~30 public Lavalink servers.  A voice connection is not
    possible before the bot is serving, and on a throttled shared host the
    probes compete with cog loading, cache warm-up and the dashboard for the
    little CPU there is, so they wait for the startup chain instead of running
    alongside it.
    """
    await bot.wait_until_ready()
    startup_complete = getattr(bot, "startup_complete", None)
    if startup_complete is not None:
        await startup_complete.wait()


def _dedupe_nodes(nodes: list[dict]) -> list[dict]:
    seen: set[tuple[str, int, bool]] = set()
    unique: list[dict] = []
    for n in nodes:
        key = (n.get("host"), n.get("port"), bool(n.get("secure")))
        if key in seen:
            continue
        seen.add(key)
        unique.append(n)
    return unique


def node_catalog(private_nodes: list[dict] | None = None) -> list[dict]:
    """Return the pool catalogue: the owner's private nodes, then the static list.

    Private nodes come first and win duplicate ``host:port`` keys, so an owner
    entry with a working password replaces a stale public one instead of being
    silently dropped by the merge. The ``private`` flag travels with each entry
    so the cog can keep owner nodes ahead of public ones in the pool.
    """
    private = [{**dict(node), "private": True} for node in (private_nodes or [])]
    return _dedupe_nodes(private + list(_FALLBACK_NODES))


def _version_major(version) -> int | None:
    """Read the major version from a Lavalink/NodeLink version object or string."""
    if isinstance(version, dict):
        major = version.get("major")
        if isinstance(major, int):
            return major
        if isinstance(major, str) and major.strip().isdigit():
            return int(major.strip())
        version = version.get("semver") or version.get("version") or ""
    if isinstance(version, str):
        match = re.search(r"(\d+)", version)
        if match:
            return int(match.group(1))
    return None


async def _probe_node(
    session: aiohttp.ClientSession,
    node: dict,
    sem: asyncio.Semaphore,
) -> tuple[dict, float] | None:
    host   = node["host"]
    port   = node["port"]
    scheme = "https" if node.get("secure") else "http"
    # Probe exactly what wavelink will use: the v4 REST API, authenticated with
    # the node's password. The old probe hit an unauthenticated ``/version`` and
    # required a 200, which discarded working nodes: some builds do not route
    # ``/version`` at all (404) and others answer 401 without the password
    # ("Who are you?? Why you here!"). Only the two serenetia twins happened to
    # answer it, so the pool collapsed onto the one host with the tightest
    # loadtracks rate limit while everything else was "failed" silently.
    url     = f"{scheme}://{host}:{port}/v4/info"
    headers = {"Authorization": str(node.get("password") or "")}
    async with sem:
        try:
            t0 = _time.monotonic()
            # Verify TLS like wavelink will: probing with ssl=False accepted
            # nodes whose certificate wavelink then refused, wasting a slot.
            async with session.get(
                url, headers=headers, timeout=aiohttp.ClientTimeout(total=_PROBE_TIMEOUT)
            ) as r:
                if r.status != 200:
                    log.debug("Lavalink", f"Probe rejected {host}:{port} — HTTP {r.status}.")
                    return None
                response_headers = {
                    str(key).lower(): str(value).strip().lower()
                    for key, value in dict(getattr(r, "headers", {}) or {}).items()
                }
                # A 200 from something that is not an audio node (a proxy page,
                # a Cloudflare interstitial) must not take a pool slot.
                info = await r.json(content_type=None)
                if not isinstance(info, dict) or "version" not in info:
                    log.debug(
                        "Lavalink", f"Probe rejected {host}:{port} — /v4/info is not Lavalink."
                    )
                    return None
                header_nodelink = (
                    response_headers.get("iamnodelink") in {"true", "1", "yes"}
                    or "nodelink-api-version" in response_headers
                )
                raw_nodelink = info.get("isNodelink")
                is_nodelink = (
                    raw_nodelink is True
                    or str(raw_nodelink).strip().lower() in {"true", "1", "yes"}
                    or header_nodelink
                )
                if is_nodelink:
                    # NodeLink speaks the Lavalink v4 protocol but its own
                    # version is in the 3.x range, so only the NodeLink API
                    # version matters here. Reject an older v3-only NodeLink.
                    api_version = response_headers.get("nodelink-api-version")
                    if api_version is not None and api_version != "4":
                        log.debug(
                            "Lavalink",
                            f"Probe rejected {host}:{port} — NodeLink API {api_version} is not v4.",
                        )
                        return None
                else:
                    major = _version_major(info.get("version"))
                    if major != 4:
                        log.debug(
                            "Lavalink",
                            f"Probe rejected {host}:{port} — needs Lavalink v4 (reports v{major}).",
                        )
                        return None
                return (node, (_time.monotonic() - t0) * 1000)
        except Exception as exc:
            log.debug("Lavalink", f"Probe rejected {host}:{port} — {type(exc).__name__}: {exc}")
    return None


async def close_pool() -> None:
    """Close every Lavalink node, including what ``wavelink.Pool.close`` leaves.

    ``Node.close`` disconnects the websocket but keeps the node's private
    aiohttp session open, and it cancels the websocket keep-alive task without
    awaiting it.  Left alone, those are reported at interpreter exit as
    "Unclosed client session" and "Task exception was never retrieved".
    """
    try:
        import wavelink
    except Exception:
        return

    nodes = list(wavelink.Pool.nodes.values())
    if not nodes:
        return

    # Grab the keep-alive tasks before cleanup drops the websocket reference.
    keep_alive: list[asyncio.Task] = []
    for node in nodes:
        task = getattr(getattr(node, "_websocket", None), "keep_alive_task", None)
        if task is not None:
            keep_alive.append(task)

    try:
        await wavelink.Pool.close()
    except Exception as exc:
        log.debug("Lavalink", f"Could not close the node pool cleanly: {exc!r}")

    # Awaiting a finished task retrieves the exception it stored, which is what
    # stops asyncio from printing it as unretrieved during loop shutdown.
    for task in keep_alive:
        if not task.done():
            task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await task

    for node in nodes:
        session = getattr(node, "_session", None)
        if session is not None and not session.closed:
            with contextlib.suppress(Exception):
                await session.close()


async def close_node(node) -> None:
    """Eject one node from the pool and close the session ``Node.close`` keeps.

    ``Node.close`` disconnects the websocket but only closes the node's private
    aiohttp session when it is reached through ``wavelink.Pool.close``. A node
    dropped at runtime therefore left its session to the garbage collector,
    which logged "Unclosed client session" against a live event loop.
    """
    try:
        await node.close(eject=True)
    finally:
        session = getattr(node, "_session", None)
        if session is not None and not session.closed:
            with contextlib.suppress(Exception):
                await session.close()


async def find_responsive_nodes(nodes: list[dict]) -> list[dict]:
    sem = asyncio.Semaphore(_MAX_PROBERS)
    async with aiohttp.ClientSession() as s:
        results = await asyncio.gather(
            *[_probe_node(s, n, sem) for n in nodes],
            return_exceptions=True,
        )
    alive = [r for r in results if r and not isinstance(r, BaseException)]
    # Private nodes are the owner's own servers, so they lead the group even
    # when a public node probes faster; latency orders the rest.
    alive.sort(key=lambda x: (not x[0].get("private"), x[1]))

    # The catalogue often carries the same host twice (an SSL and a non-SSL
    # twin, e.g. host:443 + host:80) — that is one physical server, so keep
    # only its fastest responding port. Two sessions to the same host would
    # both die together and inflate the "connected" count.
    seen_hosts: set[str] = set()
    unique: list[tuple[dict, float]] = []
    for node, latency in alive:
        host = node["host"]
        if host in seen_hosts:
            continue
        seen_hosts.add(host)
        unique.append((node, latency))
    alive = unique

    if alive:
        summary = ", ".join(f"{n['host']}:{n['port']} ({lat:.0f}ms)" for n, lat in alive[:4])
        log.info(
            "Lavalink",
            f"{len(alive)}/{len(nodes)} nodes responsive (per unique host) — {summary}",
        )
    else:
        log.warning("Lavalink", f"No nodes responded out of {len(nodes)} tried.")
    return [n for n, _ in alive]
