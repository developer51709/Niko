"""Echo warnings on the document API.

One warning document per valid report, keyed by its warning id, and a per-user
count that drives the warning-to-blacklist ladder.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from database.documents import MongoDocuments  # noqa: E402
from mongo_fake import Collection  # noqa: E402
from utils import echo_reports  # noqa: E402


class FakePool:
    db_type = "mongodb"

    def __init__(self):
        self.collections = {}

    def documents(self, name):
        assert name == "echo_warnings"
        return MongoDocuments(name, self.collections.setdefault(name, Collection()))


def test_a_valid_report_adds_one_warning_for_its_user():
    pool = FakePool()

    total = asyncio.run(
        echo_reports.add_echo_warning(pool, user_id=20, report_id="report-1", reason="rude")
    )

    assert total == 1
    documents = list(pool.collections["echo_warnings"].documents.values())
    assert len(documents) == 1
    warning = documents[0]
    assert warning["user_id"] == 20
    assert warning["report_id"] == "report-1"
    assert warning["reason"] == "rude"
    assert isinstance(warning["created_at"], float)
    assert len(warning["warning_id"]) == 32


def test_the_same_report_never_warns_twice():
    pool = FakePool()

    first = asyncio.run(echo_reports.add_echo_warning(pool, user_id=20, report_id="report-1", reason="rude"))
    again = asyncio.run(echo_reports.add_echo_warning(pool, user_id=20, report_id="report-1", reason="rude"))

    assert (first, again) == (1, 1)
    assert len(pool.collections["echo_warnings"].documents) == 1


def test_warning_counts_are_per_user():
    pool = FakePool()

    asyncio.run(echo_reports.add_echo_warning(pool, user_id=20, report_id="report-1", reason="a"))
    asyncio.run(echo_reports.add_echo_warning(pool, user_id=20, report_id="report-2", reason="b"))
    asyncio.run(echo_reports.add_echo_warning(pool, user_id=21, report_id="report-3", reason="c"))

    assert asyncio.run(echo_reports.warning_count(pool, 20)) == 2
    assert asyncio.run(echo_reports.warning_count(pool, 21)) == 1
    assert asyncio.run(echo_reports.warning_count(pool, 22)) == 0


def test_a_long_reason_is_trimmed_to_the_column_limit():
    pool = FakePool()

    asyncio.run(
        echo_reports.add_echo_warning(pool, user_id=20, report_id="report-1", reason="x" * 1200)
    )

    warning = next(iter(pool.collections["echo_warnings"].documents.values()))
    assert len(warning["reason"]) == 1000
