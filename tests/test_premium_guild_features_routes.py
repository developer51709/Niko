"""Dashboard API gating for the custom economy and server backups.

The money-critical rule: a custom server economy and creating/updating server
backups need active premium, while reading the economy settings and restoring
a backup stay free. These tests drive the real Flask routes with an in-memory
database.
"""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

import webapp.auth as webapp_auth  # noqa: E402
from test_guild_economy import FakePool as EconomyPool, GUILD as ECO_GUILD  # noqa: E402
from test_server_backups import (  # noqa: E402
    FakeGuild as OldGuild,
    FakePool as BackupPool,
    GUILD as BACKUP_GUILD,
    OWNER,
    TARGET,
    TargetGuild,
)
from webapp.routes import guild_economy_routes, server_backup_routes  # noqa: E402


class _Blacklist:
    def get_user_entry(self, _user_id):
        return None

    def get_guild_entry(self, _guild_id):
        return None


def _falseish(_value):
    return False


@pytest.fixture(autouse=True)
def _auth_bypass(monkeypatch):
    manager = _Blacklist()
    monkeypatch.setattr(webapp_auth, "_load_blacklist_manager", lambda: manager)


def _client(app, user_id="99", managed=("1111",)):
    client = app.test_client()
    with client.session_transaction() as session:
        session["user"] = {"id": str(user_id), "username": "Tester"}
        session["access_token"] = "token"
        session["token_exp"] = time.time() + 3600
        session["csrf_token"] = "csrf-token"
        session["managed_guild_ids"] = list(managed)
        session["managed_guilds_at"] = time.time()
    return client


def _post(client, path, payload=None):
    return client.post(
        path,
        json=payload or {},
        headers={"X-CSRF-Token": "csrf-token"},
    )


def _bot(pool, guilds=()):
    by_id = {int(guild.id): guild for guild in guilds}
    return SimpleNamespace(
        cxn=pool,
        guilds=list(guilds),
        get_guild=lambda gid: by_id.get(int(gid)),
        get_channel=lambda _cid: None,
    )


# ── Guild economy API ───────────────────────────────────────────────────────

def test_economy_settings_load_without_premium_but_saving_needs_it(monkeypatch):
    pool = EconomyPool()
    bot = _bot(pool)
    monkeypatch.setattr(guild_economy_routes, "_discord_bot", bot)
    monkeypatch.setattr(
        guild_economy_routes, "run_on_bot_loop",
        lambda awaitable, timeout=8: asyncio.run(awaitable),
    )
    client = _client(guild_economy_routes.app, user_id="99", managed=(str(ECO_GUILD),))

    response = client.get(f"/api/guild/{ECO_GUILD}/economy")
    assert response.status_code == 200
    body = response.get_json()
    assert body["settings"]["enabled"] is False
    assert body["premium"]["active"] is False
    assert body["active"] is False

    # Saving without premium is refused with the upgrade target.
    refused = _post(client, f"/api/guild/{ECO_GUILD}/economy", {"enabled": True})
    assert refused.status_code == 402
    assert refused.get_json()["premium_required"] is True
    assert refused.get_json()["upgrade_url"] == f"/billing?guild={ECO_GUILD}"

    # Active premium: saving works and the GET reflects it.
    pool.set_premium(ECO_GUILD, active=True)
    saved = _post(client, f"/api/guild/{ECO_GUILD}/economy", {
        "enabled": True,
        "currency_name": "Gems",
        "currency_symbol": "💎",
        "starting_balance": 250,
        "card_accent": "#A1B2C3",
        "lottery_channel_id": None,
    })
    assert saved.status_code == 200, saved.get_json()
    assert saved.get_json()["settings"]["currency_name"] == "Gems"
    assert saved.get_json()["active"] is True

    # Once premium lapses the settings still load, the economy pauses, and the
    # save button is refused again; nothing is deleted.
    pool.set_premium(ECO_GUILD, active=False)
    lapsed = client.get(f"/api/guild/{ECO_GUILD}/economy")
    assert lapsed.status_code == 200
    lapsed_body = lapsed.get_json()
    assert lapsed_body["settings"]["currency_name"] == "Gems"
    assert lapsed_body["settings"]["starting_balance"] == 250
    assert lapsed_body["premium"]["active"] is False
    assert lapsed_body["active"] is False
    assert _post(client, f"/api/guild/{ECO_GUILD}/economy", {"enabled": False}).status_code == 402


def test_economy_save_validates_the_payload(monkeypatch):
    pool = EconomyPool()
    pool.set_premium(ECO_GUILD, active=True)
    bot = _bot(pool)
    monkeypatch.setattr(guild_economy_routes, "_discord_bot", bot)
    monkeypatch.setattr(
        guild_economy_routes, "run_on_bot_loop",
        lambda awaitable, timeout=8: asyncio.run(awaitable),
    )
    client = _client(guild_economy_routes.app, user_id="99", managed=(str(ECO_GUILD),))

    bad = _post(client, f"/api/guild/{ECO_GUILD}/economy", {"card_accent": "gold"})
    assert bad.status_code == 400
    assert "hex" in bad.get_json()["error"].lower()

    # CSRF is enforced on the save route.
    missing_csrf = client.post(f"/api/guild/{ECO_GUILD}/economy", json={"enabled": True})
    assert missing_csrf.status_code == 403


# ── Server backups API ──────────────────────────────────────────────────────

def test_backups_create_and_update_need_premium_but_restore_is_free(monkeypatch):
    pool = BackupPool()
    old_guild = OldGuild()
    target_guild = TargetGuild()
    bot = _bot(pool, guilds=[old_guild, target_guild])
    monkeypatch.setattr(server_backup_routes, "_discord_bot", bot)
    monkeypatch.setattr(
        server_backup_routes, "run_on_bot_loop",
        lambda awaitable, timeout=8: asyncio.run(awaitable),
    )
    client = _client(
        server_backup_routes.app,
        user_id=str(OWNER),
        managed=(str(BACKUP_GUILD), str(TARGET)),
    )

    # Creating a backup without premium is refused.
    refused = _post(client, f"/api/guild/{BACKUP_GUILD}/backups", {"label": "before"})
    assert refused.status_code == 402
    assert refused.get_json()["upgrade_url"] == f"/billing?guild={BACKUP_GUILD}"

    # With premium it works.
    pool.set_premium(BACKUP_GUILD, active=True)
    created = _post(client, f"/api/guild/{BACKUP_GUILD}/backups", {"label": "before"})
    assert created.status_code == 200, created.get_json()
    backup = created.get_json()["backup"]
    backup_id = backup["backup_id"]
    assert backup["summary"]["roles"] == 1

    # The list includes it for the owner.
    listed = client.get("/api/backups")
    assert listed.status_code == 200
    assert [row["backup_id"] for row in listed.get_json()["backups"]] == [backup_id]

    # Updating after premium lapses is refused...
    pool.set_premium(BACKUP_GUILD, active=False)
    update = _post(client, f"/api/backups/{backup_id}/refresh", {})
    assert update.status_code == 402

    # ...but restoring is not. This is the recovery path after a nuke or a
    # deleted server, so it must work with no active subscription.
    restored = _post(
        client, f"/api/backups/{backup_id}/restore", {"guild_id": str(TARGET)}
    )
    assert restored.status_code == 200, restored.get_json()
    report = restored.get_json()["report"]
    assert report["roles_created"] == 1
    assert report["categories_created"] == 1
    assert report["channels_created"] == 1
    assert report["emojis_created"] == 1
    assert report["stickers_created"] == 1
    assert [role.name for role in target_guild.created_roles] == ["Members"]

    # Deleting is also free.
    deleted = client.delete(
        f"/api/backups/{backup_id}", headers={"X-CSRF-Token": "csrf-token"}
    )
    assert deleted.status_code == 200
    assert client.get("/api/backups").get_json()["backups"] == []


def test_restore_requires_managing_the_target_and_owning_the_backup(monkeypatch):
    pool = BackupPool()
    old_guild = OldGuild()
    target_guild = TargetGuild()
    bot = _bot(pool, guilds=[old_guild, target_guild])
    monkeypatch.setattr(server_backup_routes, "_discord_bot", bot)
    monkeypatch.setattr(
        server_backup_routes, "run_on_bot_loop",
        lambda awaitable, timeout=8: asyncio.run(awaitable),
    )
    pool.set_premium(BACKUP_GUILD, active=True)
    owner_client = _client(
        server_backup_routes.app, user_id=str(OWNER),
        managed=(str(BACKUP_GUILD), str(TARGET)),
    )
    created = _post(owner_client, f"/api/guild/{BACKUP_GUILD}/backups", {})
    backup_id = created.get_json()["backup"]["backup_id"]

    # A stranger cannot see or restore the backup.
    stranger = _client(
        server_backup_routes.app, user_id="12345", managed=(str(TARGET),),
    )
    assert stranger.get("/api/backups").get_json()["backups"] == []
    assert _post(
        stranger, f"/api/backups/{backup_id}/restore", {"guild_id": str(TARGET)}
    ).status_code == 404

    # The owner cannot restore into a server they do not manage.
    not_managed = _client(
        server_backup_routes.app, user_id=str(OWNER),
        managed=(str(BACKUP_GUILD),),
    )
    refused = _post(
        not_managed, f"/api/backups/{backup_id}/restore", {"guild_id": str(TARGET)}
    )
    assert refused.status_code == 403


def test_backup_access_uses_creator_and_live_owner(monkeypatch):
    backup = {"owner_id": "555", "guild_id": str(BACKUP_GUILD)}

    class Pool:
        async def documents(self, name):
            return SimpleNamespace(read_one=lambda query: _async_value({"owner_id": "777"}))  # noqa: E501

    guild = SimpleNamespace(id=BACKUP_GUILD, owner_id=99)
    bot = SimpleNamespace(get_guild=lambda gid: guild if gid == BACKUP_GUILD else None)
    monkeypatch.setattr(server_backup_routes, "_discord_bot", bot)
    monkeypatch.setattr(server_backup_routes, "_pool", lambda: Pool())
    monkeypatch.setattr(
        server_backup_routes, "run_on_bot_loop",
        lambda awaitable, timeout=8: asyncio.run(awaitable),
    )

    # The creator and the live server owner can use the backup.
    assert server_backup_routes._can_access_backup(backup, 555) is True
    assert server_backup_routes._can_access_backup(backup, 99) is True
    # A stale recorded owner has no access while the bot still sees the server.
    assert server_backup_routes._can_access_backup(backup, 777) is False
    # Once the bot has left, the recorded owner can recover.
    monkeypatch.setattr(server_backup_routes, "_discord_bot", SimpleNamespace(get_guild=lambda gid: None))
    assert server_backup_routes._can_access_backup(backup, 777) is True


async def _async_value(value):
    return value
