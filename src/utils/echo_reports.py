"""Persistence for echoed messages and their staff reports.

Echo messages are ordinary channel messages, so their content and author are
not available from Discord once the message is deleted. A row is written when
the command sends the message; the info button and the staff report both read
that row instead of trusting values supplied by a click.

Reports and warnings are intentionally separate tables. A report can be marked
invalid without creating a warning, and a valid report creates exactly one
warning (enforced by the unique report id on ``echo_warnings``).
"""

from __future__ import annotations

import time
import uuid
from typing import Any

#: The fields every caller of :func:`get_echo_message` and
#: :func:`get_echo_report` expects, in the order the old SELECT listed them.
MESSAGE_FIELDS = {
    "echo_id": 1,
    "message_id": 1,
    "guild_id": 1,
    "channel_id": 1,
    "author_id": 1,
    "content": 1,
    "truncated": 1,
    "created_at": 1,
    "removed_at": 1,
}
REPORT_FIELDS = {
    "report_id": 1,
    "echo_id": 1,
    "reporter_id": 1,
    "reason": 1,
    "status": 1,
    "created_at": 1,
    "reviewed_by": 1,
    "reviewed_at": 1,
}


def _row(row) -> dict[str, Any] | None:
    """A stored row in the shape the SQL SELECT used to return.

    MongoDB hands ``_id`` back with every document; it is the echo or report
    id rather than a separate field, so it is dropped to keep the caller's
    shape exactly as before.
    """
    if row is None:
        return None
    return {key: value for key, value in dict(row).items() if key != "_id"}


async def record_echo_message(
    pool,
    *,
    echo_id: str,
    message_id: int,
    guild_id: int,
    channel_id: int,
    author_id: int,
    content: str,
    truncated: bool,
) -> dict[str, Any]:
    """Store the message details needed by the info and report views."""
    created_at = time.time()
    await pool.documents("echo_messages").write({
        "echo_id": str(echo_id),
        "message_id": int(message_id),
        "guild_id": int(guild_id),
        "channel_id": int(channel_id),
        "author_id": int(author_id),
        "content": str(content),
        "truncated": 1 if truncated else 0,
        "created_at": created_at,
        # The INSERT left this column out, so it read back as NULL; storing the
        # null keeps the document's fields (and a projected read) the same.
        "removed_at": None,
    })
    return {
        "echo_id": str(echo_id),
        "message_id": int(message_id),
        "guild_id": int(guild_id),
        "channel_id": int(channel_id),
        "author_id": int(author_id),
        "content": str(content),
        "truncated": bool(truncated),
        "created_at": created_at,
        "removed_at": None,
    }


async def get_echo_message(pool, echo_id: str) -> dict[str, Any] | None:
    return _row(await pool.documents("echo_messages").read_one(
        {"echo_id": str(echo_id)}, projection=MESSAGE_FIELDS,
    ))


async def mark_echo_removed(pool, echo_id: str) -> None:
    await pool.documents("echo_messages").update(
        {"echo_id": str(echo_id)},
        {"$set": {"removed_at": time.time()}},
    )


async def report_count(pool, echo_id: str) -> int:
    return int(await pool.documents("echo_reports").count({"echo_id": str(echo_id)}))


async def create_echo_report(
    pool,
    *,
    echo_id: str,
    reporter_id: int,
    reason: str = "",
) -> tuple[dict[str, Any], bool]:
    """Create a pending report, or return the reporter's existing pending one."""
    store = pool.documents("echo_reports")
    existing = await store.read_one(
        {
            "echo_id": str(echo_id),
            "reporter_id": int(reporter_id),
            "status": "pending",
        },
        projection=REPORT_FIELDS,
    )
    if existing is not None:
        return _row(existing), False

    report_id = uuid.uuid4().hex
    created_at = time.time()
    await store.write({
        "report_id": report_id,
        "echo_id": str(echo_id),
        "reporter_id": int(reporter_id),
        "reason": str(reason or "")[:1000],
        "status": "pending",
        "created_at": created_at,
        # Columns the INSERT omitted, stored as the NULL they read back as.
        "reviewed_by": None,
        "reviewed_at": None,
    })
    return {
        "report_id": report_id,
        "echo_id": str(echo_id),
        "reporter_id": int(reporter_id),
        "reason": str(reason or "")[:1000],
        "status": "pending",
        "created_at": created_at,
        "reviewed_by": None,
        "reviewed_at": None,
    }, True


async def get_echo_report(pool, report_id: str) -> dict[str, Any] | None:
    return _row(await pool.documents("echo_reports").read_one(
        {"report_id": str(report_id)}, projection=REPORT_FIELDS,
    ))


async def resolve_echo_report(
    pool,
    report_id: str,
    *,
    status: str,
    reviewer_id: int,
) -> dict[str, Any] | None:
    """Resolve a pending report once; returns the updated row or ``None``."""
    if status not in {"valid", "invalid"}:
        raise ValueError("A report can only be resolved as valid or invalid.")
    current = await get_echo_report(pool, report_id)
    if current is None or current.get("status") != "pending":
        return None
    reviewed_at = time.time()
    # The filter keeps the compare-and-set the SQL UPDATE had: a report that
    # another reviewer resolved in the meantime is left alone and reported as
    # already handled.
    result = await pool.documents("echo_reports").update(
        {"report_id": str(report_id), "status": "pending"},
        {"$set": {
            "status": status,
            "reviewed_by": int(reviewer_id),
            "reviewed_at": reviewed_at,
        }},
    )
    if not result.get("matched_count"):
        return None
    current.update({
        "status": status,
        "reviewed_by": int(reviewer_id),
        "reviewed_at": reviewed_at,
    })
    return current


async def add_echo_warning(
    pool,
    *,
    user_id: int,
    report_id: str,
    reason: str,
) -> int:
    """Add one warning per valid report and return the user's total."""
    store = pool.documents("echo_warnings")
    existing = await store.read_one({"report_id": str(report_id)})
    if existing is None:
        await store.write({
            "warning_id": uuid.uuid4().hex,
            "user_id": int(user_id),
            "report_id": str(report_id),
            "reason": str(reason or "")[:1000],
            "created_at": time.time(),
        })
    return await warning_count(pool, user_id)


async def warning_count(pool, user_id: int) -> int:
    return int(await pool.documents("echo_warnings").count({"user_id": int(user_id)}))


async def delete_echo_report(pool, report_id: str) -> None:
    """Discard a pending report when its staff message could not be posted."""
    await pool.documents("echo_reports").delete(
        {"report_id": str(report_id), "status": "pending"},
    )
