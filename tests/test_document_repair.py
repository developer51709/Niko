"""Repairing the two shapes the audit reports.

The repair is a write, so these tests pin what it plans (canonical merge, case
id assignment), that the dry run stays read-only, and that an applied repair
leaves exactly one addressable document behind.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "repair_documents", ROOT / "scripts" / "repair_documents.py"
)
repair = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = repair
_spec.loader.exec_module(repair)

from mongo_fake import Client, SyncCollection  # noqa: E402


MIGRATED_CONFIG = {
    "_id": 555,
    "guild_id": 555,
    "data": json.dumps({"automod": {"antispam": True}, "spam_threshold": 6}),
}

LIVE_CONFIG = {
    "_id": "555",
    "guild_id": 555,
    "spam_threshold": 9,
    "badwords_presets": ["slurs"],
}


def test_duplicate_configs_merge_into_the_canonical_document():
    plans = repair.plan_merges(
        "moderation_config", [dict(MIGRATED_CONFIG), dict(LIVE_CONFIG)]
    )

    assert len(plans) == 1
    plan = plans[0]
    assert plan.canonical_id == 555
    assert plan.remove_ids == ["555"]
    # Both shapes survive: the migrated blob and the live flat keys.
    assert plan.document["data"] == MIGRATED_CONFIG["data"]
    assert plan.document["spam_threshold"] == 9
    assert plan.document["badwords_presets"] == ["slurs"]
    assert "_id" not in plan.document


def test_one_document_per_key_needs_no_merge():
    assert repair.plan_merges("moderation_config", [dict(MIGRATED_CONFIG)]) == []


def test_a_case_without_its_id_is_rekeyed():
    documents = [{"_id": "64f0c0ffee", "guild_id": 1, "user_id": 2, "reason": "spam"}]

    plans = repair.plan_rekeys("warns", documents, lambda: 4242)

    assert len(plans) == 1
    assert plans[0].old_id == "64f0c0ffee"
    assert plans[0].new_id == 4242
    assert plans[0].document == {
        "guild_id": 1,
        "user_id": 2,
        "reason": "spam",
        "id": 4242,
    }


def test_a_case_that_already_has_its_id_is_left_alone():
    documents = [{"_id": 7, "id": 7, "guild_id": 1, "user_id": 2}]
    assert repair.plan_rekeys("warns", documents, lambda: 99) == []


def test_applying_a_merge_leaves_one_document_with_both_shapes():
    documents = {555: dict(MIGRATED_CONFIG), "555": dict(LIVE_CONFIG)}
    collection = SyncCollection(documents)
    plan = repair.plan_merges("moderation_config", list(documents.values()))[0]

    repair.apply_merge(collection, plan)

    assert list(collection.documents) == [555]
    merged = collection.documents[555]
    assert merged["spam_threshold"] == 9
    assert json.loads(merged["data"])["automod"] == {"antispam": True}


def test_applying_a_rekey_moves_the_document_under_its_case_id():
    collection = SyncCollection(
        {"64f0c0ffee": {"_id": "64f0c0ffee", "guild_id": 1, "user_id": 2}}
    )
    plan = repair.plan_rekeys("warns", list(collection.documents.values()), lambda: 77)[0]

    repair.apply_rekey(collection, plan)

    assert list(collection.documents) == [77]
    assert collection.documents[77]["id"] == 77
    # Written before the old document is removed.
    assert collection.writes == [
        ("insert_one", {"guild_id": 1, "user_id": 2, "id": 77, "_id": 77}),
        ("delete_one", {"_id": "64f0c0ffee"}),
    ]


MUSIC_KEY = {
    "playlist_id": "1552111524573749258:playlist1",
    "user_id": 1052690741874401360,
}
MUSIC_ID = "1552111524573749258:playlist1_1052690741874401360"


def test_a_document_stored_under_the_wrong_id_is_rekeyed_to_its_key():
    """A playlist editor saved before the collection declared its composite key."""
    documents = [{**MUSIC_KEY, "_id": 1052690741874401360}]

    plans = repair.plan_rekeys_to_key("music_shared_playlist_editors", documents)

    assert len(plans) == 1
    assert plans[0].old_id == 1052690741874401360
    assert plans[0].new_id == MUSIC_ID
    assert plans[0].document == MUSIC_KEY
    assert plans[0].original == {**MUSIC_KEY, "_id": 1052690741874401360}


def test_a_document_already_at_its_key_is_left_alone():
    documents = [{**MUSIC_KEY, "_id": MUSIC_ID}]

    assert repair.plan_rekeys_to_key("music_shared_playlist_editors", documents) == []


def test_a_duplicate_group_is_merged_not_rekeyed():
    """The merge writes the canonical id; re-keying too would insert over it."""
    documents = [
        {**MUSIC_KEY, "_id": 1052690741874401360},
        {**MUSIC_KEY, "_id": MUSIC_ID},
    ]

    assert repair.plan_rekeys_to_key("music_shared_playlist_editors", documents) == []


def test_the_music_collection_ends_up_addressable(monkeypatch, capsys, tmp_path):
    collections = {
        "music_shared_playlist_editors": SyncCollection(
            {
                # The duplicate pair: one under the user id, one under the key.
                1052690741874401360: {**MUSIC_KEY, "_id": 1052690741874401360},
                MUSIC_ID: {**MUSIC_KEY, "_id": MUSIC_ID},
                # Two more editors stored under their user ids only.
                7: {
                    "_id": 7,
                    "playlist_id": MUSIC_KEY["playlist_id"],
                    "user_id": 7,
                },
                8: {
                    "_id": 8,
                    "playlist_id": MUSIC_KEY["playlist_id"],
                    "user_id": 8,
                },
            }
        )
    }
    monkeypatch.setitem(
        sys.modules, "pymongo", type("FakePymongo", (), {"MongoClient": lambda *a, **k: Client(collections)})
    )

    assert (
        repair.main(
            [
                "--url",
                "mongodb://example",
                "--database",
                "discord_bot_music",
                "--apply",
                "--backup",
                str(tmp_path / "music.json"),
            ]
        )
        == 0
    )

    stored = collections["music_shared_playlist_editors"].documents
    assert len(stored) == 3
    assert set(stored) == {MUSIC_ID, f"{MUSIC_KEY['playlist_id']}_7", f"{MUSIC_KEY['playlist_id']}_8"}
    # The merged document kept the fields each shape had.
    assert stored[MUSIC_ID]["playlist_id"] == MUSIC_KEY["playlist_id"]
    assert stored[MUSIC_ID]["user_id"] == MUSIC_KEY["user_id"]
    # No insert landed on an existing _id.
    assert collections["music_shared_playlist_editors"].writes.count(
        ("replace_one", MUSIC_ID)
    ) == 1


def test_the_dry_run_never_writes(monkeypatch, capsys):
    collections = {
        "moderation_config": SyncCollection(
            {555: dict(MIGRATED_CONFIG), "555": dict(LIVE_CONFIG)}
        )
    }
    monkeypatch.setitem(
        sys.modules, "pymongo", type("FakePymongo", (), {"MongoClient": lambda *a, **k: Client(collections)})
    )

    assert repair.main(["--url", "mongodb://example", "--rekey", "warns"]) == 0

    output = capsys.readouterr().out
    assert "dry run" in output
    assert "merge into _id 555" in output
    assert collections["moderation_config"].writes == []
    assert len(collections["moderation_config"].documents) == 2


def test_apply_writes_a_backup_then_repairs(monkeypatch, capsys, tmp_path):
    collections = {
        "moderation_config": SyncCollection(
            {555: dict(MIGRATED_CONFIG), "555": dict(LIVE_CONFIG)}
        ),
        "warns": SyncCollection(
            {"64f0c0ffee": {"_id": "64f0c0ffee", "guild_id": 1, "user_id": 2}}
        ),
    }
    monkeypatch.setitem(
        sys.modules, "pymongo", type("FakePymongo", (), {"MongoClient": lambda *a, **k: Client(collections)})
    )
    backup = tmp_path / "backup.json"

    assert (
        repair.main(
            [
                "--url",
                "mongodb://example",
                "--apply",
                "--backup",
                str(backup),
                "--rekey",
                "warns",
            ]
        )
        == 0
    )

    assert list(collections["moderation_config"].documents) == [555]
    assert len(collections["warns"].documents) == 1
    rekeyed = next(iter(collections["warns"].documents.values()))
    assert rekeyed["id"] == next(iter(collections["warns"].documents))

    payload = json.loads(backup.read_text())
    saved = {entry["collection"]: entry["documents"] for entry in payload["documents"]}
    assert {document["_id"] for document in saved["moderation_config"]} == {555, "555"}
    assert saved["warns"][0]["_id"] == "64f0c0ffee"
    assert "backup:" in capsys.readouterr().out


def test_the_repair_refuses_to_run_without_a_connection_string(monkeypatch):
    monkeypatch.delenv("MONGODB_URL", raising=False)
    assert repair.main(["--url", ""]) == 2
