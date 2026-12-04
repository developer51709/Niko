"""AI guild config reads and writes through the document store.

MongoDB is schemaless, so an ``ai_config`` document created by the bootstrap
holds only ``guild_id``.  Reading it used to raise ``KeyError: 'personality'``,
which took down ``cogs.ai`` at load and the startup cache warm-up with it.  The
store now reads and writes whole documents, keeping the SQLite columns' stored
shape (0/1 booleans, text names) so both backends agree.
"""

import asyncio
import sys
from pathlib import Path

import aiosqlite
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import database  # noqa: E402
import utils.ai.config as ai_config  # noqa: E402


@pytest.fixture(autouse=True)
def _clean_cache():
    ai_config._cache.clear()
    ai_config._cache_at.clear()
    ai_config._table_pool = None
    yield
    ai_config._cache.clear()
    ai_config._cache_at.clear()
    ai_config._table_pool = None


class _FakeStore:
    """A tiny stand-in for ``MongoDocuments`` over a list of documents."""

    def __init__(self, documents=None):
        self.documents = [dict(document) for document in documents or []]
        self.writes = []

    @staticmethod
    def _matches(document, filter_doc) -> bool:
        return all(document.get(key) == value for key, value in filter_doc.items())

    async def read_one(self, filter_doc):
        for document in self.documents:
            if self._matches(document, filter_doc):
                return dict(document)
        return None

    async def read(self, *args, **kwargs):
        return [dict(document) for document in self.documents]

    async def write(self, document, *, key=None):
        self.documents = [
            existing for existing in self.documents
            if not self._matches(existing, {"guild_id": document["guild_id"]})
        ]
        self.documents.append(dict(document))
        self.writes.append(dict(document))
        return dict(document)

    async def update(self, filter_doc, update, *, upsert=False):
        set_fields = dict(update.get("$set") or {})
        for document in self.documents:
            if self._matches(document, filter_doc):
                document.update(set_fields)
                self.writes.append(dict(document))
                return {"matched_count": 1, "modified_count": 1, "upserted_id": None}
        if upsert:
            await self.write({**filter_doc, **set_fields})
            return {"matched_count": 0, "modified_count": 0, "upserted_id": None}
        return {"matched_count": 0, "modified_count": 0, "upserted_id": None}


class _FakePool:
    def __init__(self, documents=None):
        self.stores = {"ai_config": _FakeStore(documents)}
        self.executed = []

    async def execute(self, query, *args):
        self.executed.append((query, args))

    def documents(self, name):
        return self.stores.setdefault(name, _FakeStore())


def _use_pool(monkeypatch, pool):
    monkeypatch.setattr(ai_config, "_pool", lambda: pool)
    return pool


def _documents(pool):
    return pool.documents("ai_config").documents


# ── Partial rows ──────────────────────────────────────────────────────────────

def test_a_document_with_only_a_guild_id_reads_as_defaults():
    config = ai_config._row_to_config({"guild_id": 1558362495444582462})
    assert config == ai_config.DEFAULT_CONFIG


def test_a_completely_empty_row_reads_as_defaults():
    assert ai_config._row_to_config({}) == ai_config.DEFAULT_CONFIG


def test_present_columns_override_the_defaults():
    config = ai_config._row_to_config({
        "guild_id": 1,
        "personality": "normal",
        "enabled": 0,
        "ai_name": "Nikki",
        "ai_actions_experiment": 1,
        "better_context_experiment": True,
        "multimodal_experiment": "true",
    })
    assert config == {
        "personality": "normal",
        "enabled": "False",
        "ai_name": "Nikki",
        "ai_actions_experiment": "True",
        "better_context_experiment": "True",
        "multimodal_experiment": "True",
    }


@pytest.mark.parametrize("value", [True, 1, "1", "true", "on", "yes"])
def test_boolean_columns_normalise_from_every_storage_form(value):
    assert ai_config._row_to_config({"ai_actions_experiment": value})["ai_actions_experiment"] == "True"


@pytest.mark.parametrize("value", [False, 0, "0", "false", "off", "no"])
def test_false_values_stay_false(value):
    assert ai_config._row_to_config({"enabled": value})["enabled"] == "False"


def test_an_unknown_personality_falls_back_to_cafe():
    assert ai_config._row_to_config({"personality": "verbose"})["personality"] == "cafe"


def test_a_null_personality_falls_back_to_cafe():
    assert ai_config._row_to_config({"personality": None})["personality"] == "cafe"


# ── First read writes the defaults ───────────────────────────────────────────

def test_a_missing_row_is_inserted_with_every_default_column(monkeypatch):
    pool = _use_pool(monkeypatch, _FakePool())

    config = asyncio.run(ai_config._read_or_default(42))

    assert config == ai_config.DEFAULT_CONFIG
    stored = _documents(pool)
    assert len(stored) == 1
    document = stored[0]
    assert document["guild_id"] == 42
    # guild_id plus the six configured values, so both backends get a complete
    # document instead of leaning on column defaults MongoDB does not have.
    assert set(document) == {"guild_id", *ai_config._CONFIG_FIELDS, "updated_at"}
    assert document["personality"] == "cafe"
    assert document["ai_name"] == "Niko"
    assert isinstance(document["enabled"], int) and document["enabled"] == 1
    assert document["ai_actions_experiment"] == 0


def test_a_second_read_returns_the_stored_document(monkeypatch):
    pool = _use_pool(monkeypatch, _FakePool([{
        "guild_id": 42,
        "personality": "normal",
        "enabled": 0,
        "ai_name": "Nikki",
    }]))

    config = asyncio.run(ai_config._read_or_default(42))

    assert config["personality"] == "normal"
    assert config["enabled"] == "False"
    assert config["ai_name"] == "Nikki"
    assert len(_documents(pool)) == 1  # no extra bootstrap write


# ── Saving ───────────────────────────────────────────────────────────────────

def test_saving_one_setting_keeps_the_others(monkeypatch):
    pool = _use_pool(monkeypatch, _FakePool([{
        "guild_id": 42,
        "personality": "normal",
        "enabled": 0,
        "ai_name": "Nikki",
        "ai_actions_experiment": 1,
        "better_context_experiment": 0,
        "multimodal_experiment": 0,
    }]))

    config = asyncio.run(ai_config.save_config(42, "ai_name", "Nova"))

    assert config["ai_name"] == "Nova"
    document = _documents(pool)[0]
    assert document["personality"] == "normal"
    assert document["enabled"] == 0
    assert document["ai_name"] == "Nova"
    assert document["ai_actions_experiment"] == 1
    assert document["better_context_experiment"] == 0


def test_a_saved_boolean_is_stored_as_an_integer(monkeypatch):
    pool = _use_pool(monkeypatch, _FakePool())

    asyncio.run(ai_config.save_config(7, "enabled", False))
    asyncio.run(ai_config.save_config(7, "better_context_experiment", True))

    document = _documents(pool)[0]
    assert document["enabled"] == 0 and isinstance(document["enabled"], int)
    assert document["better_context_experiment"] == 1
    assert isinstance(document["better_context_experiment"], int)
    # The guild is complete after one save: no bootstrap needed afterwards.
    assert set(document) == {"guild_id", *ai_config._CONFIG_FIELDS, "updated_at"}


def test_saving_a_setting_heals_a_partial_row(monkeypatch):
    pool = _use_pool(monkeypatch, _FakePool([{"guild_id": 42}]))

    config = asyncio.run(ai_config.save_config(42, "personality", "normal"))

    assert config["personality"] == "normal"
    assert config["ai_name"] == "Niko"
    assert config["enabled"] == "True"
    document = _documents(pool)[0]
    for field in ai_config._CONFIG_FIELDS:
        assert field in document


def test_saving_refreshes_the_cache(monkeypatch):
    _use_pool(monkeypatch, _FakePool())

    asyncio.run(ai_config.load_config(3))
    asyncio.run(ai_config.save_config(3, "personality", "normal"))

    assert ai_config.cached_config(3)["personality"] == "normal"


# ── Cache warm-up ────────────────────────────────────────────────────────────

def test_preload_keeps_going_after_a_malformed_row(monkeypatch):
    pool = _use_pool(monkeypatch, _FakePool([
        {"guild_id": 1, "personality": "normal", "ai_name": "Nikki"},
        {"guild_id": "not-a-number"},
        {"guild_id": 2},
    ]))

    loaded = asyncio.run(ai_config.preload_all())

    assert loaded == 2
    assert ai_config.cached_config(1)["personality"] == "normal"
    assert ai_config.cached_config(1)["ai_name"] == "Nikki"
    # Partial document: defaults, not a crash.
    assert ai_config.cached_config(2) == ai_config.DEFAULT_CONFIG


def test_preload_warms_every_guild(monkeypatch):
    _use_pool(monkeypatch, _FakePool([
        {"guild_id": 1, "personality": "normal"},
        {"guild_id": 2, "personality": "cafe", "enabled": 0},
        {"guild_id": 3, "ai_name": "Nova"},
    ]))

    assert asyncio.run(ai_config.preload_all()) == 3
    assert ai_config.cached_config(2)["enabled"] == "False"
    assert ai_config.cached_config(3)["ai_name"] == "Nova"


# ── SQLite round trip ────────────────────────────────────────────────────────

def test_sqlite_round_trip_keeps_columns(tmp_path, monkeypatch):
    async def run():
        connection = await aiosqlite.connect(tmp_path / "ai.db")
        pool = database.SQLitePool(connection)
        monkeypatch.setattr(ai_config, "_pool", lambda: pool)
        ai_config._table_pool = None

        default = await ai_config.load_config(1)
        assert default == ai_config.DEFAULT_CONFIG

        await ai_config.save_config(1, "ai_name", "Nova")
        await ai_config.save_config(1, "enabled", False)

        stored = await ai_config._pool().documents("ai_config").read_one({"guild_id": 1})
        assert stored["personality"] == "cafe"
        assert stored["ai_name"] == "Nova"
        assert stored["enabled"] == 0
        assert stored["updated_at"]

        reloaded = await ai_config.load_config(1, fresh=True)
        assert reloaded["ai_name"] == "Nova"
        assert reloaded["enabled"] == "False"

        assert await ai_config.preload_all() == 1
        assert ai_config.cached_config(1)["ai_name"] == "Nova"

        await connection.close()

    asyncio.run(run())
