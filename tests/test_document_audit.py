"""The read-only production audit for the document API.

The audit's job is to be trusted before call sites move: its findings are what
tells an operator that a keyed document lookup would miss a stored row.  These
tests pin each finding against the legacy shapes it is meant to catch, and that
a clean legacy row produces nothing.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "audit_documents", ROOT / "scripts" / "audit_documents.py"
)
audit = importlib.util.module_from_spec(_spec)
# Registered before execution so the dataclasses can resolve their annotations.
sys.modules[_spec.name] = audit
_spec.loader.exec_module(audit)


def _kinds(findings):
    return [finding.kind for finding in findings]


LEGACY_FOLLOW = {
    "_id": "555_twitch_shroud",
    "guild_id": 555,
    "platform": "twitch",
    "username": "shroud",
    "channel_id": 321,
    "enabled": 1,
}


def test_a_row_written_by_the_sql_layer_is_clean():
    report = audit.audit_collection("follows", [LEGACY_FOLLOW])
    assert report.documents == 1
    assert report.findings == []
    assert report.errors == []


def test_a_document_whose_id_is_not_its_key_is_reported():
    # A hand-written document: the key columns are there, the _id is not.
    document = {**LEGACY_FOLLOW, "_id": "64f0c0ffee"}
    report = audit.audit_collection("follows", [document])

    assert _kinds(report.findings) == ["unreachable-by-key"]
    assert "64f0c0ffee" in report.findings[0].detail
    assert report.findings[0].is_error


def test_a_document_missing_a_key_column_is_reported_once():
    document = {
        "_id": "555_twitch_shroud",
        "platform": "twitch",
        "username": "shroud",
    }
    report = audit.audit_collection("follows", [document])

    assert _kinds(report.findings) == ["missing-key-fields"]
    assert "guild_id" in report.findings[0].detail


def test_two_ids_for_one_key_are_reported_as_a_duplicate():
    # The SQL layer keyed one row as an int; a document write keyed the same
    # guild as text.  Both answer the same lookup, so a write leaves one stale.
    report = audit.audit_collection(
        "follows",
        [
            {**LEGACY_FOLLOW, "guild_id": 555},
            {**LEGACY_FOLLOW, "guild_id": "555", "_id": "555_twitch_shroud"},
        ],
    )

    kinds = _kinds(report.findings)
    assert kinds.count("duplicate-key") == 1
    assert "2 documents" in next(
        finding.detail for finding in report.findings if finding.kind == "duplicate-key"
    )


def test_a_json_column_that_is_not_json_is_reported():
    document = {"_id": 7, "guild_id": 7, "level_roles": "{not json"}
    report = audit.audit_collection("level_config", [document])

    assert _kinds(report.findings) == ["unparsable-json-column"]
    assert "level_roles" in report.findings[0].detail


def test_a_json_column_left_as_valid_text_is_expected():
    document = {"_id": 7, "guild_id": 7, "level_roles": '{"5": 9001}'}
    report = audit.audit_collection("level_config", [document])
    assert report.findings == []


def test_a_collection_without_a_declared_key_is_a_warning():
    report = audit.audit_collection("not_in_primary_keys", [{"_id": 1}])

    assert _kinds(report.findings) == ["undeclared-key"]
    assert report.errors == []
    assert report.warnings


def test_a_capped_scan_says_so():
    documents = [LEGACY_FOLLOW, {**LEGACY_FOLLOW, "username": "other", "_id": "555_twitch_other"}]
    report = audit.audit_collection("follows", documents, limit=1)

    assert report.documents == 1
    assert report.sampled is True


def test_the_report_says_it_is_read_only_and_counts_errors():
    report = audit.AuditReport(
        database="discord_bot",
        collections=[
            audit.audit_collection("follows", [{**LEGACY_FOLLOW, "_id": "wrong"}]),
            audit.audit_collection("afk_users", [{"_id": 1, "user_id": 1}]),
        ],
    )

    text = audit.render(report)
    assert "read-only" in text
    assert "1 error(s), 0 warning(s)" in text
    assert "unreachable-by-key" in text


def test_a_clean_report_renders_without_errors():
    report = audit.AuditReport(
        database="discord_bot",
        collections=[audit.audit_collection("follows", [LEGACY_FOLLOW])],
    )
    text = audit.render(report)
    assert "0 error(s), 0 warning(s) — clean" in text


def test_the_audit_refuses_to_run_without_a_connection_string(monkeypatch):
    monkeypatch.delenv("MONGODB_URL", raising=False)
    assert audit.main(["--url", ""]) == 2


def _fake_pymongo(collections):
    """A pymongo module whose client serves fixed documents per collection."""

    class _Collection:
        def __init__(self, documents):
            self._documents = documents

        def find(self, filter_doc, projection=None, batch_size=None):
            return list(self._documents)

    class _Database:
        def list_collection_names(self):
            return ["follows", "system.indexes"]

        def __getitem__(self, name):
            return _Collection(collections.get(name, []))

    class _Admin:
        def command(self, name):
            return {"ok": 1}

    class _Client:
        admin = _Admin()

        def __init__(self, *args, **kwargs):
            pass

        def __getitem__(self, name):
            return _Database()

        def close(self):
            pass

    return type("FakePymongo", (), {"MongoClient": _Client})


def test_the_cli_audits_a_database_and_exits_on_findings(monkeypatch, capsys):
    monkeypatch.setitem(
        sys.modules,
        "pymongo",
        _fake_pymongo({"follows": [{**LEGACY_FOLLOW, "_id": "wrong"}]}),
    )

    assert audit.main(["--url", "mongodb://example", "--database", "discord_bot"]) == 1
    output = capsys.readouterr().out
    assert 'database "discord_bot" (read-only)' in output
    assert "unreachable-by-key" in output
    assert "1 error(s), 0 warning(s)" in output


def test_the_cli_exits_clean_when_every_key_resolves(monkeypatch, capsys):
    monkeypatch.setitem(
        sys.modules, "pymongo", _fake_pymongo({"follows": [LEGACY_FOLLOW]})
    )

    assert audit.main(["--url", "mongodb://example"]) == 0
    output = capsys.readouterr().out
    assert "0 error(s), 0 warning(s) — clean" in output
    # system collections are not part of the audit.
    assert "system.indexes" not in output


@pytest.mark.parametrize(
    ("collection", "columns"),
    [
        ("follows", {"guild_id", "platform", "username"}),
        ("level_config", {"guild_id", "level_roles", "xp_excluded_channels"}),
        ("not_in_primary_keys", set()),
    ],
)
def test_the_projection_only_reads_what_the_audit_needs(collection, columns):
    projection = audit._projection(collection)
    assert set(projection) == {"_id"} | columns
