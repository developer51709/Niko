"""The one-off ``data/prefixes.json`` import writes documents, not SQL.

It is an INSERT OR IGNORE: a guild the bot has already stored keeps the
prefixes it has now, and the file is renamed so the import runs once.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from events.startup.database import _migrate_prefix_config  # noqa: E402


class FakeDocuments:
    def __init__(self, stored=None):
        self.stored = dict(stored or {})
        self.writes = []

    async def read_one(self, filter_doc):
        return self.stored.get(filter_doc.get("guild_id"))

    async def write(self, document, *, key=None):
        self.writes.append(dict(document))
        self.stored[document["guild_id"]] = dict(document)
        return {"id": document["guild_id"], "created": True}


def _bot(documents):
    return SimpleNamespace(cxn=SimpleNamespace(documents=lambda name: documents))


def test_the_json_file_is_imported_as_documents(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "prefixes.json").write_text(
        json.dumps({"1": ["?", "&"], "2": ["~"], "not-a-guild": ["-"]}),
        encoding="utf-8",
    )
    documents = FakeDocuments()

    asyncio.run(_migrate_prefix_config(_bot(documents)))

    assert documents.stored[1] == {"guild_id": 1, "prefixes": ["?", "&"]}
    assert documents.stored[2] == {"guild_id": 2, "prefixes": ["~"]}
    assert "not-a-guild" not in documents.stored
    assert not (tmp_path / "data" / "prefixes.json").exists()
    assert (tmp_path / "data" / "prefixes.json.migrated").exists()


def test_a_guild_with_saved_prefixes_is_left_alone(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "prefixes.json").write_text(
        json.dumps({"2": ["~"]}), encoding="utf-8"
    )
    documents = FakeDocuments({2: {"guild_id": 2, "prefixes": ["!"]}})

    asyncio.run(_migrate_prefix_config(_bot(documents)))

    assert documents.stored[2]["prefixes"] == ["!"]
    assert documents.writes == []
