"""Regression checks for the dashboard broadcast studio.

The composer moved out of Discord into the owner-only staff tab, so these
checks pin the promises the web editor relies on:

* the announcement channel opt-in is still persistent and per guild,
* the old ``.broadcast`` command is gone and the website owns composition,
* images travel as real attachments (``attachment://``), never as links,
* delivery is paced and reports progress the dashboard can poll,
* editing a delivered broadcast updates every recorded copy.
"""

import asyncio
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import discord


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import database  # noqa: E402
from utils import broadcast  # noqa: E402


def test_notification_channel_schema_is_persistent_and_per_guild():
    source = (ROOT / "src/events/startup/database.py").read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS notification_channels" in source
    assert "guild_id   INTEGER PRIMARY KEY" in source
    assert "channel_id INTEGER NOT NULL" in source


def test_broadcast_schema_keeps_media_targets_and_progress():
    source = (ROOT / "src/events/startup/database.py").read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS staff_broadcasts" in source
    assert "CREATE TABLE IF NOT EXISTS staff_broadcast_media" in source
    assert "CREATE TABLE IF NOT EXISTS staff_broadcast_targets" in source
    # Progress the dashboard progress bar polls while the job runs.
    assert "sent_count   INTEGER NOT NULL DEFAULT 0" in source
    assert "target_count INTEGER NOT NULL DEFAULT 0" in source
    assert "edited_count INTEGER NOT NULL DEFAULT 0" in source
    # The base64 payload is what lets every copy upload its own attachment.
    assert "data         TEXT NOT NULL" in source


def test_old_channel_command_is_replaced_by_the_staff_tab():
    owner = "".join(
        path.read_text(encoding="utf-8")
        for path in sorted((ROOT / "src/cogs/staff/commands").glob("*.py"))
    )
    staff = (ROOT / "src/cogs/staff/permissions.py").read_text(encoding="utf-8")
    init = (ROOT / "src/webapp/__init__.py").read_text(encoding="utf-8")

    assert 'command(name="broadcast"' not in owner
    assert "BroadcastBuilder" not in owner
    assert '"broadcast"' not in staff.split("OWNER_ONLY_COMMANDS = {", 1)[1].split("}", 1)[0]
    assert "staff_broadcast_routes" in init


def test_broadcast_routes_are_owner_only_and_csrf_guarded():
    routes = (ROOT / "src/webapp/routes/staff_broadcast_routes.py").read_text(encoding="utf-8")
    assert '"/api/staff/broadcasts"' in routes
    assert "def _require_owner" in routes
    assert '!= "owner"' in routes
    assert routes.count("@require_csrf") >= 5
    # Uploads are multipart and validated by content, not by the filename.
    assert 'request.files.get("file")' in routes
    assert "_detect_image_type" in routes
    assert "MAX_MEDIA_BYTES" in routes
    assert '"/api/staff/broadcasts/<broadcast_id>/send"' in routes
    assert "schedule_on_bot_loop" in routes


def test_broadcast_row_without_mongo_defaults_still_serialises():
    """A stored draft must load on MongoDB, which has no column defaults.

    The create route writes only the fields it lists, so ``target_count`` and
    the other counters — SQLite column defaults — are absent from the document.
    Reading them positionally failed the whole list request, and the studio
    showed "Broadcasts could not be loaded." instead of the editor.
    """
    from webapp.routes import staff_broadcast_routes as routes

    row = database.Row({
        "broadcast_id": "abc123",
        "title": "Maintenance",
        "body": "Back at 20:00",
        "accent": "C8A882",
        "footer": "Official Niko staff announcement",
        "status": "draft",
        "created_by": 1,
        "created_at": 1700000000.0,
        "updated_at": 1700000000.0,
    })

    payload = routes._serialise(row, [])

    assert payload["id"] == "abc123"
    assert payload["target_count"] == 0
    assert payload["sent_count"] == 0
    assert payload["failed_count"] == 0
    assert payload["skipped_count"] == 0
    assert payload["edited_count"] == 0
    assert payload["last_error"] is None


def test_unsent_broadcast_without_a_counter_column_can_be_sent():
    """A draft read back from MongoDB has no ``sent_count`` to compare."""

    class Store:
        async def read_one(self, filter_doc, projection=None):
            return {"broadcast_id": "abc123", "status": "draft"}

        async def update(self, filter_doc, update, *, upsert=False):
            return {"matched_count": 1, "modified_count": 1, "upserted_id": None}

    class TargetStore:
        async def delete(self, filter_doc, *, many=False):
            return 0

    class Pool:
        def documents(self, name):
            if name == "staff_broadcast_targets":
                return TargetStore()
            assert name == "staff_broadcasts", name
            return Store()

    bot = SimpleNamespace(cxn=Pool())

    assert asyncio.run(broadcast.begin_delivery(bot, "abc123")) is None


def test_delivery_uses_real_file_attachments_and_paced_sends():
    source = (ROOT / "src/utils/broadcast.py").read_text(encoding="utf-8")
    assert "attachment://" in source
    assert "discord.File(io.BytesIO" in source
    assert "SEND_INTERVAL_SECONDS" in source
    assert "await asyncio.sleep(SEND_INTERVAL_SECONDS)" in source
    assert "discord.RateLimited" in source
    # The stored gallery never falls back to a remote URL.
    assert "UnfurledMediaItem(url=_media_url" in source
    assert "MediaGalleryItem" in source


def test_progress_and_edits_are_persisted():
    source = (ROOT / "src/utils/broadcast.py").read_text(encoding="utf-8")
    assert '"sent_count": int(sent)' in source
    assert '"target_count": len(eligible)' in source
    assert '"updated_at": time.time()' in source
    assert 'documents("staff_broadcasts")' in source
    assert "async def sync_broadcast" in source
    # Editing must only touch messages that were actually recorded.
    assert 'if target.get("message_id") is not None' in source
    assert "await message.edit(" in source
    assert '"edited_count": edited' in source


def test_blacklisted_servers_are_skipped_at_snapshot_time():
    source = (ROOT / "src/utils/broadcast.py").read_text(encoding="utf-8")
    assert "def split_targets" in source
    assert "is_blacklisted(guild_id)" in source
    assert 'documents("notification_channels").read(' in source
    assert "FROM notification_channels" not in source


# ── The document backend needs a primary key for every broadcast table ──
# MongoDB is preferred whenever MONGODB_URL is set. An unmapped table cannot
# resolve an _id, so the very first draft insert failed and the studio only
# showed "The broadcast could not be created."


def test_broadcast_tables_are_registered_with_the_database_adapter():
    assert database.PRIMARY_KEYS["staff_broadcasts"] == "broadcast_id"
    assert database.PRIMARY_KEYS["staff_broadcast_media"] == "media_id"
    assert database.PRIMARY_KEYS["staff_broadcast_targets"] == ("broadcast_id", "guild_id")
    assert database.PRIMARY_KEYS["notification_channels"] == "guild_id"


class _FakeCursor:
    def __init__(self, docs):
        self.docs = list(docs)

    def sort(self, *_args):
        return self

    def skip(self, count):
        self.docs = self.docs[count:]
        return self

    def limit(self, count):
        self.docs = self.docs[:count]
        return self

    async def to_list(self, length=None):
        return list(self.docs)

    def __aiter__(self):
        self._iterator = iter(self.docs)
        return self

    async def __anext__(self):
        try:
            return next(self._iterator)
        except StopIteration:
            raise StopAsyncIteration


class _FakeCollection:
    def __init__(self):
        self.docs = {}

    async def replace_one(self, filter_doc, doc, upsert=True):
        self.docs[filter_doc["_id"]] = doc

    def find(self, filter_dict, projection=None):
        return _FakeCursor(
            doc for doc in self.docs.values()
            if all(doc.get(key) == value for key, value in filter_dict.items())
        )


class _FakeDB:
    def __init__(self):
        self.collections = {}

    def __getitem__(self, name):
        return self.collections.setdefault(name, _FakeCollection())


class _FakeClient:
    def __init__(self):
        self.databases = {}

    def __getitem__(self, name):
        return self.databases.setdefault(name, _FakeDB())


def test_a_draft_can_be_created_on_the_document_backend():
    pool = database.MongoPool(_FakeClient(), "niko")
    asyncio.run(pool.execute(
        "INSERT INTO staff_broadcasts (broadcast_id, title, body, accent, footer, "
        "status, created_by, created_at, updated_at) "
        "VALUES ($1, $2, $3, $4, $5, 'draft', $6, $7, $8)",
        "abc123", "", "", "C8A882", "Official Niko staff announcement", 42, 1.0, 1.0,
    ))
    row = asyncio.run(pool.fetchrow(
        "SELECT * FROM staff_broadcasts WHERE broadcast_id = $1", "abc123",
    ))
    assert row is not None
    assert row["broadcast_id"] == "abc123"
    assert row["status"] == "draft"
    assert row["created_by"] == 42


def test_broadcast_media_bytes_are_totaled_on_the_document_backend():
    # The upload route refuses anything over 20 MB, so it sums the stored sizes.
    client = _FakeClient()
    collection = client["niko"]["staff_broadcast_media"]
    collection.docs = {
        "m1": {"_id": "m1", "broadcast_id": "bc1", "size": 3},
        "m2": {"_id": "m2", "broadcast_id": "bc1", "size": 4},
        "m3": {"_id": "m3", "broadcast_id": "bc1", "size": None},
    }
    pool = database.MongoPool(client, "niko")
    total = asyncio.run(pool.fetchval(
        "SELECT COALESCE(SUM(size), 0) FROM staff_broadcast_media "
        "WHERE broadcast_id = $1",
        "bc1",
    ))
    assert total == 7


# ── A stale stored channel id must never fail a broadcast ──


def _not_found():
    return discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), "Unknown Channel")


class _BroadcastDocuments:
    """The broadcast row as one document, over the fake pool's dict."""

    def __init__(self, cxn):
        self.cxn = cxn

    def _matches(self, filter_doc):
        return all(
            self.cxn.broadcast.get(key) == value
            for key, value in (filter_doc or {}).items()
        )

    async def read(self, filter_doc=None, *, projection=None, sort=None, limit=None, skip=None):
        if not self._matches(filter_doc):
            return []
        rows = [dict(self.cxn.broadcast)]
        return rows[: int(limit)] if limit is not None else rows

    async def read_one(self, filter_doc, projection=None):
        rows = await self.read(filter_doc, limit=1)
        return rows[0] if rows else None

    async def update(self, filter_doc, update, *, upsert=False):
        if self._matches(filter_doc):
            self.cxn.broadcast.update(update.get("$set") or {})
        return {"matched_count": 1, "modified_count": 1, "upserted_id": None}

    async def delete(self, filter_doc, *, many=False):
        return 1 if self._matches(filter_doc) else 0

    async def write(self, document, *, key=None):
        self.cxn.broadcast.update(document)
        return {"id": document.get("broadcast_id"), "created": True}


class _TargetDocuments:
    """The per-guild delivery rows as documents, over the fake pool's dict."""

    def __init__(self, cxn):
        self.cxn = cxn

    @staticmethod
    def _matches(target, filter_doc):
        return all(
            target.get(key) == value for key, value in (filter_doc or {}).items()
        )

    async def read(self, filter_doc=None, *, projection=None, sort=None, limit=None, skip=None):
        rows = [
            dict(target) for target in self.cxn.targets.values()
            if self._matches(target, filter_doc)
        ]
        for column, direction in reversed(list(sort or [])):
            rows.sort(key=lambda row: row.get(column) or 0, reverse=int(direction) < 0)
        return rows[: int(limit)] if limit is not None else rows

    async def write(self, document, *, key=None):
        self.cxn.targets[int(document["guild_id"])] = dict(document)
        return {"id": document["guild_id"], "created": True}

    async def update(self, filter_doc, update, *, upsert=False):
        matched = 0
        for target in self.cxn.targets.values():
            if self._matches(target, filter_doc):
                target.update(update.get("$set") or {})
                matched += 1
        return {"matched_count": matched, "modified_count": matched}

    async def delete(self, filter_doc, *, many=False):
        doomed = [
            guild_id for guild_id, target in self.cxn.targets.items()
            if self._matches(target, filter_doc)
        ]
        for guild_id in doomed[: None if many else 1]:
            del self.cxn.targets[guild_id]
        return len(doomed[: None if many else 1])

    async def count(self, filter_doc=None):
        return sum(1 for target in self.cxn.targets.values() if self._matches(target, filter_doc))


class _MediaDocuments:
    """No images attached: the delivery tests only pin text copies."""

    def __init__(self, cxn):
        self.cxn = cxn

    async def read(self, filter_doc=None, *, projection=None, sort=None, limit=None, skip=None):
        return []

    async def read_one(self, filter_doc, projection=None):
        return None


class _NotificationDocuments:
    """The per-guild announcement opt-ins as documents."""

    def __init__(self, cxn):
        self.cxn = cxn

    async def read(self, filter_doc=None, *, projection=None, sort=None, limit=None, skip=None):
        return [
            {"guild_id": guild_id, "channel_id": channel_id}
            for guild_id, channel_id in self.cxn.guilds.items()
        ]

    async def read_one(self, filter_doc, projection=None):
        guild_id = (filter_doc or {}).get("guild_id")
        channel_id = self.cxn.guilds.get(guild_id)
        if channel_id is None:
            return None
        return {"guild_id": guild_id, "channel_id": channel_id}

    async def delete(self, filter_doc, *, many=False):
        guild_id = (filter_doc or {}).get("guild_id")
        if self.cxn.guilds.get(guild_id) != (filter_doc or {}).get("channel_id"):
            return 0
        del self.cxn.guilds[guild_id]
        return 1


class _Cxn:
    """Just enough of the pool API for one delivery run."""

    def __init__(self, guilds):
        self.guilds = dict(guilds)
        self.targets = {}
        self.broadcast = {
            "broadcast_id": "bc1", "title": "Title", "body": "Body",
            "footer": "", "accent": "C8A882", "status": "sending",
            "target_count": 0, "sent_count": 0, "failed_count": 0,
            "skipped_count": 0, "edited_count": 0, "last_error": None,
        }

    def documents(self, name):
        if name == "staff_broadcast_targets":
            return _TargetDocuments(self)
        if name == "staff_broadcast_media":
            return _MediaDocuments(self)
        if name == "notification_channels":
            return _NotificationDocuments(self)
        assert name == "staff_broadcasts", name
        return _BroadcastDocuments(self)


class _Bot:
    def __init__(self, cxn, guild_ids):
        self.cxn = cxn
        self.guild_ids = set(guild_ids)
        self.loop = SimpleNamespace(is_running=lambda: True)

    def is_ready(self):
        return True

    def get_guild(self, guild_id):
        return SimpleNamespace(id=guild_id) if guild_id in self.guild_ids else None

    def get_channel(self, channel_id):
        return None

    async def fetch_channel(self, channel_id):
        raise _not_found()


def test_removed_server_and_deleted_channel_are_skipped_not_failed():
    # Guild 10 removed Niko, guild 20 deleted the announcement channel.
    cxn = _Cxn({10: 100, 20: 200})
    bot = _Bot(cxn, guild_ids=[20])
    interval = broadcast.SEND_INTERVAL_SECONDS
    broadcast.SEND_INTERVAL_SECONDS = 0
    try:
        asyncio.run(broadcast.deliver_broadcast(bot, "bc1"))
    finally:
        broadcast.SEND_INTERVAL_SECONDS = interval

    assert cxn.broadcast["status"] == "sent"
    assert cxn.broadcast["failed_count"] == 0
    assert cxn.broadcast["sent_count"] == 0
    assert cxn.broadcast["skipped_count"] == 2
    # The dead opt-ins are cleared so the next run is clean too.
    assert cxn.guilds == {}


def test_a_permission_error_still_reports_a_failure():
    class _ForbiddenBot(_Bot):
        async def fetch_channel(self, channel_id):
            raise discord.Forbidden(
                SimpleNamespace(status=403, reason="Forbidden"), "Missing Access",
            )

    status, message_id, error = asyncio.run(broadcast._send_copy(
        _ForbiddenBot(_Cxn({}), guild_ids=[20]), 200,
        {"title": "t", "body": "b", "footer": "", "accent": "C8A882"}, [], 20,
    ))
    assert (status, message_id) == ("failed", None)
    assert "could not be reached" in error


# ── Advanced composer options: mention overrides and spoilers ────────────────
# The editor's advanced section stores three independent mention switches and a
# container spoiler; each uploaded image carries its own spoiler flag.


def test_advanced_composer_options_are_stored_and_serialised():
    source = (ROOT / "src/events/startup/database.py").read_text(encoding="utf-8")
    assert "spoiler      INTEGER NOT NULL DEFAULT 0" in source
    assert "allowed_mentions TEXT NOT NULL DEFAULT 'everyone,roles,users'" in source
    assert "ALTER TABLE {table} ADD COLUMN {column} {definition}" in source
    assert '("staff_broadcast_media", (' in source

    from webapp.routes import staff_broadcast_routes as routes

    row = database.Row({
        "broadcast_id": "abc123",
        "title": "Maintenance",
        "body": "Back at 20:00",
        "created_by": 1,
    })
    media = [database.Row({"media_id": "m1", "filename": "a.png"})]

    payload = routes._serialise(row, media)

    # A row written before these options existed behaves exactly as it used to.
    assert payload["spoiler"] is False
    assert payload["allowed_mentions"] == ["everyone", "roles", "users"]
    assert payload["media"][0]["spoiler"] is False


def test_mention_overrides_are_independent_switches():
    assert broadcast.mention_overrides(None).to_dict()["parse"] == ["everyone", "users", "roles"]
    # Every switch off is how a broadcast arrives without pinging anybody.
    assert broadcast.mention_overrides([]).to_dict()["parse"] == []
    assert broadcast.mention_overrides("").to_dict()["parse"] == []
    assert broadcast.mention_overrides(["roles"]).to_dict()["parse"] == ["roles"]
    # Unknown kinds are dropped rather than stored, and order is canonical.
    assert broadcast.normalise_mentions("users, bogus, everyone") == "everyone,users"

    from webapp.routes import staff_broadcast_routes as routes

    fields, message = routes._clean_fields({"spoiler": True, "allowed_mentions": ["roles"]})
    assert message is None
    assert fields["spoiler"] is True
    assert fields["allowed_mentions"] == "roles"
    fields, message = routes._clean_fields({"spoiler": False, "allowed_mentions": []})
    assert message is None
    assert fields["allowed_mentions"] == ""


def test_the_container_and_a_single_image_can_be_spoilers():
    view = broadcast.build_broadcast_view(
        "Title", "Body", "Footer", "C8A882",
        [{"filename": "a.png", "spoiler": 1}, {"filename": "b.png"}],
        spoiler=True,
    )
    container = view.children[0]
    assert container.spoiler is True
    gallery = container.children[4]
    assert [item.spoiler for item in gallery.items] == [True, False]

    plain = broadcast.build_broadcast_view("Title", "Body", "Footer", "C8A882", [])
    assert plain.children[0].spoiler is False


def test_sending_applies_the_mention_allow_list_and_the_spoiler():
    captured = {}

    class _Channel:
        async def send(self, **kwargs):
            captured.update(kwargs)
            return SimpleNamespace(id=42)

    bot = SimpleNamespace(get_channel=lambda channel_id: _Channel(), is_ready=lambda: True)
    row = {
        "title": "Title", "body": "Body", "footer": "Footer", "accent": "C8A882",
        "spoiler": 1, "allowed_mentions": "",
    }

    status, message_id, _ = asyncio.run(broadcast._send_copy(bot, 5, row, []))

    assert (status, message_id) == ("sent", 42)
    assert captured["allowed_mentions"].to_dict()["parse"] == []
    assert captured["view"].children[0].spoiler is True


def test_the_image_spoiler_route_is_owner_only_and_csrf_guarded():
    routes = (ROOT / "src/webapp/routes/staff_broadcast_routes.py").read_text(encoding="utf-8")
    assert '"/api/staff/broadcasts/<broadcast_id>/media/<media_id>", methods=["PATCH"]' in routes
    assert '"$set": {"filename": filename, "spoiler": keep_spoiler}' in routes
    assert "def api_update_staff_broadcast_media" in routes
    assert '"allowed_mentions": fields["allowed_mentions"]' in routes


def test_renaming_an_image_keeps_its_real_extension():
    from webapp.routes import staff_broadcast_routes as routes

    # The readable part is sanitised the same way an upload's is.
    assert routes._media_stem("Launch banner.png") == "Launch-banner"
    assert routes._media_stem("  ../screenshot.PNG ") == "screenshot"
    assert routes._media_stem("...") == ""


def test_the_media_route_renames_without_resetting_the_spoiler():
    routes = (ROOT / "src/webapp/routes/staff_broadcast_routes.py").read_text(encoding="utf-8")
    assert 'if "spoiler" not in body and "filename" not in body' in routes
    # Both fields are written together so a rename never clears the spoiler.
    assert '"$set": {"filename": filename, "spoiler": keep_spoiler}' in routes
    assert "Another image already uses that name." in routes
    assert "_media_extension(str(media.get('content_type') or '')" in routes
