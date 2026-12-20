"""Translation catalogues as the live site reads them.

The website's pages keep their copy in ``web/src/locales/<page>/<language>.json``
and every cog keeps its strings in ``src/<package>/locales/<language>.json``.
This module turns those files into the manifest the site asks for: which pages
exist, which languages each page has, and a content hash per file, so the
browser fetches a catalogue once and caches it until its hash changes.

Nothing leaves this machine. The scan reads the files in this checkout, and
:func:`catalogue` and :func:`local_bot_catalogue` serve their bytes back. A
deploy is what changes them, and :func:`utils.locales.refresh_from_disk` lets
the running bot notice a file edited in place without a restart.

Coverage is counted from the same files the site is served, so the status page
and the browser can never disagree about how complete a language is.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import threading
import time
from pathlib import Path

#: The website's per-page catalogue folders (``web/src/locales/<page>``, with
#: subfolders of their own once a page has sub pages).
SITE_LOCALES = Path("web/src/locales")

#: How long the local scan is reused. Reading every catalogue is cheap but not
#: free, and files on this instance only change on deploy or an edit.
LOCAL_TTL = 30.0

#: How often the watcher re-reads a catalogue edited in place.
LOCAL_WATCH_SECONDS = 15.0

_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,40}$")
_LANGUAGE = re.compile(r"^[a-z]{2}(?:-[a-z]{2})?$")

#: A bot catalogue is named after the package that owns it (``cogs.music``),
#: which :func:`webapp.status.bot_catalogue_name` produces from its folder.
_BOT_NAME = re.compile(r"^[a-z0-9_]+(?:\.[a-z0-9_]+){0,4}$")

_lock = threading.Lock()
_local: dict = {"snapshot": None, "at": 0.0}
_catalogues: dict[tuple[str, str, str], dict] = {}

#: The local file watcher is started once per process (:func:`start_sync_loop`).
_loop: dict = {"started": False}

#: Key in the existing ``sync_state`` key/value table. The owner's manual mode
#: is a property of this deployment, so it lives in the database rather than on
#: a disk production does not have.
_AUTO_SYNC_KEY = "locale_auto_sync"

#: The owner's choice, read once at startup and kept in step by the dashboard.
_settings = {"auto": True, "loaded": False}

log = logging.getLogger(__name__)


# ──────────────────────────────────────────────────────────────────────────────
# Local scan
# ──────────────────────────────────────────────────────────────────────────────
def _status():
    """The scan helpers live in :mod:`webapp.status`.

    Imported here rather than at module scope because ``status`` imports this
    module to decorate its payload; one lazy import breaks the cycle without
    either module owning a copy of the leaf-key walk.
    """

    from . import status

    return status


def _digest(raw: bytes) -> str:
    return hashlib.sha1(raw).hexdigest()[:12]


def _order(codes) -> list[str]:
    """English first, then the rest alphabetically, so the site is stable."""
    rest = sorted(code for code in codes if code != "en")
    return ["en", *rest] if "en" in codes else rest


def local_snapshot(force: bool = False) -> dict:
    """This instance's own catalogues, as a manifest.

    ``pages[<page>].langs[<code>]`` carries the number of English keys the file
    covers and a hash of its bytes. Coverage is counted from those two numbers,
    so the status page and the files on disk can never disagree.
    """
    now = time.monotonic()
    with _lock:
        cached = _local["snapshot"]
        if cached is not None and not force and now - _local["at"] < LOCAL_TTL:
            return cached

    status = _status()
    labels: dict[str, str] = {}
    pages: dict[str, dict] = {}

    if SITE_LOCALES.is_dir():
        for folder in sorted(path for path in SITE_LOCALES.iterdir() if path.is_dir()):
            english, _ = status.site_catalogue(folder, "en")
            if not english:
                continue
            english_keys = set(status._leaf_keys(english))
            entry: dict = {"keys": len(english_keys), "langs": {}}
            for code in status.site_page_languages(folder):
                if not _LANGUAGE.match(code):
                    continue
                # A page split into subfolders is one catalogue to the site, so
                # the count and the hash cover every file that carries its copy.
                catalogue, raw = status.site_catalogue(folder, code)
                if not catalogue:
                    continue
                keys = set(status._leaf_keys(catalogue))
                translated = len(english_keys) if code == "en" else len(english_keys & keys)
                entry["langs"][code] = {"translated": translated, "hash": _digest(raw)}
                labels.setdefault(code, status.LANGUAGE_LABELS.get(code, code.upper()))
            pages[folder.name] = entry

    snapshot = {
        "languages": [{"code": code, "label": labels[code]} for code in _order(labels)],
        "pages": pages,
        "bot": status._bot_locale_status(),
        # Per-catalogue detail for the bot half: the coverage rows above are
        # what the status page draws, while these hashes let the owner's locale
        # page name a file that changed.
        "bot_pages": status.bot_catalogues(force=force),
        "generated_at": int(time.time()),
    }
    with _lock:
        _local.update({"snapshot": snapshot, "at": now})
    return snapshot


# ──────────────────────────────────────────────────────────────────────────────
# Bot catalogues
# ──────────────────────────────────────────────────────────────────────────────
def local_bot_catalogue(name: str, language: str) -> dict | None:
    """One bot catalogue from this instance's own ``locales`` folder."""
    if not _BOT_NAME.match(name or "") or not _LANGUAGE.match(language or ""):
        return None
    strings, raw = _status().bot_catalogue(name, language)
    if not strings:
        return None
    return {"strings": strings, "hash": _digest(raw), "origin": "build"}


def _leaf_map(value, prefix: str = "") -> dict[str, str]:
    """Every non-empty leaf key in a catalogue, with the text it holds.

    Mirrors :func:`webapp.status._leaf_keys` so the counts and the missing list
    always agree: a string or a non-empty list counts as translated, and an
    empty string counts as missing.
    """
    found: dict[str, str] = {}
    if isinstance(value, dict):
        for name, child in value.items():
            found.update(_leaf_map(child, f"{prefix}.{name}" if prefix else str(name)))
    elif isinstance(value, list):
        texts = [item.strip() for item in value if isinstance(item, str) and item.strip()]
        if texts:
            found[prefix] = " / ".join(texts)
    elif isinstance(value, str):
        text = value.strip()
        if text:
            found[prefix] = text
    return found


def catalogue_detail(kind: str, name: str, language: str) -> dict | None:
    """One catalogue in one language, with the English keys it still misses.

    The owner's locale page opens this in a popup when a language row is
    clicked: the counts match the coverage rows, and each missing key carries
    the English text the translator still has to write.
    """
    if kind not in {"site", "bot"} or not _LANGUAGE.match(language or ""):
        return None
    status = _status()
    if kind == "site":
        if not _NAME.match(name or ""):
            return None
        folder = SITE_LOCALES / name
        english, _ = status.site_catalogue(folder, "en")
        existing = status.site_language_files(folder, language)
        catalogue = english if language == "en" else status.site_catalogue(folder, language)[0]
        files = [str(path) for path in existing]
        if not files and language != "en":
            files = [str(folder / f"{language}.json")]
        has_file = bool(existing)
    else:
        if not _BOT_NAME.match(name or ""):
            return None
        folder = status._bot_catalogue_dirs().get(name)
        if folder is None:
            return None
        english, _ = status.bot_catalogue(name, "en")
        catalogue = english if language == "en" else status.bot_catalogue(name, language)[0]
        path = folder / f"{language}.json"
        files = [str(path)]
        has_file = path.is_file()
    if not english:
        return None
    english_map = _leaf_map(english)
    if not english_map:
        return None
    translated_map = _leaf_map(catalogue)
    missing = [
        {"key": key, "source": english_map[key]}
        for key in sorted(english_map)
        if key not in translated_map
    ]
    translated = len(english_map) - len(missing)
    return {
        "kind": kind,
        "page": name,
        "language": language,
        "label": status.LANGUAGE_LABELS.get(language, language.upper()),
        "keys": len(english_map),
        "translated": translated,
        "missing_count": len(missing),
        "percent": round((translated / len(english_map)) * 100, 1) if english_map else 0.0,
        "missing": missing,
        "files": files,
        "has_file": has_file,
    }


def bot_sync_state() -> dict:
    """What the running bot is serving, for the owner's locale page."""
    document = local_snapshot()
    pages = document.get("bot_pages") or {}
    return {
        "packages": len(pages),
        "files": sum(len(entry.get("langs") or {}) for entry in pages.values()),
        "fetched": 0,
        "reused": 0,
        "error": None,
        "applied_at": document.get("generated_at") or None,
    }


def _watch_local_files() -> None:
    """Pick up catalogues edited on this instance, without a restart.

    A table a cog captured at import time re-resolves when
    :func:`utils.locales.refresh_from_disk` sees a new mtime, which is what this
    thread does on the same cadence as the website's own manifest.
    """
    from utils.locales import refresh_from_disk

    while True:
        try:
            refresh_from_disk()
        except Exception:
            # A watcher must never take the bot down with it.
            pass
        time.sleep(LOCAL_WATCH_SECONDS)


def auto_sync_enabled() -> bool:
    """Whether catalogues may be re-read in the background without being asked."""
    return bool(_settings["auto"])


async def load_settings(bot) -> bool:
    """Read the owner's automatic-sync choice from the database.

    ``loaded`` stays false when the table is not ready yet: this can run before
    the startup schema pass on a fresh process, and the watcher thread retries
    the read rather than silently running automatic until the next restart.
    """
    pool = getattr(bot, "cxn", None)
    if pool is None:
        # No database means no stored choice; stop the startup retry rather
        # than delaying the first read forever.
        _settings["loaded"] = True
        return bool(_settings["auto"])
    try:
        document = await pool.documents("sync_state").read_one({"key": _AUTO_SYNC_KEY})
        stored = str(document["value"]) if document and document.get("value") else None
    except Exception as exc:
        log.warning("Could not read the automatic locale sync setting: %s", exc)
        return bool(_settings["auto"])
    auto = True
    if stored is not None:
        auto = str(stored).strip().lower() in {"1", "true", "yes", "on"}
    _settings["auto"] = auto
    _settings["loaded"] = True
    return auto


async def set_auto_sync(enabled: bool, actor=None, bot=None) -> bool:
    """Store automatic syncing on or off; the watcher reads the new value next."""
    pool = getattr(bot, "cxn", None)
    if pool is None:
        raise RuntimeError("The database is not available.")

    # Delete-then-insert: the default (no document) is automatic sync, so only
    # manual mode needs one.
    store = pool.documents("sync_state")
    await store.delete({"key": _AUTO_SYNC_KEY})
    if not enabled:
        await store.write({"key": _AUTO_SYNC_KEY, "value": "0"})
    _settings["auto"] = bool(enabled)
    _settings["loaded"] = True
    log.info("Automatic locale sync turned %s by %s", "on" if enabled else "off", actor)
    return bool(enabled)


def _bot_loop(bot, loop=None):
    """The loop the bot runs on, or ``None`` if it is not available yet.

    Before Discord's login the client's ``loop`` attribute is a sentinel whose
    every attribute access raises ``AttributeError`` ("loop attribute cannot be
    accessed in non-async contexts"), so it must be type-checked rather than
    probed or compared with ``None``.  The API server already runs on the bot's
    loop and passes it in; the fallback keeps a direct ``start_sync_loop`` call
    working once the client has logged in.
    """
    candidate = loop if loop is not None else getattr(bot, "loop", None)
    if isinstance(candidate, asyncio.AbstractEventLoop) and not candidate.is_closed():
        return candidate
    return None


def _load_settings_at_start(bot, loop=None) -> None:
    """Wait for the first database read before the watcher can fire.

    The API (and this thread) starts before the startup schema pass, so the
    ``sync_state`` table can still be a moment away. Retry inside a short
    deadline instead of treating that as "automatic": a process restarted in
    manual mode must not re-read in the background just because it booted
    quickly.
    """
    if bot is None:
        return
    deadline = time.monotonic() + 20.0
    last_error = None
    while time.monotonic() < deadline:
        target = _bot_loop(bot, loop)
        if target is not None:
            try:
                # This runs on the watcher thread, never the event loop, so
                # waiting for the coroutine cannot block the loop it runs on.
                asyncio.run_coroutine_threadsafe(load_settings(bot), target).result(timeout=5)
            except Exception as exc:
                last_error = exc
            if _settings["loaded"]:
                return
        time.sleep(0.5)
    if last_error is not None:
        log.warning("Could not read the automatic locale sync setting: %s", last_error)


def start_sync_loop(bot=None, loop=None) -> None:
    """Keep a running bot's wording current, on a timer.

    A translator saving ``fr.json`` on this instance is picked up by the file
    watcher, and a cog that captured its tables at import serves the new wording
    on its next reply — no restart, no deploy.
    """
    with _lock:
        if _loop["started"]:
            return
        _loop["started"] = True

    def run() -> None:
        _load_settings_at_start(bot, loop)
        while True:
            try:
                if auto_sync_enabled():
                    local_snapshot(force=True)
            except Exception:
                # The loop records its own errors; it only has to survive.
                pass
            time.sleep(LOCAL_WATCH_SECONDS)

    threading.Thread(target=_watch_local_files, name="locale-files", daemon=True).start()
    threading.Thread(target=run, name="locale-sync", daemon=True).start()


def sync() -> dict:
    """Re-read the catalogues now instead of waiting for the short cache."""
    local_snapshot(force=True)
    return manifest(force=True)


def manifest(force: bool = False) -> dict:
    """The catalogue manifest the live site should use.

    ``source`` travels with it so the status page can say where the figures came
    from: the files in this checkout, read at the time in ``generated_at``.
    """
    local = local_snapshot(force=force)
    return {
        **local,
        "source": {
            "mode": "local",
            "origin": None,
            "error": None,
            "age_seconds": None,
            "stale": False,
        },
    }


# ──────────────────────────────────────────────────────────────────────────────
# Catalogues
# ──────────────────────────────────────────────────────────────────────────────
def _remember(page: str, language: str, digest: str, catalogue: dict) -> None:
    with _lock:
        if len(_catalogues) > 512:
            _catalogues.clear()
        _catalogues[(page, language, digest)] = catalogue


def catalogue(page: str, language: str) -> dict | None:
    """One page's strings in one language, read from this checkout.

    Returns a dict with ``strings`` (the catalogue), ``hash`` (what to put in an
    ETag) and ``origin``: ``build`` when it was read for this request, ``cache``
    when an earlier request already had it.
    """
    if not _NAME.match(page) or not _LANGUAGE.match(language):
        return None

    entry = local_snapshot()["pages"].get(page)
    if entry is None:
        return None
    info = entry["langs"].get(language)
    if info is None:
        return None
    digest = info["hash"]
    folder = SITE_LOCALES / page

    with _lock:
        cached = _catalogues.get((page, language, digest))
    if cached is not None:
        return {"strings": cached, "hash": digest, "origin": "cache"}

    strings, raw = _status().site_catalogue(folder, language)
    if strings:
        _remember(page, language, digest, strings)
        return {
            "strings": strings,
            # The hash of what is being served, so an ETag never claims content
            # this build does not have.
            "hash": info["hash"] or _digest(raw),
            "origin": "build",
        }
    return None


# ──────────────────────────────────────────────────────────────────────────────
# Status
# ──────────────────────────────────────────────────────────────────────────────
def _covered(entries: dict, code: str) -> int:
    """How many of one language's keys a family of catalogues covers."""
    return sum(entry["langs"].get(code, {}).get("translated", 0) for entry in entries.values())


def _finished(entries: dict, code: str) -> int:
    """How many catalogues of a family a language has translated completely."""
    return sum(
        1
        for entry in entries.values()
        if entry["keys"] and entry["langs"].get(code, {}).get("translated", 0) >= entry["keys"]
    )


def coverage_rows(document: dict, include_bot: bool = False) -> list[dict]:
    """Coverage counted from the manifest the site is using.

    The public status page keeps the two catalogue families apart, one block
    each, so it reads the website rows alone. The owner's coverage card wants
    the single figure a translator works towards, so it asks for the merged
    totals and still gets each family's finished counts alongside them.
    """
    status = _status()
    pages = document["pages"]
    bot_pages = document.get("bot_pages") or {}
    total = sum(entry["keys"] for entry in pages.values())
    if include_bot:
        total += sum(entry["keys"] for entry in bot_pages.values())
    rows = []
    for language in document["languages"]:
        code = language["code"]
        translated = _covered(pages, code)
        extra = {"pages": len(pages), "complete_pages": _finished(pages, code)}
        if include_bot:
            translated += _covered(bot_pages, code)
            extra["bot"] = len(bot_pages)
            extra["complete_bot"] = _finished(bot_pages, code)
        row = status._coverage_row(code, translated, total, extra=extra)
        row["label"] = language["label"]
        rows.append(row)
    return rows


def decorate(payload: dict) -> dict:
    """Point a locale status payload at the manifest, without losing its cache."""
    document = manifest()
    payload = dict(payload)
    payload["website"] = coverage_rows(document)
    payload["languages"] = [language["code"] for language in document["languages"]]
    # When the catalogues were read, not when this payload was built: the page's
    # "Scanned at" line should describe the files it is showing.
    payload["scanned_at"] = document["generated_at"] or int(time.time())
    payload["source"] = document["source"]
    return payload
