"""Shared profile-badge decisions for Discord and Niko.

One module decides which badges an account carries, including Discord's
account-age tier, so the bot's profile card and the website's profile popovers
can never disagree.

Every lookup is best effort: a missing database, guild or role means "no
badge", never an error, because the badges are decoration on top of whatever
the caller is actually doing.

Badge keys match the artwork names the popups own
(``web/public/assets/badges/niko_*.svg``); the bot's emoji names are mapped
from these keys in ``cogs/info/_badges.py``.
"""

from __future__ import annotations

from datetime import datetime, timezone

from config.ids import OWNER_IDS, SUPPORT_GUILD

#: Staff role key -> badge key, in the order Discord lists Niko's roles.
STAFF_BADGE_ROLES = (
    ("owner", "niko_owner"),
    ("head_admin", "niko_head_admin"),
    ("moderator", "niko_moderator"),
    ("head_support", "niko_head_support"),
    ("graphic_designer", "niko_graphic_designer"),
    ("support", "niko_support"),
    ("event_coordinator", "niko_event_coordinator"),
    ("partnerships_promotions_lead", "niko_partnerships_promotions_lead"),
    ("partnership_manager", "niko_partnership_manager"),
)

#: Discord's account-age badges, ascending. Only the highest tier reached is
#: drawn, and an account younger than a year carries none of them.
ACCOUNT_AGE_BADGES = (
    (1, "account_age_seed", "Seed"),
    (2, "account_age_sprout", "Sprout"),
    (3, "account_age_bud", "Bud"),
    (4, "account_age_sapling", "Sapling"),
    (5, "account_age_blossom", "Blossom"),
    (6, "account_age_redwood", "Redwood"),
    (7, "account_age_sequoia", "Sequoia"),
    (8, "account_age_bristlecone", "Bristlecone"),
    (9, "account_age_stromatolite", "Stromatolite"),
    (10, "account_age_primordial", "Primordial"),
)

#: Discord's public profile flag badges, in the order Discord lists them.
DISCORD_BADGE_FLAGS = (
    ("staff", 1 << 0),
    ("partner", 1 << 1),
    ("hypesquad_events", 1 << 2),
    ("bug_hunter_level_1", 1 << 3),
    ("hypesquad_bravery", 1 << 6),
    ("hypesquad_brilliance", 1 << 7),
    ("hypesquad_balance", 1 << 8),
    ("early_supporter", 1 << 9),
    ("bug_hunter_level_2", 1 << 14),
    ("early_verified_developer", 1 << 17),
    ("certified_moderator", 1 << 18),
    ("supports_commands", 1 << 19),
    ("active_developer", 1 << 22),
)

#: The server-boosting tiers Discord draws its own badge for, ascending.
BOOSTING_TIERS = (1, 2, 3, 6, 9, 12, 15, 18, 24)

#: Support-server community role key -> badge key.
COMMUNITY_BADGE_ROLES = (
    ("supporter", "niko_supporter"),
    ("bugbounty", "niko_bug_hunter"),
    ("partner", "niko_partner"),
    ("beta_tester", "niko_beta_tester"),
)

#: Every badge key in the order the popups show them. ``niko_staff`` is the
#: umbrella role every staff member also holds, so it only shows up for a
#: member whose specific role was not resolved.
NIKO_BADGE_ORDER = (
    *(badge for _, badge in STAFF_BADGE_ROLES),
    "niko_staff",
    *(badge for _, badge in COMMUNITY_BADGE_ROLES),
)


def account_age_badge_key(created_at, *, now=None) -> str | None:
    """The highest Discord account-age badge an account has reached.

    Discord counts whole years from the account's creation date, so an account
    one day short of its second birthday still shows Seed. The website popups
    and the bot's card call this same helper, which keeps the two surfaces from
    disagreeing about the tier.
    """
    if created_at is None:
        return None
    created = created_at.date() if callable(getattr(created_at, "date", None)) else created_at
    today = (now or datetime.now(timezone.utc)).date()
    try:
        years = today.year - created.year
        if (today.month, today.day) < (created.month, created.day):
            years -= 1
    except (AttributeError, TypeError, ValueError):
        return None
    reached = [key for threshold, key, _label in ACCOUNT_AGE_BADGES if years >= threshold]
    return reached[-1] if reached else None


def boosting_badge_key(premium_since) -> str | None:
    """The boosting badge key a boost streak has reached, or ``None``.

    Discord keeps the lower tier until the next one is reached, so a streak
    between two tiers keeps the lower badge. Shared by the bot's profile card
    and the website's profile popups so both always name the same badge.
    """
    if not hasattr(premium_since, "year"):
        return None
    today = datetime.now(timezone.utc)
    months = (today.year - premium_since.year) * 12 + (today.month - premium_since.month)
    if today.day < premium_since.day:
        months -= 1
    if months < BOOSTING_TIERS[0]:
        return None
    return f"boosting_{max(tier for tier in BOOSTING_TIERS if tier <= months)}_months"


def public_flag_value(user, member) -> int:
    """Every public flag either a user or member object carries."""
    value = 0
    for source in (user, member):
        flags = getattr(source, "public_flags", None)
        if flags is None:
            continue
        try:
            value |= int(getattr(flags, "value", flags) or 0)
        except (TypeError, ValueError):
            continue
    return value


def discord_badge_keys(user, member) -> list[str]:
    """Discord's profile badges in display order, including account age and boosting."""
    value = public_flag_value(user, member)
    keys = [name for name, bit in DISCORD_BADGE_FLAGS if value & bit]
    age = account_age_badge_key(
        getattr(user, "created_at", None) or getattr(member, "created_at", None)
    )
    if age:
        keys.append(age)
    boosting = boosting_badge_key(getattr(member, "premium_since", None))
    if boosting:
        keys.append(boosting)
    return keys


def _role_ids(ids: dict, key: str) -> set[int]:
    """Read one configured support-server role id as an ``int``, if it is set."""
    value = (ids or {}).get(key)
    try:
        return {int(value)} if value else set()
    except (TypeError, ValueError):
        return set()


async def niko_badge_keys(bot, user_id: int) -> list[str]:
    """Return the Niko badge keys an account has, in display order."""
    try:
        user_id = int(user_id)
    except (TypeError, ValueError):
        return []
    if bot is None:
        return []

    # Imported here so the web app and the tests can import this module without
    # pulling in the whole cog tree.
    try:
        from cogs.staff.records import get_staff_role
        from cogs.staff.support_server import get_support_ids
        from utils.donations import is_supporter
    except Exception:
        return []

    found: set[str] = set()

    # 1. The bot owner, from the configured owner ids or a stored owner role.
    if user_id in OWNER_IDS:
        found.add("niko_owner")

    # 2. The stored staff role, which is what staff commands are gated on.
    staff_key = None
    try:
        staff_key = await get_staff_role(bot, user_id)
    except Exception:
        staff_key = None
    for role_key, badge in STAFF_BADGE_ROLES:
        if staff_key and role_key == staff_key:
            found.add(badge)

    # 3. A confirmed donation, which works even for someone who never joined
    #    the support server.
    try:
        if await is_supporter(bot, user_id):
            found.add("niko_supporter")
    except Exception:
        pass

    # 4. Beta access is granted per account, so its badge does not need
    #    support-server membership.
    try:
        from utils.premium import BetaAccess
        if getattr(bot, "cxn", None) is not None and await BetaAccess.is_granted(bot.cxn, user_id):
            found.add("niko_beta_tester")
    except Exception:
        pass

    # 5. Support-server roles: community roles for everyone, the staff and
    #    specific roles for members the role sync has not reached yet.
    role_ids: set[int] = set()
    ids: dict = {}
    try:
        ids = (await get_support_ids(bot)).get("roles") or {}
    except Exception:
        ids = {}
    try:
        guild = bot.get_guild(SUPPORT_GUILD)
    except Exception:
        guild = None
    if guild is not None:
        try:
            member = guild.get_member(user_id) or await guild.fetch_member(user_id)
        except Exception:
            member = None
        role_ids = {role.id for role in getattr(member, "roles", ()) or ()}

    for role_key, badge in COMMUNITY_BADGE_ROLES:
        if _role_ids(ids, role_key) & role_ids:
            found.add(badge)
    # Every staff member also holds the umbrella role, so the specific role
    # badge wins and the umbrella only shows when it is all we can resolve.
    specific_staff = {
        badge
        for role_key, badge in STAFF_BADGE_ROLES
        if _role_ids(ids, role_key) & role_ids
    }
    found |= specific_staff
    if not specific_staff and _role_ids(ids, "staff") & role_ids:
        found.add("niko_staff")

    return [badge for badge in NIKO_BADGE_ORDER if badge in found]
