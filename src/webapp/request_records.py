"""Every visit an address makes, appended to one file the owner can delete.

The honeypot aggregates probes per address; this module keeps the other half of
the story — one line per request, including the pages a scanner never touches.
The owner page reads it back to show a timeline for an address, so a hit card
can explain what else the address did here.

Storage is deliberately plain: ``DATA_DIR/request_records.jsonl``, one JSON
object per line. There is no rotation to understand and no database row to
find. Deleting the file is the retention policy: recording resumes on the next
visit, and once the file passes :data:`MAX_BYTES` this module stops appending
until the owner clears it, so a crawler cannot fill the disk. The whole feature
can be paused from the honeypot page (``records_enabled`` in the security
settings).

Request headers are stored because they explain a visit — the user agent, the
referer, the forwarded address — but credentials never are: cookie,
authorization and API-key headers are dropped rather than truncated, and query
values that look like tokens are replaced.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
import urllib.parse

from flask import g, request

from utils.verification.ip_intel import client_ip

from . import config, security

log = logging.getLogger("Security")

#: The one file every record goes to, directly under ``DATA_DIR``.
FILENAME = "request_records.jsonl"

#: Stop appending here. The owner deletes the file rather than rotating it, so
#: a screenshot of the dashboard cannot quietly grow to fill the volume.
MAX_BYTES = 128 * 1024 * 1024

#: The owner page shows the newest records first and never asks for more.
MAX_RECORDS = 2000

_MAX_PATH = 500
_MAX_QUERY = 500
_MAX_HOST = 200
_MAX_TYPE = 100
_MAX_USER_AGENT = 400
_MAX_REFERER = 500
_MAX_HEADER_VALUE = 300
_MAX_HEADERS = 40

#: Headers that carry a credential or a session. Dropped whole: the start of a
#: token is still a token.
_SECRET_HEADERS = frozenset({
    "authorization",
    "cookie",
    "proxy-authorization",
    "set-cookie",
    "x-api-key",
    "x-auth-token",
    "x-csrf-token",
    "x-session-token",
})

#: Query parameters whose value identifies a session or signs a link.
_SECRET_QUERY = frozenset({
    "access_token",
    "api_key",
    "apikey",
    "code",
    "id_token",
    "key",
    "password",
    "refresh_token",
    "secret",
    "sig",
    "signature",
    "state",
    "token",
})

#: Asset requests are files a page loads, not a page the address visited.
#: Recording them would bury every real visit under a dozen rows.
_SKIP_PREFIXES = ("/assets/", "/icons/", "/og/")
_SKIP_EXTENSIONS = (
    ".js", ".mjs", ".css", ".map", ".png", ".jpg", ".jpeg", ".gif", ".webp",
    ".avif", ".svg", ".ico", ".woff", ".woff2", ".ttf", ".otf", ".mp4",
    ".webm", ".mp3",
)

#: Sign-in endpoints carry OAuth codes in their query string. They are not
#: page visits and the code would be a credential on disk, so they are skipped
#: before the redaction step ever sees them.
_SKIP_PREFIXES += ("/auth/",)

_LOCK = threading.RLock()
_oversized_logged_at = 0.0


def path() -> str:
    """Where the record file lives right now (``DATA_DIR`` can move in tests)."""
    return os.path.join(config.DATA_DIR, FILENAME)


def enabled() -> bool:
    """Whether the owner has visit recording switched on."""
    return bool(security.settings().get("records_enabled", True))


def should_record(value: str) -> bool:
    """Whether a request path is a visit rather than a file the page loaded."""
    target = (value or "").lower()
    if not target:
        return False
    if target.startswith(_SKIP_PREFIXES):
        return False
    return not target.endswith(_SKIP_EXTENSIONS)


def redact_headers(items) -> dict[str, str]:
    """Request headers with credentials removed, capped for the file.

    A header list is accepted because that is what Flask hands out; a mapping
    works too. The first value of a repeated header wins.
    """
    pairs = items.items() if isinstance(items, dict) else items
    cleaned: dict[str, str] = {}
    for raw_name, raw_value in pairs:
        name = str(raw_name or "").strip().lower()
        if not name or name in _SECRET_HEADERS or name in cleaned:
            continue
        value = str(raw_value or "").strip()
        if not value:
            continue
        cleaned[name] = value[:_MAX_HEADER_VALUE]
        if len(cleaned) >= _MAX_HEADERS:
            break
    return cleaned


def redact_query(raw) -> str:
    """The query string with session and token values replaced.

    Kept in its original order so a record reads like the URL that was asked
    for; only the values that identify somebody are replaced.
    """
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", "replace")
    text = (raw or "").strip().lstrip("?")
    if not text:
        return ""
    try:
        pairs = urllib.parse.parse_qsl(text, keep_blank_values=True)
    except ValueError:
        return ""
    redacted = [
        (name, "redacted" if name.lower() in _SECRET_QUERY else value)
        for name, value in pairs
    ]
    return urllib.parse.urlencode(redacted)[:_MAX_QUERY]


def append(entry: dict) -> bool:
    """Write one record line. Returns ``False`` once the file is at its limit."""
    global _oversized_logged_at
    if not isinstance(entry, dict):
        raise ValueError("A request record must be an object.")
    data = (json.dumps(entry, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8")
    target = path()
    with _LOCK:
        try:
            size = os.path.getsize(target)
        except OSError:
            size = 0
        if size + len(data) > MAX_BYTES:
            now = time.monotonic()
            if now - _oversized_logged_at >= 3600:
                _oversized_logged_at = now
                log.warning(
                    "Visit records reached %s; recording is paused until %s is deleted",
                    _human_size(MAX_BYTES),
                    FILENAME,
                )
            return False
        os.makedirs(os.path.dirname(target), exist_ok=True)
        # O_APPEND keeps a line whole when more than one worker writes at once.
        descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            os.write(descriptor, data)
        finally:
            os.close(descriptor)
    return True


def stats() -> dict:
    """What the honeypot page shows about the file and the switch."""
    try:
        size = os.path.getsize(path())
    except OSError:
        size = 0
    try:
        recording = enabled()
    except Exception:
        recording = False
    return {
        "enabled": recording,
        "file": FILENAME,
        "bytes": size,
        "max_bytes": MAX_BYTES,
        "exists": size > 0,
    }


def for_ip(ip: str, limit: int = 500) -> dict:
    """The newest records for one address, newest first.

    The file is read once, line by line, so a large file costs one pass rather
    than a load into memory. A line that is not a JSON object — a half-written
    tail, or a file somebody edited by hand — is skipped instead of failing the
    whole timeline.
    """
    address = security.normalise_ip(ip)
    limit = max(1, min(int(limit or 500), MAX_RECORDS))
    total = 0
    kept: list[dict] = []
    target = path()
    try:
        with open(target, "r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                if address not in line:
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(row, dict) or row.get("ip") != address:
                    continue
                total += 1
                kept.append(row)
                if len(kept) > limit:
                    kept.pop(0)
    except FileNotFoundError:
        return {"records": [], "total": 0, "truncated": False}
    except OSError as exc:
        log.warning("Could not read the visit records: %s", exc)
        return {"records": [], "total": 0, "truncated": False}
    kept.reverse()
    return {"records": kept, "total": total, "truncated": total > len(kept)}


def delete_for(ip: str) -> int:
    """Remove every record of one address, keeping the rest of the file.

    The file is rewritten through a temporary copy, so a crash halfway leaves
    the old file intact instead of a half-empty one.
    """
    address = security.normalise_ip(ip)
    if not address:
        raise ValueError("Enter a valid IPv4 or IPv6 address.")
    target = path()
    removed = 0
    with _LOCK:
        try:
            handle = open(target, "r", encoding="utf-8", errors="replace")
        except FileNotFoundError:
            return 0
        temporary = f"{target}.tmp"
        try:
            with handle, open(temporary, "w", encoding="utf-8") as output:
                for line in handle:
                    try:
                        row = json.loads(line)
                    except ValueError:
                        # Keep unreadable lines: deleting one address should not
                        # quietly edit somebody else's data.
                        output.write(line)
                        continue
                    if isinstance(row, dict) and row.get("ip") == address:
                        removed += 1
                        continue
                    output.write(line)
            os.chmod(temporary, 0o600)
            os.replace(temporary, target)
        except Exception:
            try:
                os.unlink(temporary)
            except OSError:
                pass
            raise
    return removed


def _human_size(value: int) -> str:
    size = float(value or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} GB"


def _entry() -> dict:
    """The record for the request being answered right now."""
    from .runtime import request_host

    started = getattr(g, "request_started_at", None)
    now = time.time()
    return {
        "at": now,
        "ip": client_ip(request.remote_addr, request.headers.get("X-Forwarded-For")) or "unknown",
        "method": (request.method or "GET")[:16].upper(),
        "path": (request.path or "/")[:_MAX_PATH],
        "query": redact_query(request.query_string),
        "host": (request_host() or "")[:_MAX_HOST],
        "status": int(getattr(g, "response_status", 0) or 0),
        "type": (getattr(g, "response_type", "") or "")[:_MAX_TYPE],
        "user_agent": (request.headers.get("User-Agent") or "")[:_MAX_USER_AGENT],
        "referer": (request.headers.get("Referer") or "")[:_MAX_REFERER],
        "duration_ms": (
            max(0, int((now - float(started)) * 1000)) if started else None
        ),
        "headers": redact_headers(request.headers.items()),
    }


def install(app) -> None:
    """Attach visit recording to the Flask application."""
    if getattr(app, "_niko_request_records", False):
        return
    app._niko_request_records = True

    @app.before_request
    def _start_request_timer():
        g.request_started_at = time.time()

    @app.after_request
    def _record_request(response):
        # The record describes the visit, not the response body, so the timer
        # and the status are read from the response Flask is about to send.
        try:
            if not should_record(request.path):
                return response
            if not enabled():
                return response
            g.response_status = response.status_code
            g.response_type = response.mimetype
            entry = _entry()
        except Exception as exc:
            log.warning("Could not build a visit record: %s", exc)
            return response
        try:
            append(entry)
        except Exception as exc:
            log.warning("Could not write a visit record: %s", exc)
        return response
