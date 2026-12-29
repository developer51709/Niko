"""
Startup — database initialisation.
Handles connection, table creation, and legacy migrations.
"""

import os
import secrets
import sqlite3 as _sqlite3
import time

import database
from utils import logging


DATABASE_PATH = "data/database.db"


async def _migrate_follows(bot):
    """Add the notify-management columns to an existing follows table.

    MongoDB is schema-less, so the ALTERs are skipped there and the missing
    fields simply read as their defaults through utils.social.follows.
    """
    for column, definition in (
        ("enabled", "INTEGER NOT NULL DEFAULT 1"),
        ("ping_role_id", "INTEGER"),
        ("failures", "INTEGER NOT NULL DEFAULT 0"),
        ("last_checked_at", "TEXT"),
    ):
        try:
            await bot.cxn.execute(f"ALTER TABLE follows ADD COLUMN {column} {definition}")
        except Exception:
            pass  # column already exists

    # Backfill so the dashboard can show health for rows created before the
    # migration: a paused flag of NULL would render as an unknown state.
    try:
        follows_store = bot.cxn.documents("follows")
        for document in await follows_store.read():
            patch = {}
            if document.get("enabled") is None:
                patch["enabled"] = 1
            if document.get("failures") is None:
                patch["failures"] = 0
            if patch:
                await follows_store.update(
                    {
                        "guild_id": document["guild_id"],
                        "platform": document["platform"],
                        "username": document["username"],
                    },
                    {"$set": patch},
                )
    except Exception:
        pass


async def _create_tables(bot):
    if not bot.cxn:
        return

    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS voicemaster_settings (
            guild_id          INTEGER PRIMARY KEY,
            join_channel_id   INTEGER,
            category_id       INTEGER,
            default_name      TEXT DEFAULT '{user}''s Channel',
            default_limit     INTEGER DEFAULT 0,
            default_bitrate   INTEGER DEFAULT 64000,
            default_region    TEXT,
            interface_enabled INTEGER DEFAULT 1,
            auto_role         INTEGER,
            join_role         INTEGER
        )
    """)
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS voicemaster_channels (
            channel_id  INTEGER PRIMARY KEY,
            owner_id    INTEGER NOT NULL,
            guild_id    INTEGER NOT NULL,
            created_at  TEXT NOT NULL DEFAULT (datetime('now'))
        )
    """)
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS follows (
            guild_id     INTEGER,
            platform     TEXT,
            username     TEXT,
            channel_id   INTEGER,
            template     TEXT,
            last_post_id TEXT,
            PRIMARY KEY  (guild_id, platform, username)
        )
    """)
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS notification_channels (
            guild_id   INTEGER PRIMARY KEY,
            channel_id INTEGER NOT NULL,
            updated_at TEXT NOT NULL DEFAULT (datetime('now'))
        )
    """)
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS notifier_config (
            guild_id           INTEGER PRIMARY KEY,
            enabled            INTEGER NOT NULL DEFAULT 1,
            default_channel_id INTEGER,
            ping_role_id       INTEGER,
            updated_at         TEXT NOT NULL DEFAULT (datetime('now'))
        )
    """)

    # ── Follows: pause, per-account role ping, custom template, health ──
    # Older rows keep working: a missing `enabled` reads as paused=False and a
    # missing `failures` reads as 0, so only new columns need to be added here.
    await _migrate_follows(bot)
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS suggestion_config (
            guild_id  INTEGER PRIMARY KEY,
            channel_id INTEGER,
            next_id   INTEGER NOT NULL DEFAULT 1
        )
    """)
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS ai_config (
            guild_id INTEGER PRIMARY KEY,
            personality TEXT NOT NULL DEFAULT 'cafe',
            enabled INTEGER NOT NULL DEFAULT 1,
            ai_name TEXT NOT NULL DEFAULT 'Niko',
            ai_actions_experiment INTEGER NOT NULL DEFAULT 0,
            better_context_experiment INTEGER NOT NULL DEFAULT 0,
            multimodal_experiment INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL DEFAULT (datetime('now'))
        )
    """)
    for col_name, col_def in [
        ("ai_name", "TEXT NOT NULL DEFAULT 'Niko'"),
        ("ai_actions_experiment", "INTEGER NOT NULL DEFAULT 0"),
        ("better_context_experiment", "INTEGER NOT NULL DEFAULT 0"),
        ("multimodal_experiment", "INTEGER NOT NULL DEFAULT 0"),
    ]:
        try:
            await bot.cxn.execute(f"ALTER TABLE ai_config ADD COLUMN {col_name} {col_def}")
        except Exception:
            pass

    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS ai_memory (
            guild_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            memory TEXT NOT NULL DEFAULT '',
            history TEXT NOT NULL DEFAULT '[]',
            updated_at TEXT NOT NULL DEFAULT (datetime('now')),
            PRIMARY KEY (guild_id, user_id)
        )
    """)

    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS staff_applications (
            id                TEXT PRIMARY KEY,
            guild_id          INTEGER NOT NULL,
            role_id           TEXT NOT NULL,
            title             TEXT NOT NULL,
            description       TEXT NOT NULL DEFAULT '',
            questions         TEXT NOT NULL DEFAULT '[]',
            eligible_role_ids TEXT NOT NULL DEFAULT '[]',
            status            TEXT NOT NULL DEFAULT 'open',
            created_by        TEXT NOT NULL,
            created_at        TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at        TEXT NOT NULL DEFAULT (datetime('now'))
        )
    """)
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS staff_application_submissions (
            application_id TEXT NOT NULL,
            user_id        TEXT NOT NULL,
            answers        TEXT NOT NULL DEFAULT '[]',
            receipt_id     TEXT NOT NULL,
            submitted_at   TEXT NOT NULL DEFAULT (datetime('now')),
            review_status  TEXT NOT NULL DEFAULT 'pending',
            reviewed_by    TEXT,
            reviewed_at    TEXT,
            PRIMARY KEY (application_id, user_id)
        )
    """)
    # Keep existing submissions intact while adding review metadata.
    for col_name, col_def in [
        ("review_status", "TEXT NOT NULL DEFAULT 'pending'"),
        ("reviewed_by", "TEXT"),
        ("reviewed_at", "TEXT"),
    ]:
        try:
            await bot.cxn.execute(f"ALTER TABLE staff_application_submissions ADD COLUMN {col_name} {col_def}")
        except Exception:
            pass

    # Niko's official team recruitment is intentionally isolated from guild
    # staff applications: no guild administrator or guild API can manage these.
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS staff_team_openings (
            id TEXT PRIMARY KEY,
            role_id TEXT NOT NULL,
            title TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            questions TEXT NOT NULL DEFAULT '[]',
            status TEXT NOT NULL DEFAULT 'open',
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now'))
        )
    """)
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS staff_team_submissions (
            opening_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            answers TEXT NOT NULL DEFAULT '[]',
            receipt_id TEXT NOT NULL,
            submitted_at TEXT NOT NULL DEFAULT (datetime('now')),
            review_status TEXT NOT NULL DEFAULT 'pending',
            reviewed_by TEXT,
            reviewed_at TEXT,
            PRIMARY KEY (opening_id, user_id)
        )
    """)

    # Web verification challenges. The link a member opens is answered on the
    # website, which is a different thread (and, after a failover, a different
    # process) from the button that issued it, so the code and the attempt count
    # live here rather than in memory. Rows are single-use and expire.
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS verification_challenges (
            token      TEXT PRIMARY KEY,
            guild_id   INTEGER NOT NULL,
            user_id    INTEGER NOT NULL,
            code       TEXT NOT NULL,
            attempts   INTEGER NOT NULL DEFAULT 0,
            created_at REAL NOT NULL,
            expires_at REAL NOT NULL
        )
    """)
    await bot.cxn.execute(
        "CREATE INDEX IF NOT EXISTS verification_challenges_user "
        "ON verification_challenges (user_id)"
    )

    # ── Last.fm listening (the /fm cog) ───────────────────────────────────
    # A member links their Last.fm handle once; every listening command reads
    # from that link. ``checked_at`` records the last time the handle was seen
    # to exist on Last.fm, so a renamed or deleted account is re-checked rather
    # than trusted forever.
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS lastfm_users (
            user_id     INTEGER PRIMARY KEY,
            username    TEXT NOT NULL,
            session_key TEXT,
            linked_at   REAL NOT NULL,
            checked_at  REAL NOT NULL DEFAULT 0
        )
    """)
    # Web auth (the website's linking callback) stores the session key Last.fm
    # returns. It is the proof the member owns the handle, so it is kept beside
    # the name; a table created before the flow existed needs the column added.
    try:
        await bot.cxn.execute("ALTER TABLE lastfm_users ADD COLUMN session_key TEXT")
    except Exception:
        pass  # column already exists; MongoDB is schema-less

    # The guild artist index is what makes ``whoknows`` and ``crowns`` fast:
    # one row per (guild, member, artist) holding that member's playcount. It is
    # filled from the members' own top artists when they use /fm (or /fm
    # update), never by scanning every member of a server.
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS lastfm_artist_index (
            guild_id    INTEGER NOT NULL,
            user_id     INTEGER NOT NULL,
            artist_key  TEXT NOT NULL,
            artist_name TEXT NOT NULL,
            playcount   INTEGER NOT NULL DEFAULT 0,
            updated_at  REAL NOT NULL DEFAULT 0,
            PRIMARY KEY (guild_id, user_id, artist_key)
        )
    """)
    await bot.cxn.execute(
        "CREATE INDEX IF NOT EXISTS lastfm_artist_index_lookup "
        "ON lastfm_artist_index (guild_id, artist_key)"
    )

    # ── Official staff broadcasts (dashboard composer) ─────────────────────
    # The composer lives in the staff workspace now, so a broadcast is a stored
    # record rather than a Discord view. Media is kept base64-encoded beside the
    # row and re-uploaded as a real attachment for every delivery, so a copy
    # never depends on a CDN URL that may expire.
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS staff_broadcasts (
            broadcast_id TEXT PRIMARY KEY,
            title        TEXT NOT NULL DEFAULT '',
            body         TEXT NOT NULL DEFAULT '',
            accent       TEXT NOT NULL DEFAULT 'C8A882',
            footer       TEXT NOT NULL DEFAULT 'Official Niko staff announcement',
            status       TEXT NOT NULL DEFAULT 'draft',
            created_by   INTEGER NOT NULL,
            created_at   REAL NOT NULL,
            updated_at   REAL NOT NULL,
            target_count INTEGER NOT NULL DEFAULT 0,
            sent_count   INTEGER NOT NULL DEFAULT 0,
            failed_count INTEGER NOT NULL DEFAULT 0,
            skipped_count INTEGER NOT NULL DEFAULT 0,
            edited_count INTEGER NOT NULL DEFAULT 0,
            last_error   TEXT,
            spoiler      INTEGER NOT NULL DEFAULT 0,
            allowed_mentions TEXT NOT NULL DEFAULT 'everyone,roles,users'
        )
    """)
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS staff_broadcast_media (
            media_id     TEXT PRIMARY KEY,
            broadcast_id TEXT NOT NULL,
            filename     TEXT NOT NULL,
            content_type TEXT NOT NULL,
            size         INTEGER NOT NULL DEFAULT 0,
            position     INTEGER NOT NULL DEFAULT 0,
            data         TEXT NOT NULL,
            created_at   REAL NOT NULL,
            spoiler      INTEGER NOT NULL DEFAULT 0
        )
    """)
    # Composer options added after the first broadcasts were stored. SQLite
    # needs the columns on an existing table; MongoDB is schema-less, so the
    # failed ALTER is expected there and the missing fields read as defaults.
    for table, columns in (
        ("staff_broadcasts", (
            ("spoiler", "INTEGER NOT NULL DEFAULT 0"),
            ("allowed_mentions", "TEXT NOT NULL DEFAULT 'everyone,roles,users'"),
        )),
        ("staff_broadcast_media", (
            ("spoiler", "INTEGER NOT NULL DEFAULT 0"),
        )),
    ):
        for column, definition in columns:
            try:
                await bot.cxn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
            except Exception:
                pass  # column already exists; MongoDB is schema-less
    await bot.cxn.execute(
        "CREATE INDEX IF NOT EXISTS idx_staff_broadcast_media "
        "ON staff_broadcast_media (broadcast_id, position)"
    )
    # One row per guild that was eligible when the broadcast started. The
    # snapshot is what makes an edit deterministic: only messages recorded here
    # are updated when the copy changes.
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS staff_broadcast_targets (
            broadcast_id TEXT NOT NULL,
            guild_id     INTEGER NOT NULL,
            channel_id   INTEGER NOT NULL,
            message_id   INTEGER,
            status       TEXT NOT NULL DEFAULT 'pending',
            error        TEXT,
            updated_at   REAL,
            PRIMARY KEY (broadcast_id, guild_id)
        )
    """)
    await bot.cxn.execute(
        "CREATE INDEX IF NOT EXISTS idx_staff_broadcast_targets "
        "ON staff_broadcast_targets (broadcast_id, status)"
    )
    # A delivery or copy update runs on the bot loop. If the process stopped
    # mid-run, the row would otherwise stay "sending" and block every later
    # edit, so the leftover is marked failed for the owner to retry.
    try:
        stale_before = time.time() - 300
        broadcast_store = bot.cxn.documents("staff_broadcasts")
        for document in await broadcast_store.read(
            {"status": "sending", "updated_at": {"$lt": stale_before}}
        ):
            await broadcast_store.update(
                {"broadcast_id": document["broadcast_id"]},
                {"$set": {
                    "status": "failed",
                    "last_error": "The bot restarted before this broadcast finished.",
                    "updated_at": time.time(),
                }},
            )
        # A copy update that was interrupted still has every delivered message
        # on Discord, so the broadcast returns to a normal "sent" state.
        for document in await broadcast_store.read(
            {"status": "syncing", "updated_at": {"$lt": stale_before}}
        ):
            await broadcast_store.update(
                {"broadcast_id": document["broadcast_id"]},
                {"$set": {
                    "status": "sent",
                    "last_error": "The bot restarted before every delivered copy was updated.",
                    "updated_at": time.time(),
                }},
            )
    except Exception:
        pass

    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS support_server_config (
            guild_id INTEGER PRIMARY KEY,
            role_ids TEXT NOT NULL DEFAULT '{}',
            channel_ids TEXT NOT NULL DEFAULT '{}',
            invite_url TEXT,
            updated_at TEXT NOT NULL DEFAULT (datetime('now'))
        )
    """)
    try:
        await bot.cxn.execute("ALTER TABLE support_server_config ADD COLUMN invite_url TEXT")
    except Exception:
        pass
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS support_server_panels (
            guild_id INTEGER NOT NULL,
            panel_key TEXT NOT NULL,
            channel_id INTEGER NOT NULL,
            message_id INTEGER NOT NULL,
            updated_at TEXT NOT NULL DEFAULT (datetime('now')),
            PRIMARY KEY (guild_id, panel_key)
        )
    """)
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS staff_members (
             user_id     INTEGER PRIMARY KEY,
            role        TEXT NOT NULL,
            assigned_by INTEGER NOT NULL,
            assigned_at REAL NOT NULL,
            public_name TEXT,
            public_bio  TEXT,
            public_avatar_url TEXT,
            public_banner_url TEXT,
            public_links TEXT,
            public_visible INTEGER NOT NULL DEFAULT 1,
            staff_status TEXT NOT NULL DEFAULT 'active',
            status_reason TEXT,
            status_changed_by INTEGER,
            status_changed_at REAL,
            card_theme TEXT,
            card_accent TEXT,
            card_show_status INTEGER NOT NULL DEFAULT 1,
            card_style TEXT
        )
    """)
    # Keep existing installations compatible with the richer public staff profile
    # and the active/suspended/former staff lifecycle.
    for col_name, col_def in [
        ("public_name", "TEXT"),
        ("public_bio", "TEXT"),
        ("public_avatar_url", "TEXT"),
        ("public_banner_url", "TEXT"),
        ("public_links", "TEXT"),
        ("public_visible", "INTEGER NOT NULL DEFAULT 1"),
        ("staff_status", "TEXT NOT NULL DEFAULT 'active'"),
        ("status_reason", "TEXT"),
        ("status_changed_by", "INTEGER"),
        ("status_changed_at", "REAL"),
        # GitHub README card presentation for the public staff profile.
        ("card_theme", "TEXT"),
        ("card_accent", "TEXT"),
        ("card_show_status", "INTEGER NOT NULL DEFAULT 1"),
        ("card_style", "TEXT"),
    ]:
        try:
            await bot.cxn.execute(f"ALTER TABLE staff_members ADD COLUMN {col_name} {col_def}")
        except Exception:
            pass
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS global_profile (
            id INTEGER PRIMARY KEY DEFAULT 1,
            avatar_url TEXT,
            banner_url TEXT,
            updated_by INTEGER,
            updated_at REAL
        )
    """)
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS suggestions (
            message_id INTEGER PRIMARY KEY,
            guild_id   INTEGER NOT NULL,
            suggestion_id INTEGER NOT NULL,
            text       TEXT NOT NULL,
            author_id  INTEGER NOT NULL,
            status     TEXT NOT NULL DEFAULT 'open',
            up         INTEGER NOT NULL DEFAULT 0,
            down       INTEGER NOT NULL DEFAULT 0,
            voters     TEXT NOT NULL DEFAULT '{}',
            channel_id INTEGER NOT NULL,
            verdict    TEXT,
            created_at INTEGER NOT NULL
        )
    """)

    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS youtube (
            channel_id TEXT PRIMARY KEY,
            last_video TEXT
        )
    """)
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS youtube_history (
            channel_id TEXT,
            video_id   TEXT,
            PRIMARY KEY (channel_id, video_id)
        )
    """)

    await _backfill_youtube_history(bot)

    # Check if levels table needs migration (SQLite) or create it (MongoDB)
    if bot.cxn.db_type == "sqlite":
        try:
            cols = await bot.cxn.fetch("PRAGMA table_info(levels)")
            col_names = {row["name"] for row in cols}
            if cols and "guild_id" not in col_names:
                await bot.cxn.execute("ALTER TABLE levels RENAME TO levels_old")
                await bot.cxn.execute("""
                    CREATE TABLE levels (
                        guild_id INTEGER,
                        user_id  INTEGER,
                        xp       INTEGER DEFAULT 0,
                        level    INTEGER DEFAULT 0,
                        PRIMARY KEY (guild_id, user_id)
                    )
                """)
                await bot.cxn.execute("DROP TABLE levels_old")
            else:
                await bot.cxn.execute("""
                    CREATE TABLE IF NOT EXISTS levels (
                        guild_id INTEGER,
                        user_id  INTEGER,
                        xp       INTEGER DEFAULT 0,
                        level    INTEGER DEFAULT 0,
                        PRIMARY KEY (guild_id, user_id)
                    )
                """)
        except Exception as e:
            logging.warning("DB", f"levels table migration warning: {e}")
    else:
        # MongoDB: just ensure the collection exists
        try:
            await bot.cxn.execute("""
                CREATE TABLE IF NOT EXISTS levels (
                    guild_id INTEGER,
                    user_id  INTEGER,
                    xp       INTEGER DEFAULT 0,
                    level    INTEGER DEFAULT 0,
                    PRIMARY KEY (guild_id, user_id)
                )
            """)
        except Exception as e:
            logging.warning("DB", f"levels table creation warning: {e}")

    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS level_config (
            guild_id         INTEGER PRIMARY KEY,
            xp_enabled       INTEGER DEFAULT 1,
            xp_multiplier    REAL    DEFAULT 1.0,
            xp_cooldown      INTEGER DEFAULT 0,
            level_up_channel INTEGER,
            level_up_message TEXT,
            level_up_image   TEXT,
            level_roles      TEXT,
            xp_excluded_channels TEXT,
            xp_vc_enabled    INTEGER DEFAULT 0,
            card_accent      TEXT,
            card_bg_top      TEXT,
            card_bg_bottom   TEXT
        )
    """)

    # ── Add card customization columns to existing databases ──
    for col_name, col_def in [
        ("xp_excluded_channels", "TEXT"),
        ("xp_vc_enabled",  "INTEGER DEFAULT 0"),
        ("card_accent",    "TEXT"),
        ("card_bg_top",    "TEXT"),
        ("card_bg_bottom", "TEXT"),
        ("level_up_image", "TEXT"),
    ]:
        try:
            await bot.cxn.execute(f"ALTER TABLE level_config ADD COLUMN {col_name} {col_def}")
        except Exception:
            pass  # column already exists

    old_follows = "data/follows.db"
    if os.path.exists(old_follows):
        try:
            old_conn = _sqlite3.connect(old_follows)
            rows = old_conn.execute("SELECT * FROM follows").fetchall()
            follows_store = bot.cxn.documents("follows")
            for row in rows:
                key = {
                    "guild_id": row[0],
                    "platform": row[1],
                    "username": row[2],
                }
                if await follows_store.read_one(key) is not None:
                    continue
                await follows_store.write({
                    **key,
                    "channel_id": row[3],
                    "template": row[4],
                    "last_post_id": row[5],
                })
            old_conn.close()
            os.rename(old_follows, old_follows + ".migrated")
            logging.success("DB", "Migrated follows.db → database.db")
        except Exception as e:
            logging.warning("DB", f"Could not migrate follows.db: {e}")

    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS premium_users (
            user_id INTEGER PRIMARY KEY
        )
    """)
    await _migrate_premium_users(bot)

    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS prefix_config (
            guild_id INTEGER PRIMARY KEY,
            prefixes TEXT NOT NULL
        )
    """)
    await _migrate_prefix_config(bot)

    # A server's own language choice. Discord only fills preferred_locale when
    # the server enables Community, so this is what lets every other server
    # pick a language too.
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS guild_languages (
            guild_id INTEGER PRIMARY KEY,
            language TEXT NOT NULL
        )
    """)

    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS donors (
            user_id        INTEGER PRIMARY KEY,
            total_donated  REAL    DEFAULT 0,
            last_donation  TEXT,
            last_track_id  TEXT
        )
    """)

    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS donation_invoices (
            order_id       TEXT PRIMARY KEY,
            track_id       TEXT UNIQUE,
            user_id        INTEGER NOT NULL,
            amount         REAL NOT NULL,
            currency       TEXT NOT NULL DEFAULT 'USD',
            pay_currency   TEXT,
            pay_link       TEXT,
            status         TEXT NOT NULL DEFAULT 'Waiting',
            channel_id     INTEGER,
            created_at     TEXT NOT NULL DEFAULT (datetime('now')),
            paid_at        TEXT
        )
    """)

    # `auto_renew` is a legacy column: premium is manual, and no code reads or
    # writes it. It stays in the schema for databases created before the flag
    # was dropped from the API, and is never selected again.
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS premium_subscriptions (
            guild_id        INTEGER PRIMARY KEY,
            plan            TEXT NOT NULL DEFAULT 'premium_monthly',
            status          TEXT NOT NULL DEFAULT 'active',
            price_cents     INTEGER NOT NULL DEFAULT 1500,
            currency        TEXT NOT NULL DEFAULT 'USD',
            started_at      TEXT NOT NULL DEFAULT (datetime('now')),
            expires_at      TEXT NOT NULL,
            auto_renew      INTEGER NOT NULL DEFAULT 1,
            source          TEXT NOT NULL DEFAULT 'purchase',
            gifted_by       INTEGER,
            gifted_by_name  TEXT,
            owner_id        INTEGER,
            reminder_sent_at TEXT,
            updated_at      TEXT NOT NULL DEFAULT (datetime('now'))
        )
    """)

    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS partners (
            guild_id                  INTEGER PRIMARY KEY,
            slug                      TEXT NOT NULL UNIQUE,
            guild_name                TEXT NOT NULL,
            guild_icon_url            TEXT,
            owner_id                  INTEGER,
            owner_name                TEXT,
            owner_avatar_url          TEXT,
            status                    TEXT NOT NULL DEFAULT 'active',
            ad_message                TEXT NOT NULL DEFAULT '',
            support_channel_id        INTEGER,
            support_message_id        INTEGER,
            premium_discount_percent  INTEGER NOT NULL DEFAULT 25,
            priority_support          INTEGER NOT NULL DEFAULT 1,
            notes                     TEXT,
            created_by                INTEGER,
            created_at                TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at                TEXT NOT NULL DEFAULT (datetime('now')),
            revoked_at                TEXT
        )
    """)

    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS premium_payments (
            order_id       TEXT PRIMARY KEY,
            track_id       TEXT UNIQUE,
            guild_id       INTEGER NOT NULL,
            payer_id       INTEGER NOT NULL,
            kind           TEXT NOT NULL DEFAULT 'purchase',
            months         INTEGER NOT NULL DEFAULT 1,
            amount_cents   INTEGER NOT NULL DEFAULT 1500,
            currency       TEXT NOT NULL DEFAULT 'USD',
            pay_currency   TEXT,
            address        TEXT,
            pay_amount     REAL,
            qr_code        TEXT,
            status         TEXT NOT NULL DEFAULT 'Waiting',
            issue_status   TEXT,
            issue_note     TEXT,
            resolved_by    INTEGER,
            resolved_at    TEXT,
            created_at     TEXT NOT NULL DEFAULT (datetime('now')),
            paid_at        TEXT,
            expires_at     INTEGER
        )
    """)
    # A discounted checkout records what the term would have cost, so campaign
    # performance stays separable from a mispriced payment.
    for column, definition in (
        ("list_cents", "INTEGER"),
        ("promo", "TEXT"),
    ):
        try:
            await bot.cxn.execute(
                f"ALTER TABLE premium_payments ADD COLUMN {column} {definition}"
            )
        except Exception:
            pass  # already present, or MongoDB has no ALTER TABLE

    # Gift links are bought or created by the owner without naming a server.
    # The recipient picks a server they are in when they open the link.
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS premium_gifts (
            gift_id         TEXT PRIMARY KEY,
            order_id        TEXT,
            payer_id        INTEGER,
            created_by      INTEGER,
            gifter_name     TEXT,
            created_by_name TEXT,
            label           TEXT,
            source          TEXT NOT NULL DEFAULT 'purchase',
            months          INTEGER NOT NULL DEFAULT 1,
            status          TEXT NOT NULL DEFAULT 'available',
            guild_id        INTEGER,
            guild_name      TEXT,
            claimed_by      INTEGER,
            claimed_by_name TEXT,
            claimed_at      TEXT,
            created_at      TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at      TEXT NOT NULL DEFAULT (datetime('now'))
        )
    """)

    # ── Guild ownership history ─────────────────────────────────────────────
    # A server owner must still be able to request deletion of their server's
    # data after Niko has been removed. The row keeps the owner recorded at the
    # moment the bot left, so ownership can be verified without the bot being
    # present. `removed_at` is cleared when the bot rejoins the server.
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS guild_ownership (
            guild_id        INTEGER PRIMARY KEY,
            owner_id        INTEGER NOT NULL,
            guild_name      TEXT,
            icon_url        TEXT,
            first_seen_at   REAL NOT NULL,
            last_checked_at REAL NOT NULL,
            removed_at      REAL
        )
    """)
    await bot.cxn.execute(
        "CREATE INDEX IF NOT EXISTS idx_guild_ownership_owner "
        "ON guild_ownership (owner_id, removed_at)"
    )

    # ── Data removal requests ───────────────────────────────────────────────
    # Submissions are reviewed before any deletion runs. Moderation and safety
    # records are never deleted by this queue; see utils/safety/data_removal.py.
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS data_removal_requests (
            request_id       TEXT PRIMARY KEY,
            user_id          INTEGER NOT NULL,
            scope            TEXT NOT NULL,
            guild_id         INTEGER,
            guild_name       TEXT,
            reason           TEXT NOT NULL DEFAULT '',
            status           TEXT NOT NULL DEFAULT 'pending',
            ownership_note   TEXT,
            created_at       REAL NOT NULL,
            updated_at       REAL NOT NULL,
            reviewed_by      INTEGER,
            reviewed_at      REAL,
            review_note      TEXT,
            completed_at     REAL,
            result           TEXT
        )
    """)
    await bot.cxn.execute(
        "CREATE INDEX IF NOT EXISTS idx_data_removal_user "
        "ON data_removal_requests (user_id, created_at)"
    )
    await bot.cxn.execute(
        "CREATE INDEX IF NOT EXISTS idx_data_removal_status "
        "ON data_removal_requests (status, created_at)"
    )

    # ── Staff mailbox ──────────────────────────────────────────────────────
    # Both directions of Niko's own-domain staff email live in one table: a
    # delivery is written by the provider webhook, a reply by the staff page.
    # Access is by mailbox (``owner``/``admin``), never by staff member, so the
    # owner and Head Admins read the addresses their roles allow.
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS staff_emails (
            message_id        TEXT PRIMARY KEY,
            mailbox           TEXT NOT NULL,
            direction         TEXT NOT NULL,
            sender_address    TEXT NOT NULL,
            sender_name       TEXT,
            recipient_address TEXT NOT NULL,
            subject           TEXT NOT NULL DEFAULT '',
            body              TEXT NOT NULL DEFAULT '',
            provider_id       TEXT,
            staff_user_id     INTEGER,
            read_at           REAL,
            created_at        REAL NOT NULL,
            html              TEXT,
            quoted            TEXT
        )
    """)
    await bot.cxn.execute(
        "CREATE INDEX IF NOT EXISTS idx_staff_emails_mailbox "
        "ON staff_emails (mailbox, created_at)"
    )
    # What the provider reported about a sent mail. `status` walks forward from
    # accepted to delivered to opened (a bounce outranks all of it), and the open
    # counters are the read receipt: Mailgun is the only one who sees that.
    # `thread_id` groups a mail with the answers it gets, so one conversation
    # shows as one thread instead of as unrelated messages with similar
    # subjects.
    for col_name, col_def in [
        ("status", "TEXT"),
        ("delivered_at", "REAL"),
        ("opened_at", "REAL"),
        ("opened_count", "INTEGER NOT NULL DEFAULT 0"),
        ("last_event_at", "REAL"),
        ("thread_id", "TEXT"),
        # Names and sizes of files sent with a mail; the bytes themselves are
        # handed to the provider and never stored here.
        ("attachments", "TEXT"),
        # The body as markup, so the mailbox shows what the recipient's client
        # shows — formatting, tables, images, and the sender's signature — and
        # the quoted history a reply carries, kept but folded out of the way.
        ("html", "TEXT"),
        ("quoted", "TEXT"),
        # The unguessable id behind the "report this message" link in the footer
        # of a sent mail. Null for a delivery: only mail we sent can be reported.
        ("report_token", "TEXT"),
    ]:
        try:
            await bot.cxn.execute(f"ALTER TABLE staff_emails ADD COLUMN {col_name} {col_def}")
        except Exception:
            pass  # column already exists; MongoDB is schema-less
    await bot.cxn.execute(
        "CREATE INDEX IF NOT EXISTS idx_staff_emails_thread ON staff_emails (thread_id, created_at)"
    )
    await bot.cxn.execute(
        "CREATE INDEX IF NOT EXISTS idx_staff_emails_report ON staff_emails (report_token)"
    )

    # A recipient's complaint about one mail, filed from the link in its footer.
    # `include_thread` records their own choice: the message alone, or the whole
    # conversation it belongs to, because that is the context they agreed to
    # share. The owner answers from the review queue and the answer is sent to
    # the address the mail itself went to.
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS staff_email_reports (
            report_id        TEXT PRIMARY KEY,
            token            TEXT NOT NULL DEFAULT '',
            message_id       TEXT NOT NULL,
            mailbox          TEXT NOT NULL DEFAULT '',
            reason           TEXT NOT NULL DEFAULT '',
            details          TEXT NOT NULL DEFAULT '',
            include_thread   INTEGER NOT NULL DEFAULT 0,
            reporter_address TEXT NOT NULL DEFAULT '',
            created_at       REAL NOT NULL,
            status           TEXT NOT NULL DEFAULT 'open',
            response         TEXT,
            responded_at     REAL,
            responded_by     TEXT
        )
    """)
    await bot.cxn.execute(
        "CREATE INDEX IF NOT EXISTS idx_staff_email_reports_message "
        "ON staff_email_reports (message_id, created_at)"
    )

    # The bytes of files received with a mail, one row per attachment. The
    # message row keeps only names and sizes; this table keeps the file itself
    # so a signed-in staff member can open or save it from the mailbox page.
    # The bytes are base64 text, like broadcast images, so both database
    # backends store the same row.
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS staff_email_attachments (
            attachment_id TEXT PRIMARY KEY,
            message_id    TEXT NOT NULL,
            position      INTEGER NOT NULL DEFAULT 0,
            name          TEXT NOT NULL,
            content_type  TEXT NOT NULL DEFAULT 'application/octet-stream',
            size          INTEGER NOT NULL DEFAULT 0,
            data          TEXT NOT NULL,
            created_at    REAL NOT NULL
        )
    """)
    await bot.cxn.execute(
        "CREATE INDEX IF NOT EXISTS idx_staff_email_attachments_message "
        "ON staff_email_attachments (message_id, position)"
    )

    # One row per webhook event. The provider's event id is the key because it
    # re-sends anything it could not hand over, and the message id links it to
    # the mail it describes. A provider configured account-wide also reports on
    # other domains, so events that are neither ours nor addressed to us are
    # simply never written here.
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS staff_email_events (
            event_id    TEXT PRIMARY KEY,
            message_id  TEXT,
            mailbox     TEXT,
            event       TEXT NOT NULL DEFAULT '',
            recipient   TEXT NOT NULL DEFAULT '',
            reason      TEXT NOT NULL DEFAULT '',
            severity    TEXT NOT NULL DEFAULT '',
            occurred_at REAL NOT NULL
        )
    """)
    await bot.cxn.execute(
        "CREATE INDEX IF NOT EXISTS idx_staff_email_events_message "
        "ON staff_email_events (message_id, occurred_at)"
    )
    # The provider's own words for why a delivery failed (a bounce message from
    # the receiving server), shown in full in the reader's status panel.
    try:
        await bot.cxn.execute("ALTER TABLE staff_email_events ADD COLUMN detail TEXT")
    except Exception:
        pass  # column already exists; MongoDB is schema-less

    # The address book: the shared mailboxes live in code, but every staff
    # member's private address is a row here because it outlives their role. A
    # suspended or departed member's address still answers (pointing at
    # support), and a renamed member's old address points at the new one for a
    # month, so the row keeps the state and the pointer rather than vanishing.
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS staff_email_addresses (
            local            TEXT PRIMARY KEY,
            user_id          INTEGER NOT NULL,
            address          TEXT NOT NULL,
            display_name     TEXT,
            discord_username TEXT,
            status           TEXT NOT NULL DEFAULT 'active',
            redirect_to      TEXT,
            created_at       REAL NOT NULL,
            retired_at       REAL
        )
    """)
    await bot.cxn.execute(
        "CREATE INDEX IF NOT EXISTS idx_staff_email_addresses_user "
        "ON staff_email_addresses (user_id, status)"
    )

    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS guild_profiles (
            guild_id       INTEGER PRIMARY KEY,
            display_name   TEXT,
            bio            TEXT,
            name_font_id   INTEGER,
            name_effect_id INTEGER,
            name_colors    TEXT,
            updated_at     TEXT NOT NULL DEFAULT (datetime('now'))
        )
    """)
    for column, definition in (
        ("name_font_id", "INTEGER"),
        ("name_effect_id", "INTEGER"),
        ("name_colors", "TEXT"),
    ):
        try:
            await bot.cxn.execute(f"ALTER TABLE guild_profiles ADD COLUMN {column} {definition}")
        except Exception:
            # Existing installations already have the column.
            pass

    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS triggers (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id   INTEGER NOT NULL,
            trigger    TEXT    NOT NULL,
            response   TEXT    NOT NULL,
            match_type TEXT    NOT NULL DEFAULT 'contains',
            enabled    INTEGER NOT NULL DEFAULT 1,
            created_at TEXT    NOT NULL DEFAULT (datetime('now'))
        )
    """)

    # Economy tables
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS economy_users (
            user_id          INTEGER PRIMARY KEY,
            balance          INTEGER DEFAULT 100,
            bank             INTEGER DEFAULT 0,
            net_worth        INTEGER DEFAULT 100,
            leaderboard_private INTEGER NOT NULL DEFAULT 0,
            total_earned     INTEGER DEFAULT 100,
            total_spent      INTEGER DEFAULT 0,
            xp               INTEGER DEFAULT 0,
            level            INTEGER DEFAULT 0,
            job              TEXT    DEFAULT 'barista',
            times_worked     INTEGER DEFAULT 0,
            bank_tier        INTEGER DEFAULT 0,
            last_interest    INTEGER DEFAULT 0,
            last_interest_day TEXT,
            daily_streak     INTEGER DEFAULT 0,
            last_daily       INTEGER DEFAULT 0,
            last_work        INTEGER DEFAULT 0,
            last_crime       INTEGER DEFAULT 0,
            last_rob         INTEGER DEFAULT 0,
            last_heist       INTEGER DEFAULT 0,
            last_slots       INTEGER DEFAULT 0,
            last_blackjack   INTEGER DEFAULT 0,
            last_roulette    INTEGER DEFAULT 0,
            last_casino      INTEGER DEFAULT 0,
            last_gamble      INTEGER DEFAULT 0,
            last_bet         INTEGER DEFAULT 0,
            last_race        INTEGER DEFAULT 0,
            last_fight       INTEGER DEFAULT 0,
            last_duel        INTEGER DEFAULT 0,
            inventory        TEXT    DEFAULT '{}',
            effects          TEXT    DEFAULT '{}',
            lottery_tickets  INTEGER DEFAULT 0,
            lottery_tickets_bought INTEGER DEFAULT 0,
            lottery_wins     INTEGER DEFAULT 0,
            transactions     TEXT    DEFAULT '[]',
            achievements     TEXT    DEFAULT '[]',
            season_progress  TEXT    DEFAULT '{}',
            votes            INTEGER DEFAULT 0,
            vote_streak      INTEGER DEFAULT 0,
            best_vote_streak INTEGER DEFAULT 0,
            last_vote        INTEGER DEFAULT 0,
            referral_count   INTEGER DEFAULT 0
        )
    """)

    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS economy_lottery (
            id          INTEGER PRIMARY KEY DEFAULT 1,
            pot         INTEGER DEFAULT 1000,
            next_draw   INTEGER DEFAULT 0,
            last_winner INTEGER,
            last_pot    INTEGER DEFAULT 0
        )
    """)

    # ── Per-server custom economy (Niko Premium) ───────────────────────────
    # The settings and every member's progress live apart from the global
    # economy tables. A lapsed subscription pauses the custom economy but keeps
    # these rows, so renewing restores the server's currency and balances.
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS guild_economy_config (
            guild_id         INTEGER PRIMARY KEY,
            enabled          INTEGER NOT NULL DEFAULT 0,
            currency_name    TEXT    NOT NULL DEFAULT 'Coins',
            currency_symbol  TEXT    NOT NULL DEFAULT '🪙',
            starting_balance INTEGER NOT NULL DEFAULT 100,
            card_accent      TEXT    NOT NULL DEFAULT '#c8a882',
            lottery_channel_id INTEGER,
            updated_at       TEXT
        )
    """)
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS guild_economy_users (
            guild_id         INTEGER NOT NULL,
            user_id          INTEGER NOT NULL,
            balance          INTEGER DEFAULT 100,
            bank             INTEGER DEFAULT 0,
            net_worth        INTEGER DEFAULT 100,
            leaderboard_private INTEGER NOT NULL DEFAULT 0,
            total_earned     INTEGER DEFAULT 100,
            total_spent      INTEGER DEFAULT 0,
            xp               INTEGER DEFAULT 0,
            level            INTEGER DEFAULT 0,
            job              TEXT    DEFAULT 'barista',
            times_worked     INTEGER DEFAULT 0,
            bank_tier        INTEGER DEFAULT 0,
            last_interest    INTEGER DEFAULT 0,
            last_interest_day TEXT,
            daily_streak     INTEGER DEFAULT 0,
            last_daily       INTEGER DEFAULT 0,
            last_work        INTEGER DEFAULT 0,
            last_crime       INTEGER DEFAULT 0,
            last_rob         INTEGER DEFAULT 0,
            last_heist       INTEGER DEFAULT 0,
            last_slots       INTEGER DEFAULT 0,
            last_blackjack   INTEGER DEFAULT 0,
            last_roulette    INTEGER DEFAULT 0,
            last_casino      INTEGER DEFAULT 0,
            last_gamble      INTEGER DEFAULT 0,
            last_bet         INTEGER DEFAULT 0,
            last_race        INTEGER DEFAULT 0,
            last_fight       INTEGER DEFAULT 0,
            last_duel        INTEGER DEFAULT 0,
            inventory        TEXT    DEFAULT '{}',
            effects          TEXT    DEFAULT '{}',
            lottery_tickets  INTEGER DEFAULT 0,
            lottery_tickets_bought INTEGER DEFAULT 0,
            lottery_wins     INTEGER DEFAULT 0,
            transactions     TEXT    DEFAULT '[]',
            achievements     TEXT    DEFAULT '[]',
            season_progress  TEXT    DEFAULT '{}',
            votes            INTEGER DEFAULT 0,
            vote_streak      INTEGER DEFAULT 0,
            best_vote_streak INTEGER DEFAULT 0,
            last_vote        INTEGER DEFAULT 0,
            referral_count   INTEGER DEFAULT 0,
            PRIMARY KEY (guild_id, user_id)
        )
    """)
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS guild_economy_lottery (
            guild_id    INTEGER PRIMARY KEY,
            pot         INTEGER DEFAULT 1000,
            next_draw   INTEGER DEFAULT 0,
            last_winner INTEGER,
            last_pot    INTEGER DEFAULT 0
        )
    """)

    # ── Server backups (Niko Premium; restore is always allowed) ────────────
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS guild_backups (
            backup_id  TEXT PRIMARY KEY,
            guild_id   INTEGER NOT NULL,
            owner_id   INTEGER NOT NULL,
            guild_name TEXT NOT NULL DEFAULT '',
            label      TEXT NOT NULL DEFAULT '',
            summary    TEXT NOT NULL DEFAULT '{}',
            snapshot   TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now'))
        )
    """)

    # Insert default lottery state if not exists
    lottery = bot.cxn.documents("economy_lottery")
    if await lottery.read_one({"id": 1}) is None:
        await lottery.write({
            "id": 1,
            "pot": 1000,
            "next_draw": int(time.time()) + 604800,  # 7 days from now
            "last_winner": None,
            "last_pot": 0,
        })

    # Existing SQLite installations need the privacy preference column too.
    try:
        await bot.cxn.execute(
            "ALTER TABLE economy_users ADD COLUMN leaderboard_private INTEGER NOT NULL DEFAULT 0"
        )
    except Exception:
        pass  # column already exists; MongoDB is schema-less

    # …the per-season baselines behind the seasonal badges (a badge may only be
    # advanced inside its own event window), and the top.gg voting counters
    # added by the vote reward system.
    try:
        await bot.cxn.execute(
            "ALTER TABLE economy_users ADD COLUMN season_progress TEXT DEFAULT '{}'"
        )
    except Exception:
        pass  # column already exists; MongoDB is schema-less

    for vote_column in ("votes", "vote_streak", "best_vote_streak", "last_vote"):
        try:
            await bot.cxn.execute(
                f"ALTER TABLE economy_users ADD COLUMN {vote_column} INTEGER DEFAULT 0"
            )
        except Exception:
            pass  # column already exists; MongoDB is schema-less

    # Lifetime lottery counters back the lottery badges. They are separate from
    # ``lottery_tickets``, which every draw resets to zero.
    for lottery_column in ("lottery_tickets_bought", "lottery_wins"):
        try:
            await bot.cxn.execute(
                f"ALTER TABLE economy_users ADD COLUMN {lottery_column} INTEGER DEFAULT 0"
            )
        except Exception:
            pass  # column already exists; MongoDB is schema-less

    # Referrals are verified by adding the member through their own Discord
    # account, so there is no invite to store: this is the ledger of who arrived
    # through whose link, one row per member, ever.
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS support_referral_joins (
            member_id   INTEGER PRIMARY KEY,
            referrer_id INTEGER NOT NULL,
            joined_at   INTEGER DEFAULT 0,
            reward      INTEGER DEFAULT 0
        )
    """)

    await bot.cxn.execute(
        "CREATE INDEX IF NOT EXISTS idx_support_referral_joins_referrer "
        "ON support_referral_joins (referrer_id)"
    )

    try:
        await bot.cxn.execute(
            "ALTER TABLE economy_users ADD COLUMN referral_count INTEGER DEFAULT 0"
        )
    except Exception:
        pass  # column already exists; MongoDB is schema-less

    # Migrate economy data from JSON files to database
    await _migrate_economy_data(bot)

    # ── New tables: onboarding, logging config, moderation config ──────────
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS onboarding (
            guild_id INTEGER PRIMARY KEY,
            data     TEXT
        )
    """)
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS logging_config (
            guild_id INTEGER PRIMARY KEY,
            data     TEXT
        )
    """)
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS logging_webhooks (
            guild_id   INTEGER NOT NULL,
            channel_id INTEGER NOT NULL,
            webhook_id INTEGER NOT NULL,
            token      TEXT NOT NULL,
            PRIMARY KEY (guild_id, channel_id)
        )
    """)
    # A log entry's restore/revert buttons carry only a snapshot id; the state
    # they need (a role's permissions, a channel's overwrites) lives here, so a
    # button keeps working after a restart.
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS logging_snapshots (
            snapshot_id TEXT PRIMARY KEY,
            guild_id    INTEGER NOT NULL,
            kind        TEXT NOT NULL,
            payload     TEXT NOT NULL,
            created_at  TEXT NOT NULL
        )
    """)
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS moderation_config (
            guild_id INTEGER PRIMARY KEY,
            data     TEXT
        )
    """)
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS mrbeast_scams (
            image_hash    TEXT PRIMARY KEY,
            hash_bits     TEXT NOT NULL,
            preview_url   TEXT,
            source_url    TEXT,
            confirmed_by  TEXT NOT NULL,
            confirmed_at  TEXT NOT NULL DEFAULT (datetime('now')),
            times_deleted INTEGER NOT NULL DEFAULT 0,
            false_positives INTEGER NOT NULL DEFAULT 0
        )
    """)
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS mrbeast_scam_reports (
            report_id    TEXT PRIMARY KEY,
            message_id   INTEGER NOT NULL,
            guild_id     INTEGER NOT NULL,
            channel_id   INTEGER NOT NULL,
            reporter_id  INTEGER NOT NULL,
            author_id    INTEGER NOT NULL,
              content     TEXT NOT NULL DEFAULT '',
            attachments  TEXT NOT NULL DEFAULT '[]',
            image_hash   TEXT,
            status       TEXT NOT NULL DEFAULT 'pending',
            review_message_id INTEGER,
            created_at   TEXT NOT NULL DEFAULT (datetime('now')),
            resolved_by  TEXT,
            resolved_at  TEXT
        )
    """)

    # Migrate legacy modlog / moderation JSON stores into the database
    await _migrate_logging_config(bot)
    await _migrate_moderation_config(bot)

    await _migrate_suggestions_data(bot)

    # Migrate legacy onboarding JSON files (data/onboarding/*.json)
    from utils.onboarding.config import migrate_json_files
    try:
        await migrate_json_files(bot)
    except Exception as e:
        logging.warning("DB", f"Onboarding JSON migration failed: {e}")

    # ── Ticket tables ────────────────────────────────────────────────────────
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS ticket_config (
            guild_id          INTEGER PRIMARY KEY,
            panel_title       TEXT,
            panel_description TEXT,
            panel_color       INTEGER,
            panel_image       TEXT,
            panel_categories  TEXT DEFAULT '[]',
            panel_channel_id  INTEGER,
            panel_message_id  INTEGER,
            support_roles     TEXT DEFAULT '[]',
            open_tickets      TEXT DEFAULT '[]',
            auto_transcript   INTEGER DEFAULT 0
        )
    """)
    # Auto transcripts arrived after the table shipped, so an existing SQLite
    # table needs the column; MongoDB is schema-less and the ALTER is skipped.
    try:
        await bot.cxn.execute(
            "ALTER TABLE ticket_config ADD COLUMN auto_transcript INTEGER DEFAULT 0"
        )
    except Exception:
        pass  # column already exists

    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS transcripts (
            transcript_id  TEXT PRIMARY KEY,
            guild_id       INTEGER NOT NULL,
            channel_id     INTEGER NOT NULL,
            channel_name   TEXT NOT NULL,
            opener_id      INTEGER NOT NULL,
            category       TEXT NOT NULL DEFAULT 'General',
            claimed_by     INTEGER,
            message_count  INTEGER DEFAULT 0,
            messages       TEXT DEFAULT '[]',
            created_at     TEXT NOT NULL DEFAULT (datetime('now'))
        )
    """)

    # Migrate legacy ticket JSON files to database
    await _migrate_ticket_data(bot)

    # ── Sticky messages table ──────────────────────────────────────────────
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS sticky_messages (
            channel_id  INTEGER PRIMARY KEY,
            guild_id    INTEGER NOT NULL,
            content     TEXT NOT NULL,
            color       INTEGER DEFAULT 5865922,
            message_id  INTEGER,
            created_by  INTEGER,
            created_at  TEXT NOT NULL DEFAULT (datetime('now'))
        )
    """)
    await _migrate_sticky_data(bot)

    # ── AFK users table ────────────────────────────────────────────────
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS afk_users (
            user_id INTEGER PRIMARY KEY,
            reason  TEXT NOT NULL DEFAULT 'No reason provided.',
            since   TEXT NOT NULL
        )
    """)

    # ── Warns table ────────────────────────────────────────────────────
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS warns (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id    INTEGER NOT NULL,
            user_id     INTEGER NOT NULL,
            moderator_id INTEGER NOT NULL,
            reason      TEXT NOT NULL DEFAULT '',
            created_at  TEXT NOT NULL DEFAULT (datetime('now')),
            source_bot_id INTEGER
        )
    """)
    # The bot whose reviewed application wrote a case through the developer API.
    # NULL means a moderator used /warn. The panel shows the source so a server
    # running several bots can tell which one recorded an infraction. SQLite
    # needs the column added to an existing table; MongoDB is schema-less, so
    # the failed ALTER is expected there and absent fields read as NULL.
    try:
        await bot.cxn.execute("ALTER TABLE warns ADD COLUMN source_bot_id INTEGER")
    except Exception:
        pass
    await _migrate_warns_data(bot)

    # ── Echoed messages and their reports ──────────────────────────────
    # Echo content is stored because the message itself is gone after a
    # moderator acts on a report. ``echo_id`` is the opaque id in the button;
    # the Discord message id is kept separately for deletion and jump links.
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS echo_messages (
            echo_id     TEXT PRIMARY KEY,
            message_id  INTEGER NOT NULL UNIQUE,
            guild_id    INTEGER NOT NULL,
            channel_id  INTEGER NOT NULL,
            author_id   INTEGER NOT NULL,
            content     TEXT NOT NULL,
            truncated   INTEGER NOT NULL DEFAULT 0,
            created_at  REAL NOT NULL,
            removed_at  REAL
        )
    """)
    await bot.cxn.execute("CREATE INDEX IF NOT EXISTS idx_echo_messages_author ON echo_messages (author_id, created_at)")
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS echo_reports (
            report_id   TEXT PRIMARY KEY,
            echo_id     TEXT NOT NULL,
            reporter_id INTEGER NOT NULL,
            reason      TEXT,
            status      TEXT NOT NULL DEFAULT 'pending',
            created_at  REAL NOT NULL,
            reviewed_by INTEGER,
            reviewed_at REAL
        )
    """)
    await bot.cxn.execute("CREATE INDEX IF NOT EXISTS idx_echo_reports_echo ON echo_reports (echo_id, status)")
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS echo_warnings (
            warning_id TEXT PRIMARY KEY,
            user_id    INTEGER NOT NULL,
            report_id  TEXT NOT NULL UNIQUE,
            reason     TEXT,
            created_at REAL NOT NULL
        )
    """)
    await bot.cxn.execute("CREATE INDEX IF NOT EXISTS idx_echo_warnings_user ON echo_warnings (user_id, created_at)")

    # ── Mutes table ────────────────────────────────────────────────────
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS mutes (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id    INTEGER NOT NULL,
            user_id     INTEGER NOT NULL,
            reason      TEXT,
            until       TEXT,
            created_at  TEXT NOT NULL DEFAULT (datetime('now'))
        )
    """)
    await _migrate_mutes_data(bot)

    # ── Birthday tables ────────────────────────────────────────────────
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS birthday_users (
            user_id     INTEGER PRIMARY KEY,
            birth_date  TEXT NOT NULL
        )
    """)
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS birthday_guilds (
            guild_id    INTEGER PRIMARY KEY,
            channel_id  INTEGER,
            role_id     INTEGER
        )
    """)
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS birthday_state (
            key         TEXT PRIMARY KEY,
            value       TEXT
        )
    """)
    await _migrate_birthday_data(bot)

    # ── Sync state table (slash-command sync fingerprint) ──────────────
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS sync_state (
            key         TEXT PRIMARY KEY,
            value       TEXT
        )
    """)

    # ── Owner-level panel display settings ─────────────────────────────
    # Read by the bot process when it redraws the support servers' panels and
    # written by the staff dashboard, which runs in the same process. Nothing
    # lives on disk, so the choice survives a restart on hosting without one.
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS panel_settings (
            key         TEXT PRIMARY KEY,
            value       TEXT
        )
    """)

    # ── Owner-chosen site appearance ─────────────────────────────────────
    # One row holds the seed colour, Material 3 scheme and mode the beta
    # interface paints with. It lives here for the same reason the panel flags
    # do: production has no persistent disk.
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS site_settings (
            key         TEXT PRIMARY KEY,
            value       TEXT
        )
    """)

    # ── Owner maintenance targets (cogs and single commands) ───────────
    # ``target`` is "cog:<extension>" or "command:<qualified name>". The rows
    # live here rather than in a JSON file because production has no persistent
    # disk: anything outside the database is gone after a restart.
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS maintenance_targets (
            target      TEXT PRIMARY KEY,
            reason      TEXT,
            since       REAL,
            added_by    TEXT,
            report_code TEXT
        )
    """)
    try:
        await bot.cxn.execute("ALTER TABLE maintenance_targets ADD COLUMN report_code TEXT")
    except Exception:
        pass  # The column already exists, or MongoDB has no ALTER TABLE.

    # ── Owner MCP key ──────────────────────────────────────────────────
    # One owner row, replaced on rotation. Only a salted PBKDF2 digest is
    # stored; the raw key is returned once to the staff page.
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS mcp_api_key (
            id              TEXT PRIMARY KEY,
            key_prefix      TEXT NOT NULL,
            key_hash        TEXT NOT NULL,
            salt            TEXT NOT NULL,
            iterations      INTEGER NOT NULL,
            created_at      TEXT NOT NULL,
            created_by      TEXT,
            created_by_name TEXT,
            last_used_at    TEXT
        )
    """)

    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS blacklist_users (
            id         INTEGER PRIMARY KEY,
            reason     TEXT,
            timestamp  REAL,
            added_by   INTEGER,
            expires_at REAL,
            status     TEXT NOT NULL DEFAULT 'active',
            appeal_id  TEXT
        )
    """)
    for statement in (
        "ALTER TABLE blacklist_users ADD COLUMN expires_at REAL",
        "ALTER TABLE blacklist_users ADD COLUMN status TEXT NOT NULL DEFAULT 'active'",
        "ALTER TABLE blacklist_users ADD COLUMN appeal_id TEXT",
        "ALTER TABLE blacklist_users ADD COLUMN appealable INTEGER NOT NULL DEFAULT 1",
    ):
        try:
            await bot.cxn.execute(statement)
        except Exception:
            pass  # Existing database already has the column.
    blacklist_users = bot.cxn.documents("blacklist_users")
    for document in await blacklist_users.read({"appealable": None}):
        await blacklist_users.update({"id": int(document["id"])}, {"$set": {"appealable": 1}})
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS blacklist_appeals (
            appeal_id TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL,
            guild_id INTEGER,
            username TEXT,
            appeal_text TEXT NOT NULL,
            blacklist_reason TEXT,
            blacklist_timestamp REAL,
            blacklist_added_by INTEGER,
            blacklist_expires_at REAL,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at REAL NOT NULL,
            reviewed_by INTEGER,
            reviewed_at REAL,
            staff_note TEXT
        )
    """)
    try:
        await bot.cxn.execute("ALTER TABLE blacklist_appeals ADD COLUMN guild_id INTEGER")
    except Exception:
        pass  # Existing database already has the column.
    await bot.cxn.execute("CREATE INDEX IF NOT EXISTS idx_blacklist_appeals_user ON blacklist_appeals (user_id, created_at)")
    await bot.cxn.execute("DROP INDEX IF EXISTS idx_blacklist_appeals_pending_user")
    await bot.cxn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_blacklist_appeals_pending_user ON blacklist_appeals (user_id) WHERE status = 'pending' AND guild_id IS NULL")
    await bot.cxn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_blacklist_appeals_pending_guild ON blacklist_appeals (guild_id) WHERE status = 'pending' AND guild_id IS NOT NULL")
    await bot.cxn.execute("CREATE INDEX IF NOT EXISTS idx_blacklist_appeals_status ON blacklist_appeals (status, created_at)")

    # A row written before the status column existed has no state at all; it
    # was an active blacklist, so that is what it becomes.
    for document in await bot.cxn.documents("blacklist_users").read({"status": None}):
        await bot.cxn.documents("blacklist_users").update(
            {"id": int(document["id"])}, {"$set": {"status": "active"}}
        )
    for document in await bot.cxn.documents("blacklist_users").read({"status": ""}):
        await bot.cxn.documents("blacklist_users").update(
            {"id": int(document["id"])}, {"$set": {"status": "active"}}
        )

    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS abuse_strikes (
            user_id      INTEGER PRIMARY KEY,
            strikes      INTEGER NOT NULL DEFAULT 0,
            updated_at   REAL NOT NULL
        )
    """)

    try:
        await bot.cxn.documents("blacklist_users").delete(
            {"expires_at": {"$lte": time.time()}}, many=True
        )
    except Exception as e:
        logging.warning("DB", f"Could not clean expired temporary blacklists: {e}")


    # ── Roleplay actions (persistent "do it back" buttons) ──────────────
    # One row per roleplay message that carries a back-button. Row state is
    # resolved by message_id when the button is pressed, so buttons on messages
    # sent before a restart keep working (handled via the on_interaction
    # listener in cogs.fun.roleplay).
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS roleplay_actions (
            message_id INTEGER PRIMARY KEY,
            guild_id   INTEGER,
            channel_id INTEGER NOT NULL,
            action     TEXT    NOT NULL,
            actor_id   INTEGER NOT NULL,
            target_id  INTEGER NOT NULL,
            gif        TEXT    NOT NULL,
            title      TEXT    NOT NULL,
            desc       TEXT    NOT NULL,
            footer     TEXT,
            used       INTEGER NOT NULL DEFAULT 0
        )
    """)
    # ── Roleplay blocks (per-user "don't let X roleplay on me" list) ──────
    # One row per (blocker, blocked) pair. A roleplay action from ``blocked``
    # aimed at ``blocker`` is refused while a row exists; ``rpunblock``
    # removes it.
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS roleplay_blocks (
            blocker_id  INTEGER NOT NULL,
            blocked_id  INTEGER NOT NULL,
            created_at  TEXT NOT NULL DEFAULT (datetime('now')),
            PRIMARY KEY (blocker_id, blocked_id)
        )
    """)
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS blacklist_guilds (
            id         INTEGER PRIMARY KEY,
            reason     TEXT,
            timestamp  REAL,
            added_by   INTEGER,
            status     TEXT NOT NULL DEFAULT 'active',
            appeal_id  TEXT
        )
    """)
    for statement in (
        "ALTER TABLE blacklist_guilds ADD COLUMN status TEXT NOT NULL DEFAULT 'active'",
        "ALTER TABLE blacklist_guilds ADD COLUMN appeal_id TEXT",
    ):
        try:
            await bot.cxn.execute(statement)
        except Exception:
            pass
        guild_blacklist = bot.cxn.documents("blacklist_guilds")
    for legacy in (
        await guild_blacklist.read({"status": None})
        + await guild_blacklist.read({"status": ""})
    ):
        await guild_blacklist.update(
            {"id": int(legacy["id"])}, {"$set": {"status": "active"}}
        )
    # What a blacklisted server had switched on, so an approved appeal can put
    # it back exactly as it was (see utils/guild_lockdown.py).
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS guild_feature_locks (
            guild_id       INTEGER NOT NULL,
            feature        TEXT NOT NULL,
            previous_state TEXT,
            note           TEXT,
            locked_at      TEXT,
            PRIMARY KEY (guild_id, feature)
        )
    """)
    for statement in (
        "ALTER TABLE polls ADD COLUMN locked INTEGER DEFAULT 0",
        "ALTER TABLE giveaways ADD COLUMN locked INTEGER DEFAULT 0",
    ):
        try:
            await bot.cxn.execute(statement)
        except Exception:
            pass
    await _migrate_blacklist_data(bot)

    # ── Persistent status panels (owner-owned, auto-refreshing) ──────────────────
    # One row per channel where the owner posted a realtime status panel. The
    # async refresh loop edits these messages in place every STATUS_PANEL_INTERVAL.
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS persistent_status_panels (
            channel_id   INTEGER NOT NULL,
            guild_id     INTEGER NOT NULL,
            message_id   INTEGER NOT NULL,
            last_error   TEXT,
            proxied_endpoint TEXT,
            created_at   TEXT NOT NULL DEFAULT (datetime('now')),
            PRIMARY KEY (channel_id, guild_id)
        )
    """)
    # ── Persistent rules panels (owner-owned, button-driven) ───────────────
    # One row per channel where the owner posted the interactive rules panel.
    # Panels are not auto-refreshed; the row only lets a re-run replace the
    # old message instead of stacking duplicates.
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS persistent_rules_panels (
            channel_id   INTEGER NOT NULL,
            guild_id     INTEGER NOT NULL,
            message_id   INTEGER NOT NULL,
            created_at   TEXT NOT NULL DEFAULT (datetime('now')),
            PRIMARY KEY (channel_id, guild_id)
        )
    """)
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS server_activity (
            activity_id TEXT PRIMARY KEY,
            guild_id INTEGER NOT NULL,
            activity_date TEXT NOT NULL,
            messages INTEGER NOT NULL DEFAULT 0,
            joins INTEGER NOT NULL DEFAULT 0,
            leaves INTEGER NOT NULL DEFAULT 0,
            UNIQUE (guild_id, activity_date)
        )
    """)
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS starboard_config (
            guild_id         INTEGER PRIMARY KEY,
            channel_id       INTEGER,
            threshold        INTEGER NOT NULL DEFAULT 3,
            emoji            TEXT NOT NULL DEFAULT '⭐',
            ignored_channels TEXT NOT NULL DEFAULT '[]'
        )
    """)
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS starboard_messages (
            guild_id             INTEGER NOT NULL,
            message_id           INTEGER NOT NULL,
            starboard_message_id INTEGER NOT NULL,
            PRIMARY KEY (guild_id, message_id)
        )
    """)
    await _migrate_starboard_data(bot)

    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS booster_config (
            guild_id INTEGER PRIMARY KEY,
            notifications_enabled INTEGER NOT NULL DEFAULT 0,
            roles_enabled INTEGER NOT NULL DEFAULT 0,
            channel_id INTEGER,
            boost_message TEXT NOT NULL DEFAULT 'Thank you {user} for boosting {server}! We now have {boost_count} boosts.',
            unboost_message TEXT NOT NULL DEFAULT '{user} is no longer boosting {server}. We now have {boost_count} boosts.'
        )
    """)
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS booster_roles (
            guild_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            role_id INTEGER NOT NULL,
            PRIMARY KEY (guild_id, user_id)
        )
    """)

    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS uwulock_config (
            guild_id   INTEGER NOT NULL,
            channel_id INTEGER NOT NULL,
            user_id    INTEGER NOT NULL,
            webhook_url TEXT NOT NULL,
            PRIMARY KEY (guild_id, channel_id, user_id)
        )
    """)
    await bot.cxn.execute("""
        CREATE TABLE IF NOT EXISTS uwulock_messages (
            message_id           INTEGER PRIMARY KEY,
            guild_id             INTEGER NOT NULL,
            channel_id           INTEGER NOT NULL,
            original_message_id  INTEGER NOT NULL,
            author_id            INTEGER NOT NULL,
            author_name          TEXT NOT NULL,
            author_avatar_url    TEXT,
            original_created_at  REAL NOT NULL
        )
    """)
    await _migrate_uwulock_data(bot)

    logging.success("DB", "Database tables verified")


async def _migrate_starboard_data(bot):
    """Move legacy starboard settings and post IDs into the primary database."""
    import json

    path = "data/starboard.json"
    if not os.path.exists(path):
        return

    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            raise ValueError("starboard.json must contain an object")

        migrated_configs = 0
        config_store = bot.cxn.documents("starboard_config")
        known_configs = {doc.get("guild_id") for doc in await config_store.read()}
        for raw_guild_id, config in (data.get("guilds", {}) or {}).items():
            try:
                guild_id = int(raw_guild_id)
            except (TypeError, ValueError):
                continue
            if not isinstance(config, dict):
                continue
            ignored = []
            for channel_id in config.get("ignored_channels", []):
                try:
                    ignored.append(int(channel_id))
                except (TypeError, ValueError):
                    continue
            try:
                threshold = max(1, min(50, int(config.get("threshold", 3))))
            except (TypeError, ValueError):
                threshold = 3
            try:
                channel_id = int(config["channel_id"]) if config.get("channel_id") else None
            except (TypeError, ValueError):
                channel_id = None
            # A guild that already has settings keeps them, as INSERT OR IGNORE did.
            if guild_id in known_configs:
                continue
            await config_store.write({
                "guild_id": guild_id,
                "channel_id": channel_id,
                "threshold": threshold,
                "emoji": str(config.get("emoji") or "⭐"),
                "ignored_channels": ignored,
            })
            known_configs.add(guild_id)
            migrated_configs += 1

        migrated_posts = 0
        post_store = bot.cxn.documents("starboard_messages")
        known_posts = {
            (doc.get("guild_id"), doc.get("message_id"))
            for doc in await post_store.read()
        }
        for raw_guild_id, posts in (data.get("starred", {}) or {}).items():
            try:
                guild_id = int(raw_guild_id)
            except (TypeError, ValueError):
                continue
            if not isinstance(posts, dict):
                continue
            for raw_message_id, raw_starboard_id in posts.items():
                try:
                    message_id = int(raw_message_id)
                    starboard_message_id = int(raw_starboard_id)
                except (TypeError, ValueError):
                    continue
                # A pair that already has a post keeps it, as INSERT OR IGNORE did.
                if (guild_id, message_id) in known_posts:
                    continue
                await post_store.write({
                    "guild_id": guild_id,
                    "message_id": message_id,
                    "starboard_message_id": starboard_message_id,
                })
                known_posts.add((guild_id, message_id))
                migrated_posts += 1

        backup_path = path + ".migrated"
        if not os.path.exists(backup_path):
            os.rename(path, backup_path)
        logging.success(
            "DB",
            f"Migrated {migrated_configs} starboard configs and {migrated_posts} post mappings",
        )
    except Exception as e:
        logging.warning("DB", f"Could not migrate starboard.json: {e}")


async def _migrate_uwulock_data(bot):
    """Import legacy UwU lock webhook settings into the primary database."""
    import json

    path = "data/uwulock.json"
    if not os.path.exists(path):
        return

    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        migrated = 0
        if isinstance(data, dict):
            for guild_id, channels in data.items():
                try:
                    guild_id = int(guild_id)
                except (TypeError, ValueError):
                    continue
                if not isinstance(channels, dict):
                    continue
                for channel_id, users in channels.items():
                    try:
                        channel_id = int(channel_id)
                    except (TypeError, ValueError):
                        continue
                    if not isinstance(users, dict):
                        continue
                    for user_id, entry in users.items():
                        try:
                            user_id = int(user_id)
                        except (TypeError, ValueError):
                            continue
                        webhook_url = entry.get("webhook") if isinstance(entry, dict) else None
                        if not webhook_url:
                            continue
                        lock_store = bot.cxn.documents("uwulock_config")
                        if await lock_store.read_one({
                            "guild_id": guild_id,
                            "channel_id": channel_id,
                            "user_id": user_id,
                        }) is None:
                            await lock_store.write({
                                "guild_id": guild_id,
                                "channel_id": channel_id,
                                "user_id": user_id,
                                "webhook_url": webhook_url,
                            })
                        migrated += 1

        backup_path = path + ".migrated"
        if not os.path.exists(backup_path):
            os.rename(path, backup_path)
        logging.success("DB", f"Migrated {migrated} UwU lock settings into the main database")
    except Exception as e:
        logging.warning("DB", f"Could not migrate uwulock.json: {e}")


async def _backfill_youtube_history(bot):
    """Seed the seen-video ledger from each channel's last known video.

    The old SQL did this with INSERT ... SELECT; the document store has no such
    statement, so the rows are read and only the missing pairs are written.
    """
    history = bot.cxn.documents("youtube_history")
    known = {
        (document.get("channel_id"), document.get("video_id"))
        for document in await history.read()
    }
    rows = await bot.cxn.documents("youtube").read(
        projection={"channel_id": 1, "last_video": 1}
    )
    for row in rows:
        last_video = row.get("last_video")
        if last_video is None:
            continue
        key = (row.get("channel_id"), last_video)
        if key in known:
            continue
        await history.write({"channel_id": row.get("channel_id"), "video_id": last_video})
        known.add(key)


async def _migrate_prefix_config(bot):
    """Import custom guild prefixes and keep a backup of the old JSON file."""
    import json

    path = "data/prefixes.json"
    if not os.path.exists(path):
        return

    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            raise ValueError("prefixes.json must contain a guild-to-prefixes object")

        migrated = 0
        for raw_guild_id, raw_prefixes in data.items():
            try:
                guild_id = int(raw_guild_id)
            except (TypeError, ValueError):
                continue
            if not isinstance(raw_prefixes, list) or not all(
                isinstance(prefix, str) for prefix in raw_prefixes
            ):
                continue
            documents = bot.cxn.documents("prefix_config")
            # INSERT OR IGNORE: a guild the bot has already stored keeps its
            # configured prefixes.
            if await documents.read_one({"guild_id": guild_id}) is None:
                await documents.write({"guild_id": guild_id, "prefixes": raw_prefixes})
            migrated += 1

        backup_path = path + ".migrated"
        if not os.path.exists(backup_path):
            os.rename(path, backup_path)
        logging.success("DB", f"Migrated {migrated} guild prefix configs from JSON to database")
    except Exception as e:
        logging.warning("DB", f"Could not migrate prefixes.json: {e}")


async def _migrate_premium_users(bot):
    """Import legacy premium grants into the primary database."""
    import json

    path = "data/premium_users.json"
    if not os.path.exists(path):
        return

    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict) or not isinstance(data.get("users", []), list):
            raise ValueError("premium_users.json has an invalid schema")

        user_ids = set()
        for raw_id in data.get("users", []):
            try:
                user_ids.add(int(raw_id))
            except (TypeError, ValueError):
                continue

        user_store = bot.cxn.documents("premium_users")
        known = {int(document["user_id"]) for document in await user_store.read()}
        for user_id in user_ids:
            if user_id in known:
                continue
            await user_store.write({"user_id": user_id})
            known.add(user_id)

        os.rename(path, path + ".migrated")
        logging.success("DB", f"Migrated {len(user_ids)} premium grants from JSON to database")
    except Exception as e:
        logging.warning("DB", f"Could not migrate premium_users.json: {e}")


async def _migrate_suggestions_data(bot):
    """Migrate the legacy suggestions JSON store into the main database."""
    import json

    path = "data/suggestions.json"
    if not os.path.exists(path):
        return
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        config_store = bot.cxn.documents("suggestion_config")
        known_guilds = {doc.get("guild_id") for doc in await config_store.read()}
        suggestion_store = bot.cxn.documents("suggestions")
        known_messages = {doc.get("message_id") for doc in await suggestion_store.read()}
        for gid_text, guild_data in (data.get("guilds", {}) if isinstance(data, dict) else {}).items():
            try:
                guild_id = int(gid_text)
            except (TypeError, ValueError):
                continue
            # A guild that already has a config keeps it, as INSERT OR IGNORE did.
            if guild_id not in known_guilds:
                await config_store.write({
                    "guild_id": guild_id,
                    "channel_id": guild_data.get("channel_id"),
                    "next_id": guild_data.get("next_id", 1),
                })
                known_guilds.add(guild_id)
            for suggestion in (guild_data.get("items", {}) or {}).values():
                message_id = suggestion.get("message_id")
                if not message_id or message_id in known_messages:
                    continue
                await suggestion_store.write({
                    "message_id": message_id,
                    "guild_id": guild_id,
                    "suggestion_id": suggestion.get("id", 1),
                    "text": suggestion.get("text", ""),
                    "author_id": suggestion.get("author_id", 0),
                    "status": suggestion.get("status", "open"),
                    "up": suggestion.get("up", 0),
                    "down": suggestion.get("down", 0),
                    "voters": suggestion.get("voters") or {},
                    "channel_id": suggestion.get("channel_id", guild_data.get("channel_id") or 0),
                    "verdict": suggestion.get("verdict"),
                    "created_at": suggestion.get("created_at", 0),
                })
                known_messages.add(message_id)
        os.rename(path, path + ".migrated")
        logging.success("DB", "Migrated suggestions.json into the main database")
    except Exception as e:
        logging.warning("DB", f"Could not migrate suggestions.json: {e}")


async def _migrate_warns_data(bot):
    """Migrate data/warns.json into the warns table."""
    import json

    path = "data/warns.json"
    if not os.path.exists(path):
        return

    try:
        with open(path, "r") as f:
            data = json.load(f)
        if not isinstance(data, dict) or not data:
            os.rename(path, path + ".migrated")
            return

        migrated = 0
        for gid_str, users in data.items():
            if not isinstance(users, dict):
                continue
            try:
                guild_id = int(gid_str)
            except (TypeError, ValueError):
                continue
            for uid_str, warn_list in users.items():
                if not isinstance(warn_list, list):
                    continue
                try:
                    user_id = int(uid_str)
                except (TypeError, ValueError):
                    continue
                for w in warn_list:
                    if not isinstance(w, dict):
                        continue
                    await bot.cxn.documents("warns").write({
                        "id": secrets.randbits(48) or 1,
                        "guild_id": guild_id,
                        "user_id": user_id,
                        "moderator_id": w.get("mod", 0),
                        "reason": w.get("reason", ""),
                        "created_at": w.get("time", ""),
                    })
                    migrated += 1

        os.rename(path, path + ".migrated")
        logging.success("DB", f"Migrated {migrated} warnings from JSON to database")
    except Exception as e:
        logging.warning("DB", f"Could not migrate warns.json: {e}")


async def _migrate_mutes_data(bot):
    """Migrate data/mutes.json into the mutes table."""
    import json

    path = "data/mutes.json"
    if not os.path.exists(path):
        return

    try:
        with open(path, "r") as f:
            data = json.load(f)
        if not isinstance(data, dict) or not data:
            os.rename(path, path + ".migrated")
            return

        migrated = 0
        for gid_str, users in data.items():
            if not isinstance(users, dict):
                continue
            try:
                guild_id = int(gid_str)
            except (TypeError, ValueError):
                continue
            for uid_str, mute_data in users.items():
                if not isinstance(mute_data, dict):
                    continue
                try:
                    user_id = int(uid_str)
                except (TypeError, ValueError):
                    continue
                await bot.cxn.documents("mutes").write({
                    "id": secrets.randbits(48) or 1,
                    "guild_id": guild_id,
                    "user_id": user_id,
                    "reason": mute_data.get("reason"),
                    "until": mute_data.get("until"),
                })
                migrated += 1

        os.rename(path, path + ".migrated")
        logging.success("DB", f"Migrated {migrated} mutes from JSON to database")
    except Exception as e:
        logging.warning("DB", f"Could not migrate mutes.json: {e}")


async def _migrate_economy_data(bot):
    """Migrate economy data from JSON files to the database."""
    import json
    
    economy_data_dir = "data/economy_data"
    lottery_file = "data/economy_data/_lottery.json"
    
    # Check if economy data directory exists
    if not os.path.exists(economy_data_dir):
        return
    
    # Check if we've already migrated (create a marker file)
    migration_marker = "data/economy_data/.migrated_to_db"
    if os.path.exists(migration_marker):
        return
    
    migrated_count = 0
    
    try:
        # Migrate user data
        for filename in os.listdir(economy_data_dir):
            if not filename.endswith(".json") or filename.startswith("_"):
                continue
            
            try:
                file_path = os.path.join(economy_data_dir, filename)
                with open(file_path, "r") as f:
                    data = json.load(f)
                
                user_id = int(filename[:-5])
                
                # Check if user already exists in database
                users = bot.cxn.documents("economy_users")
                if await users.read_one({"user_id": user_id}) is not None:
                    continue  # Skip if already migrated

                # The four complex fields are declared JSON columns, so the
                # document API stores them natively on either backend.
                await users.write({
                    "user_id": user_id,
                    "balance": data.get("balance", 100),
                    "bank": data.get("bank", 0),
                    "net_worth": data.get("net_worth", 100),
                    "leaderboard_private": int(bool(data.get("leaderboard_private", False))),
                    "total_earned": data.get("total_earned", 100),
                    "total_spent": data.get("total_spent", 0),
                    "xp": data.get("xp", 0),
                    "level": data.get("level", 0),
                    "job": data.get("job", "barista"),
                    "times_worked": data.get("times_worked", 0),
                    "bank_tier": data.get("bank_tier", 0),
                    "last_interest": data.get("last_interest", 0),
                    "last_interest_day": data.get("last_interest_day"),
                    "daily_streak": data.get("daily_streak", 0),
                    "last_daily": data.get("last_daily", 0),
                    "last_work": data.get("last_work", 0),
                    "last_crime": data.get("last_crime", 0),
                    "last_rob": data.get("last_rob", 0),
                    "last_heist": data.get("last_heist", 0),
                    "last_slots": data.get("last_slots", 0),
                    "last_blackjack": data.get("last_blackjack", 0),
                    "last_roulette": data.get("last_roulette", 0),
                    "last_casino": data.get("last_casino", 0),
                    "last_gamble": data.get("last_gamble", 0),
                    "last_bet": data.get("last_bet", 0),
                    "last_race": data.get("last_race", 0),
                    "last_fight": data.get("last_fight", 0),
                    "last_duel": data.get("last_duel", 0),
                    "inventory": data.get("inventory", {}),
                    "effects": data.get("effects", {}),
                    "lottery_tickets": data.get("lottery_tickets", 0),
                    "transactions": data.get("transactions", []),
                    "achievements": data.get("achievements", []),
                })

                migrated_count += 1
                
            except Exception as e:
                logging.warning("DB", f"Could not migrate {filename}: {e}")
        
        # Migrate lottery state
        if os.path.exists(lottery_file):
            try:
                with open(lottery_file, "r") as f:
                    lottery_data = json.load(f)
                
                await bot.cxn.documents("economy_lottery").update(
                    {"id": 1},
                    {"$set": {
                        "pot": lottery_data.get("pot", 1000),
                        "next_draw": lottery_data.get("next_draw", int(time.time()) + 604800),
                        "last_winner": lottery_data.get("last_winner"),
                        "last_pot": lottery_data.get("last_pot", 0),
                    }},
                )
                
                logging.info("DB", "Migrated lottery state from JSON to database")
                
            except Exception as e:
                logging.warning("DB", f"Could not migrate lottery state: {e}")
        
        if migrated_count > 0:
            logging.success("DB", f"Migrated {migrated_count} economy users from JSON to database")
            
            # Create marker file to prevent re-migration
            try:
                with open(migration_marker, "w") as f:
                    f.write("Migration completed at " + str(int(time.time())))
            except Exception:
                pass
    
    except Exception as e:
        logging.warning("DB", f"Economy migration failed: {e}")



async def _migrate_logging_config(bot):
    """Migrate data/logging_config.json (modlog channel config) → database."""
    import json

    path = "data/logging_config.json"
    if not os.path.exists(path):
        return

    try:
        with open(path, "r") as f:
            data = json.load(f)
        if not isinstance(data, dict) or not data:
            os.rename(path, path + ".migrated")
            return

        migrated = 0
        documents = bot.cxn.documents("logging_config")
        for gid, cfg in data.items():
            try:
                guild_id = int(gid)
            except (TypeError, ValueError):
                continue
            # INSERT OR REPLACE: the import wins over an existing document.
            await documents.write({"guild_id": guild_id, "data": cfg})
            migrated += 1

        os.rename(path, path + ".migrated")
        logging.success("DB", f"Migrated {migrated} logging configs (modlog) from JSON to database")
    except Exception as e:
        logging.warning("DB", f"Could not migrate logging_config.json: {e}")


async def _migrate_moderation_config(bot):
    """Migrate data/modconfig.json (moderation + automod config) → database."""
    import json

    for path in ("data/modconfig.json", "data/mod_config.json"):
        if not os.path.exists(path):
            continue
        try:
            with open(path, "r") as f:
                data = json.load(f)
            if not isinstance(data, dict) or not data:
                os.rename(path, path + ".migrated")
                continue

            migrated = 0
            for gid, cfg in data.items():
                try:
                    guild_id = int(gid)
                except (TypeError, ValueError):
                    continue
                await bot.cxn.documents("moderation_config").write({
                    "guild_id": guild_id,
                    "data": json.dumps(cfg),
                })
                migrated += 1

            os.rename(path, path + ".migrated")
            logging.success("DB", f"Migrated {migrated} moderation configs from JSON to database")
        except Exception as e:
            logging.warning("DB", f"Could not migrate {path}: {e}")


async def _migrate_ticket_data(bot):
    """Migrate legacy ticket JSON files (data/ticket_config.json, data/tickets.json) into the database."""
    import json

    # Migrate ticket_config.json
    config_path = "data/ticket_config.json"
    if os.path.exists(config_path):
        try:
            with open(config_path, "r") as f:
                data = json.load(f)
            if isinstance(data, dict) and data:
                migrated = 0
                config_store = bot.cxn.documents("ticket_config")
                known_configs = {
                    doc.get("guild_id") for doc in await config_store.read()
                }
                for gid, cfg in data.items():
                    try:
                        guild_id = int(gid)
                    except (TypeError, ValueError):
                        continue
                    # A guild that already has a config keeps it, as INSERT OR
                    # IGNORE did.
                    if guild_id in known_configs:
                        continue
                    await config_store.write({
                        "guild_id": guild_id,
                        "panel_title": cfg.get("panel_title"),
                        "panel_description": cfg.get("panel_description"),
                        "panel_color": cfg.get("panel_color"),
                        "panel_image": cfg.get("panel_image"),
                        "panel_categories": cfg.get("panel_categories", []),
                        "panel_channel_id": cfg.get("panel_channel_id"),
                        "panel_message_id": cfg.get("panel_message_id"),
                        "support_roles": cfg.get("support_roles", []),
                        "open_tickets": cfg.get("open_tickets", []),
                        "auto_transcript": False,
                    })
                    known_configs.add(guild_id)
                    migrated += 1
                os.rename(config_path, config_path + ".migrated")
                logging.success("DB", f"Migrated {migrated} ticket configs from JSON to database")
            else:
                os.rename(config_path, config_path + ".migrated")
        except Exception as e:
            logging.warning("DB", f"Could not migrate ticket_config.json: {e}")

    # Migrate tickets.json (legacy open-ticket data)
    tickets_path = "data/tickets.json"
    if os.path.exists(tickets_path):
        try:
            with open(tickets_path, "r") as f:
                data = json.load(f)
            if isinstance(data, dict) and data:
                migrated = 0
                from utils.tickets.config import TicketConfig
                from utils.tickets.utils import _config_to_doc

                ticket_store = bot.cxn.documents("ticket_config")
                for gid, tickets in data.items():
                    try:
                        guild_id = int(gid)
                    except (TypeError, ValueError):
                        continue
                    if not isinstance(tickets, list):
                        continue
                    # Merge into the existing config's open_tickets list.
                    existing = await ticket_store.read_one({"guild_id": guild_id})
                    existing_tickets = []
                    if existing and existing.get("open_tickets"):
                        raw = existing["open_tickets"]
                        if isinstance(raw, str):
                            try:
                                existing_tickets = json.loads(raw)
                            except Exception:
                                existing_tickets = []
                        elif isinstance(raw, list):
                            existing_tickets = raw
                    # Merge: add tickets not already present (by channel_id)
                    existing_ids = {t.get("channel_id") for t in existing_tickets}
                    for t in tickets:
                        if t.get("channel_id") not in existing_ids:
                            existing_tickets.append(t)
                    if existing:
                        # Only the ticket list changes; the panel settings stay.
                        await ticket_store.update(
                            {"guild_id": guild_id},
                            {"$set": {"open_tickets": existing_tickets}},
                        )
                    else:
                        await ticket_store.write(_config_to_doc(
                            TicketConfig(guild_id=guild_id, open_tickets=existing_tickets)
                        ))
                    migrated += 1
                os.rename(tickets_path, tickets_path + ".migrated")
                logging.success("DB", f"Migrated {migrated} guild ticket lists from JSON to database")
            else:
                os.rename(tickets_path, tickets_path + ".migrated")
        except Exception as e:
            logging.warning("DB", f"Could not migrate tickets.json: {e}")

    # Migrate transcript JSON files (data/transcripts/*.json)
    transcript_dir = "data/transcripts"
    if os.path.isdir(transcript_dir):
        migrated = 0
        try:
            for fname in os.listdir(transcript_dir):
                if not fname.endswith(".json"):
                    continue
                try:
                    fpath = os.path.join(transcript_dir, fname)
                    with open(fpath, "r") as f:
                        tdata = json.load(f)
                    tid = tdata.get("transcript_id") or fname[:-5]
                    # Check if already in database
                    transcript_store = bot.cxn.documents("transcripts")
                    if await transcript_store.read_one({"transcript_id": tid}):
                        continue
                    await transcript_store.write({
                        "transcript_id": tid,
                        "guild_id": tdata.get("guild_id", 0),
                        "channel_id": tdata.get("channel_id", 0),
                        "channel_name": tdata.get("channel_name", "unknown"),
                        "opener_id": tdata.get("opener_id", 0),
                        "category": tdata.get("category", "General"),
                        "claimed_by": tdata.get("claimed_by"),
                        "message_count": tdata.get("message_count", 0),
                        "messages": json.dumps(tdata.get("messages", [])),
                        "created_at": tdata.get("created_at", ""),
                    })
                    migrated += 1
                except Exception as e:
                    logging.warning("DB", f"Could not migrate transcript {fname}: {e}")
            if migrated > 0:
                os.rename(transcript_dir, transcript_dir + ".migrated")
                logging.success("DB", f"Migrated {migrated} transcripts from JSON files to database")
        except Exception as e:                logging.warning("DB", f"Could not migrate transcript directory: {e}")


async def _migrate_sticky_data(bot):
    """Migrate data/sticky.json into the sticky_messages table."""
    import json as _json

    path = "data/sticky.json"
    if not os.path.exists(path):
        return

    try:
        with open(path, "r", encoding="utf-8") as f:
            data = _json.load(f)
        if not isinstance(data, dict) or not data:
            os.rename(path, path + ".migrated")
            return

        migrated = 0
        documents = bot.cxn.documents("sticky_messages")
        for gid_str, channels in data.items():
            if not isinstance(channels, dict):
                continue
            try:
                guild_id = int(gid_str)
            except (TypeError, ValueError):
                continue
            for cid_str, entry in channels.items():
                if not isinstance(entry, dict):
                    continue
                try:
                    channel_id = int(cid_str)
                except (TypeError, ValueError):
                    continue
                # INSERT OR IGNORE: a channel the bot already stores is kept.
                if await documents.read_one({"channel_id": channel_id}) is not None:
                    continue
                await documents.write({
                    "channel_id": channel_id,
                    "guild_id": guild_id,
                    "content": entry.get("content", ""),
                    "color": entry.get("color", 5865922),
                    "message_id": entry.get("message_id"),
                    "created_by": entry.get("created_by"),
                })
                migrated += 1

        os.rename(path, path + ".migrated")
        logging.success("DB", f"Migrated {migrated} sticky messages from JSON to database")
    except Exception as e:
        logging.warning("DB", f"Could not migrate sticky.json: {e}")


async def _migrate_birthday_data(bot):
    """Migrate data/birthdays.json into the birthday_users/birthday_guilds tables."""
    import json as _json

    path = "data/birthdays.json"
    if not os.path.exists(path):
        return

    try:
        with open(path, "r", encoding="utf-8") as f:
            data = _json.load(f)
        if not isinstance(data, dict):
            data = {}

        users = data.get("users", {})
        guilds = data.get("guilds", {})
        last_run = data.get("last_run")

        migrated_users = 0
        migrated_guilds = 0
        user_documents = bot.cxn.documents("birthday_users")
        guild_documents = bot.cxn.documents("birthday_guilds")

        # Migrate user birthdays
        for uid_str, birth_date in users.items():
            if not isinstance(birth_date, str):
                continue
            try:
                user_id = int(uid_str)
            except (TypeError, ValueError):
                continue
            # INSERT OR IGNORE: a member who has set a birthday since is kept.
            if await user_documents.read_one({"user_id": user_id}) is not None:
                continue
            await user_documents.write({"user_id": user_id, "birth_date": birth_date})
            migrated_users += 1

        # Migrate guild configs
        for gid_str, gcfg in guilds.items():
            if not isinstance(gcfg, dict):
                continue
            try:
                guild_id = int(gid_str)
            except (TypeError, ValueError):
                continue
            channel_id = gcfg.get("channel_id")
            role_id = gcfg.get("role_id")
            if await guild_documents.read_one({"guild_id": guild_id}) is not None:
                continue
            await guild_documents.write(
                {"guild_id": guild_id, "channel_id": channel_id, "role_id": role_id}
            )
            migrated_guilds += 1

        # Migrate last_run state
        if last_run:
            state_documents = bot.cxn.documents("birthday_state")
            if await state_documents.read_one({"key": "last_run"}) is None:
                await state_documents.write({"key": "last_run", "value": last_run})

        os.rename(path, path + ".migrated")
        logging.success(
            "DB",
            f"Migrated {migrated_users} birthdays and {migrated_guilds} guild configs from JSON to database",
        )
    except Exception as e:
        logging.warning("DB", f"Could not migrate birthdays.json: {e}")


async def _migrate_blacklist_data(bot):
    """Migrate data/blacklist.json into the blacklist_users/blacklist_guilds tables."""
    import json as _json

    path = "data/blacklist.json"
    if not os.path.exists(path):
        return

    try:
        with open(path, "r", encoding="utf-8") as f:
            data = _json.load(f)
        if not isinstance(data, dict):
            data = {}

        migrated_users = 0
        migrated_guilds = 0
        user_store = bot.cxn.documents("blacklist_users")
        known_users = {int(document["id"]) for document in await user_store.read()}

        async def _entries(raw, table):
            nonlocal migrated_users, migrated_guilds
            count = 0
            for item in raw:
                if isinstance(item, int):
                    entry = {"id": item, "reason": None, "timestamp": time.time(), "added_by": None}
                elif isinstance(item, dict) and "id" in item:
                    entry = {
                        "id": int(item["id"]),
                        "reason": item.get("reason"),
                        "timestamp": float(item.get("timestamp", time.time())),
                        "added_by": item.get("added_by"),
                    }
                else:
                    continue
                if table == "blacklist_users":
                    # The document store has no INSERT OR IGNORE, so an id that
                    # is already present is skipped explicitly.
                    if entry["id"] not in known_users:
                        await user_store.write({
                            "id": int(entry["id"]),
                            "reason": entry["reason"],
                            "timestamp": entry["timestamp"],
                            "added_by": entry["added_by"],
                            "status": "active",
                        })
                        known_users.add(int(entry["id"]))
                else:
                    await bot.cxn.execute(
                        f"INSERT OR IGNORE INTO {table} (id, reason, timestamp, added_by) VALUES ($1, $2, $3, $4)",
                        entry["id"],
                        entry["reason"],
                        entry["timestamp"],
                        entry["added_by"],
                    )
                count += 1
            if table == "blacklist_users":
                migrated_users = count
            else:
                migrated_guilds = count

        await _entries(data.get("users", []), "blacklist_users")
        await _entries(data.get("guilds", []), "blacklist_guilds")

        os.rename(path, path + ".migrated")
        logging.success(
            "DB",
            f"Migrated {migrated_users} users and {migrated_guilds} guilds from blacklist.json to database",
        )
    except Exception as e:
        logging.warning("DB", f"Could not migrate blacklist.json: {e}")


async def init_database(bot):
    logging.info("DB", f"Opening database: {DATABASE_PATH}")
    try:
        if getattr(bot, "cxn", None) is None:
            # With the database child in front, the pool has exactly one owner.
            # Opening a local one here would put a second writer on the same
            # database; fail instead and let readiness report it.
            if (os.getenv("NIKO_SPLIT_DB") or "").strip() == "1":
                raise RuntimeError(
                    "the database child is not attached; refusing to open a second pool"
                )
            bot.cxn = await database.create_pool(DATABASE_PATH)
        if getattr(bot.cxn, "db_type", None) == "sqlite":
            logging.warning(
                "DB",
                "SQLite database support is deprecated and scheduled for removal "
                "between December 1 and December 10, 2026. Migrate to MongoDB before then.",
            )
        logging.success("DB", "Database connection established")
        await _create_tables(bot)
        # Eagerly load the blacklist cache from the database so hot-path
        # sync reads (message/interaction checks) work immediately.
        try:
            from utils.moderation.manager import BlacklistManager

            await BlacklistManager().load()
        except Exception as e:
            logging.warning("DB", f"Could not preload blacklist cache: {e}")

        # Dedicated music database (separate file / separate MongoDB database
        # within the same cluster) — liked songs, playlists, etc. keep load
        # off the main database.
        try:
            from utils.music.database import MusicDatabase

            await MusicDatabase().init(bot)
        except Exception as e:
            logging.warning("DB", f"Could not init music database: {e}")

        # Error reports use an isolated SQLite file / MongoDB database so
        # tracebacks and invocation context never land in the primary DB.
        try:
            from utils.error_reports import ErrorReportDatabase

            await ErrorReportDatabase().init(bot)
        except Exception as e:
            logging.warning("DB", f"Could not init error report database: {e}")
    except Exception as e:
        logging.error("DB", f"Failed to open database: {e}")
