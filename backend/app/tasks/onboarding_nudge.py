"""One nudge for people who signed up but never added an alert.

60% of users never created an alert, so they never saw the bot work. A day
after signing up, anyone still without one gets a single short message with a
button straight into the alert wizard. Never twice (`users.nudged_at`), never
to someone who opted out of promotional messages or blocked the bot, at most
one promotional message a week (`users.last_promo_at`), and only in the
daytime, Tashkent time.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import asyncpg

from app.core.config import settings
from app.core.logging import logger

TASHKENT = timezone(timedelta(hours=5))
QUIET_BEFORE, QUIET_AFTER = 9, 21          # send only 09:00–20:59 Tashkent
MIN_AGE_H, MAX_AGE_H = 24, 72              # a user who joined late at night still fits
PROMO_GAP_DAYS = 7
BATCH = 40

PROMO_OFF_CALLBACK = "promo:off"

_TEXT = {
    "uz": (
        "👋 <b>Birinchi xabarnomani qo'shamizmi?</b>\n\n"
        "Chiptachi bo'sh joyni siz uchun kuzatadi — buning uchun bitta xabarnoma kifoya:\n"
        "1️⃣ Qayerdan → qayerga\n"
        "2️⃣ Sana\n"
        "3️⃣ «Saqlash»\n\n"
        "Joy chiqishi bilan shu yerga xabar keladi ⚡"
    ),
    "ru": (
        "👋 <b>Добавим первое уведомление?</b>\n\n"
        "Chiptachi следит за свободными местами за вас — нужно всего одно уведомление:\n"
        "1️⃣ Откуда → куда\n"
        "2️⃣ Дата\n"
        "3️⃣ «Сохранить»\n\n"
        "Как только появится место — пришлём сообщение ⚡"
    ),
}
_BTN_ADD = {"uz": "➕ Xabarnoma qo'shish", "ru": "➕ Добавить уведомление"}
_BTN_OFF = {"uz": "Bunday xabarlar kerak emas", "ru": "Не присылать такие сообщения"}


def in_daytime(now: datetime) -> bool:
    h = now.astimezone(TASHKENT).hour
    return QUIET_BEFORE <= h < QUIET_AFTER


def payload_for(tg_user_id: int, lang: str, routes: list[dict] | None = None) -> dict:
    from app.services.growth import route_buttons
    lang = lang if lang in _TEXT else "uz"
    miniapp = settings.miniapp_url.rstrip("/")
    return {
        "chat_id": tg_user_id,
        "text": _TEXT[lang],
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
        "reply_markup": {"inline_keyboard": [
            *route_buttons(routes or []),
            [{"text": _BTN_ADD[lang], "web_app": {"url": f"{miniapp}/new"}}],
            [{"text": _BTN_OFF[lang], "callback_data": PROMO_OFF_CALLBACK}],
        ]},
    }


async def run(pool: asyncpg.Pool, now: datetime | None = None) -> int:
    """Send the nudge to everyone due. Returns how many were sent."""
    now = now or datetime.now(timezone.utc)
    if not settings.bot_token or not in_daytime(now):
        return 0
    rows = await pool.fetch(
        """
        SELECT u.id, u.tg_user_id, u.lang
        FROM users u
        WHERE u.nudged_at IS NULL
          AND u.blocked_at IS NULL
          AND NOT u.promo_opt_out
          AND u.created_at <= $1::timestamptz - ($2 || ' hours')::interval
          AND u.created_at >  $1::timestamptz - ($3 || ' hours')::interval
          AND (u.last_promo_at IS NULL OR u.last_promo_at < $1::timestamptz - ($4 || ' days')::interval)
          AND NOT EXISTS (SELECT 1 FROM subscriptions s WHERE s.user_id = u.id)
        ORDER BY u.id
        LIMIT $5
        """,
        now, str(MIN_AGE_H), str(MAX_AGE_H), str(PROMO_GAP_DAYS), BATCH,
    )
    from app.services.growth import top_routes
    from app.worker.notifier_tg import _send
    routes = await top_routes(pool) if rows else []
    sent = 0
    for r in rows:
        # Claim first: a crash between the claim and the send costs one nudge,
        # never a duplicate.
        claimed = await pool.fetchval(
            "UPDATE users SET nudged_at = now(), last_promo_at = now() "
            "WHERE id = $1 AND nudged_at IS NULL RETURNING id",
            r["id"],
        )
        if not claimed:
            continue
        msg_id = await _send(payload_for(r["tg_user_id"], r["lang"], routes))
        if msg_id:
            sent += 1
    if rows:
        logger.info("onboarding_nudge_sweep", due=len(rows), sent=sent)
    return sent
