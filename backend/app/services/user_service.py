"""User service: upsert from Telegram, slot stats, tier helpers."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone

import asyncpg

from app.auth.init_data import TgUser
from app.core.config import settings
from app.core.logging import logger

# Admins (ADMIN_IDS) get permanent premium and effectively unlimited slots.
_ADMIN_PREMIUM_UNTIL = datetime(2099, 12, 31, tzinfo=timezone.utc)

# Every new account starts on premium for a week — see migration 0015.
TRIAL_DAYS = 7
_ADMIN_SLOT_MAX = 999


@dataclass(slots=True)
class UserRow:
    id: int
    tg_user_id: int
    lang: str
    tier: str
    premium_until: datetime | None
    created_at: datetime


@dataclass(slots=True)
class SlotStats:
    max: int
    used: int

    @property
    def available(self) -> int:
        return max(0, self.max - self.used)


def slot_max_for_tier(tier: str) -> int:
    return 3 if tier == "premium" else 1


async def upsert_from_tg(pool: asyncpg.Pool, tg_user: TgUser) -> tuple[UserRow, bool]:
    """
    Insert user if absent (lang from TG language_code if uz/ru/en, else 'uz').

    Returns (row, is_new).
    """
    # Default to Uzbek unless Telegram explicitly says Russian. Most users here
    # run their phone in English while speaking Uzbek, and taking `en` at face
    # value handed them an English bot for an Uzbek-only service. /language
    # still lets anyone switch.
    lang = "ru" if tg_user.language_code == "ru" else "uz"
    row = await pool.fetchrow(
        """
        INSERT INTO users (tg_user_id, lang)
        VALUES ($1, $2)
        ON CONFLICT (tg_user_id) DO UPDATE
        SET tg_user_id = EXCLUDED.tg_user_id  -- no-op; just so RETURNING fires
        RETURNING id, tg_user_id, lang, tier, premium_until, created_at,
                  (xmax = 0) AS is_new
        """,
        tg_user.id, lang,
    )
    is_new = bool(row["is_new"])
    user = _row_to_user(row)
    if tg_user.id in settings.admin_id_set:
        user = await _ensure_admin_premium(pool, user)
    else:
        user = await _ensure_trial(pool, user)
    if is_new:
        logger.info("user_created", tg_user_id=tg_user.id, lang=lang)
    return user, is_new


# Start-link payloads we keep as a user's source: src_<campaign> for channels,
# ads and bloggers, ref_<code> for invites. Anything else is ignored.
_SOURCE_RE = re.compile(r"^(src|ref)_[A-Za-z0-9_-]{1,58}$")
# Only a fresh account takes a source: an old user clicking a campaign link
# did not come from it.
_SOURCE_WINDOW_MIN = 10


def clean_source(payload: str | None) -> str | None:
    p = (payload or "").strip()
    return p if _SOURCE_RE.match(p) else None


async def record_source(pool: asyncpg.Pool, user_id: int, payload: str | None) -> bool:
    """Remember where a new user came from (first touch only)."""
    src = clean_source(payload)
    if not src:
        return False
    from app.services.growth import user_id_from_ref
    inviter = user_id_from_ref(src)
    row = await pool.fetchrow(
        """
        UPDATE users SET
          source = $2,
          referred_by = CASE
            WHEN $4::bigint IS NOT NULL AND $4::bigint <> id
                 AND EXISTS (SELECT 1 FROM users r WHERE r.id = $4::bigint)
            THEN $4::bigint ELSE referred_by END
        WHERE id = $1 AND source IS NULL
          AND created_at > now() - ($3 || ' minutes')::interval
        RETURNING id, referred_by
        """,
        user_id, src, str(_SOURCE_WINDOW_MIN), inviter,
    )
    if row:
        logger.info("user_source_recorded", user_id=user_id, source=src)
    return row is not None


async def mark_reachable(pool: asyncpg.Pool, user_id: int) -> None:
    """The user wrote to the bot, so it is not blocked (any more)."""
    await pool.execute(
        "UPDATE users SET blocked_at = NULL WHERE id = $1 AND blocked_at IS NOT NULL", user_id,
    )


async def mark_blocked_tg(pool: asyncpg.Pool, tg_user_id: int, reason: str) -> None:
    """Telegram refused a message: the user blocked the bot or is gone."""
    await pool.execute(
        "UPDATE users SET blocked_at = now() WHERE tg_user_id = $1 AND blocked_at IS NULL",
        tg_user_id,
    )
    logger.info("user_unreachable", tg_user_id=tg_user_id, reason=reason[:80])


# Telegram's answers that mean the chat is gone for good, not a hiccup.
_UNREACHABLE = ("bot was blocked by the user", "user is deactivated",
                "chat not found", "bot can't initiate conversation")


def is_unreachable(description: str | None) -> bool:
    d = (description or "").lower()
    return any(m in d for m in _UNREACHABLE)


async def _ensure_trial(pool: asyncpg.Pool, user: UserRow) -> UserRow:
    """Grant the one-week free trial, once per account.

    Keyed on `trial_granted_at` rather than on "is this signup?" so it can never
    fire twice, and GREATEST() means it can only extend — a paid account that
    somehow reached here keeps the longer entitlement.
    """
    # asyncpg maps `$2::interval` to a Python timedelta, so binding the string
    # "7 days" raised DataError on EVERY call — before the WHERE clause was even
    # evaluated, which broke the whole auth path, not just the grant. Build the
    # interval in SQL from a plain number instead, as grant_premium does.
    # A gift campaign (settings.promo_premium_until) stretches the trial to its
    # end date; GREATEST skips the NULL when no campaign is set, and a past
    # date never wins over now() + the trial.
    row = await pool.fetchrow(
        """
        UPDATE users
        SET tier = 'premium',
            premium_until = GREATEST(COALESCE(premium_until, now()),
                                     now() + ($2 || ' days')::interval,
                                     $3::timestamptz),
            trial_granted_at = now()
        WHERE id = $1 AND trial_granted_at IS NULL
        RETURNING tier, premium_until
        """,
        user.id, str(TRIAL_DAYS), settings.promo_premium_until,
    )
    if row is None:
        return user            # already had its trial
    user.tier = row["tier"]
    user.premium_until = row["premium_until"]
    logger.info("trial_granted", user_id=user.id, tg_user_id=user.tg_user_id,
                days=TRIAL_DAYS, until=user.premium_until.isoformat())
    return user


async def _ensure_admin_premium(pool: asyncpg.Pool, user: UserRow) -> UserRow:
    """Admins always hold permanent premium. Idempotent — one UPDATE at most."""
    if (user.tier == "premium" and user.premium_until
            and user.premium_until >= _ADMIN_PREMIUM_UNTIL):
        return user
    await pool.execute(
        "UPDATE users SET tier = 'premium', premium_until = $1 WHERE id = $2",
        _ADMIN_PREMIUM_UNTIL, user.id,
    )
    logger.info("admin_premium_granted", user_id=user.id, tg_user_id=user.tg_user_id)
    user.tier = "premium"
    user.premium_until = _ADMIN_PREMIUM_UNTIL
    return user


async def get_by_tg_id(pool: asyncpg.Pool, tg_user_id: int) -> UserRow | None:
    row = await pool.fetchrow(
        "SELECT id, tg_user_id, lang, tier, premium_until, created_at FROM users WHERE tg_user_id = $1",
        tg_user_id,
    )
    return _row_to_user(row) if row else None


async def get_by_id(pool: asyncpg.Pool, user_id: int) -> UserRow | None:
    row = await pool.fetchrow(
        "SELECT id, tg_user_id, lang, tier, premium_until, created_at FROM users WHERE id = $1",
        user_id,
    )
    return _row_to_user(row) if row else None


async def get_slot_stats(pool: asyncpg.Pool, user_id: int) -> SlotStats:
    row = await pool.fetchrow(
        """
        SELECT u.tier, u.tg_user_id,
               COUNT(s.id) FILTER (WHERE s.is_active) AS slot_used
        FROM users u
        LEFT JOIN subscriptions s ON s.user_id = u.id
        WHERE u.id = $1
        GROUP BY u.tier, u.tg_user_id
        """,
        user_id,
    )
    if row is None:
        return SlotStats(max=1, used=0)
    used = int(row["slot_used"] or 0)
    if row["tg_user_id"] in settings.admin_id_set:
        return SlotStats(max=_ADMIN_SLOT_MAX, used=used)
    return SlotStats(max=slot_max_for_tier(row["tier"]), used=used)


async def update_lang(pool: asyncpg.Pool, user_id: int, lang: str) -> None:
    if lang not in ("uz", "ru", "en"):
        raise ValueError(f"Invalid lang: {lang}")
    await pool.execute("UPDATE users SET lang = $1 WHERE id = $2", lang, user_id)


def _row_to_user(row: asyncpg.Record) -> UserRow:
    return UserRow(
        id=row["id"],
        tg_user_id=row["tg_user_id"],
        lang=row["lang"],
        tier=row["tier"],
        premium_until=row["premium_until"],
        created_at=row["created_at"],
    )
