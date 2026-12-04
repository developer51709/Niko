"""Regression tests for persisted giveaway discovery across database backends."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from cogs.giveaway.cog import _is_active
from database import _ConditionParser


def test_active_giveaway_filter_matches_numeric_and_boolean_rows():
    parsed = _ConditionParser([]).parse("(ended = 0 OR ended = FALSE)")

    assert parsed == {"$or": [{"ended": 0}, {"ended": False}]}


def test_a_giveaway_is_active_until_any_backend_marks_it_ended():
    # SQLite stored 0, Mongo stored False, and a row written before the column
    # existed has neither: all three still count as running.
    assert _is_active({"ended": 0}) is True
    assert _is_active({"ended": False}) is True
    assert _is_active({"ended": None}) is True
    assert _is_active({}) is True

    assert _is_active({"ended": 1}) is False
    assert _is_active({"ended": True}) is False


def test_boolean_sql_literals_are_parsed_as_booleans():
    assert _ConditionParser([]).parse("ended = TRUE") == {"ended": True}
    assert _ConditionParser([]).parse("ended = FALSE") == {"ended": False}
