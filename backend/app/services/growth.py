"""Growth features that talk to users: invites, quick routes, and the one-shot
follow-ups (premium ending, no seats came up, "did it help?").

Every message here is short Uzbek (Russian for ru users), carries buttons, and
respects users.blocked_at. Promotional ones (campaigns) also respect
promo_opt_out and at most one a week (last_promo_at); service ones (premium
ending, an alert that found nothing) do not count as promotion.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from urllib.parse import quote, urlencode

import asyncpg

from app.core.config import settings
from app.core.logging import logger

TASHKENT = timezone(timedelta(hours=5))
REFERRAL_DAYS = 7
REFERRAL_MONTHLY_CAP = 10          # rewards one inviter can earn in 30 days
FEEDBACK_GAP_DAYS = 30
PROMO_GAP_DAYS = 7

_B36 = "0123456789abcdefghijklmnopqrstuvwxyz"


def _miniapp() -> str:
    return settings.miniapp_url.rstrip("/")


def daytime(now: datetime) -> bool:
    return 9 <= now.astimezone(TASHKENT).hour < 21


# ---- invites -------------------------------------------------------------------

def ref_code(user_id: int) -> str:
    n, out = int(user_id), ""
    while True:
        n, r = divmod(n, 36)
        out = _B36[r] + out
        if n == 0:
            return out


def user_id_from_ref(payload: str | None) -> int | None:
    p = (payload or "").strip().lower()
    if not p.startswith("ref_") or len(p) > 20:
        return None
    try:
        return int(p[4:], 36)
    except ValueError:
        return None


def ref_link(user_id: int) -> str:
    return f"https://t.me/{settings.bot_username}?start=ref_{ref_code(user_id)}"


def share_url(user_id: int, lang: str = "uz") -> str:
    """Telegram's own share sheet, with the invite link and a line of text."""
    text = ("Chiptachi bo'sh poyezd joylarini kuzatadi va joy chiqishi bilan xabar beradi. "
            "Shu havola orqali qo'shilsangiz, ikkalamizga +7 kun Premium 🎁") if lang != "ru" else \
           ("Chiptachi следит за свободными местами в поездах и сразу сообщает. "
            "По этой ссылке нам обоим +7 дней Premium 🎁")
    return "https://t.me/share/url?" + urlencode({"url": ref_link(user_id), "text": text}, quote_via=quote)


async def reward_referral(pool: asyncpg.Pool, user_id: int) -> bool:
    """An invited user just saved their first alert: +7 days Premium to both.

    Rewarded on an alert, not a sign-up, so invites made of empty accounts pay
    nothing. Claimed once (referral_rewarded_at). The inviter's side is capped
    at REFERRAL_MONTHLY_CAP a month; the new user always gets theirs.
    """
    row = await pool.fetchrow(
        """
        UPDATE users SET referral_rewarded_at = now()
        WHERE id = $1 AND referred_by IS NOT NULL AND referral_rewarded_at IS NULL
        RETURNING referred_by, tg_user_id, lang
        """,
        user_id,
    )
    if not row:
        return False
    from app.services import admin_service
    from app.worker.notifier_tg import _send

    inviter = await pool.fetchrow(
        "SELECT id, tg_user_id, lang, blocked_at FROM users WHERE id = $1", row["referred_by"],
    )
    me = await admin_service.grant_premium(pool, row["tg_user_id"], REFERRAL_DAYS)
    if me:
        await _send({"chat_id": row["tg_user_id"], "parse_mode": "HTML", "text": (
            "🎁 <b>+7 kun Premium!</b>\n\nDo'stingiz taklifi bilan qo'shildingiz — bu sovg'a sizga. "
            f"Premium {_until(me['premium_until'])}gacha amal qiladi."
            if row["lang"] != "ru" else
            "🎁 <b>+7 дней Premium!</b>\n\nВы пришли по приглашению друга — это подарок вам. "
            f"Premium действует до {_until(me['premium_until'])}.")})
    if not inviter:
        return True
    earned = await pool.fetchval(
        """
        SELECT COUNT(*) FROM users
        WHERE referred_by = $1 AND referral_rewarded_at > now() - interval '30 days'
        """,
        inviter["id"],
    )
    if earned > REFERRAL_MONTHLY_CAP:
        logger.info("referral_inviter_capped", inviter=inviter["id"], earned=earned)
        return True
    got = await admin_service.grant_premium(pool, inviter["tg_user_id"], REFERRAL_DAYS)
    if got and inviter["blocked_at"] is None:
        await _send({"chat_id": inviter["tg_user_id"], "parse_mode": "HTML", "text": (
            "🎁 <b>Do'stingiz Chiptachi'ga qo'shildi!</b>\n\nSizga +7 kun Premium — "
            f"endi {_until(got['premium_until'])}gacha. Yana taklif qilish: /invite"
            if inviter["lang"] != "ru" else
            "🎁 <b>Ваш друг присоединился к Chiptachi!</b>\n\nВам +7 дней Premium — "
            f"теперь до {_until(got['premium_until'])}. Пригласить ещё: /invite")})
    logger.info("referral_rewarded", user_id=user_id, inviter=inviter["id"])
    return True


_MONTHS = ["yanvar", "fevral", "mart", "aprel", "may", "iyun", "iyul", "avgust",
           "sentabr", "oktabr", "noyabr", "dekabr"]


def _until(ts: datetime) -> str:
    t = ts.astimezone(TASHKENT)
    return f"{t.day}-{_MONTHS[t.month - 1]}"


# ---- quick routes ---------------------------------------------------------------

async def top_routes(pool: asyncpg.Pool, n: int = 4) -> list[dict]:
    """The most-watched routes, for one-tap starts."""
    rows = await pool.fetch(
        """
        SELECT s.dep_code, s.arr_code, sd.name_uz AS dep_name, sa.name_uz AS arr_name, COUNT(*) AS n
        FROM subscriptions s
        JOIN stations sd ON sd.code = s.dep_code
        JOIN stations sa ON sa.code = s.arr_code
        GROUP BY 1, 2, 3, 4
        ORDER BY n DESC, 3, 4
        LIMIT $1
        """,
        n,
    )
    return [dict(r) for r in rows]


def wizard_url(dep_code: str | None = None, arr_code: str | None = None,
               dep_name: str | None = None, arr_name: str | None = None) -> str:
    if not (dep_code and arr_code):
        return f"{_miniapp()}/new"
    q = urlencode({"dep": dep_code, "arr": arr_code, "dn": dep_name or "", "an": arr_name or ""})
    return f"{_miniapp()}/new?{q}"


def route_buttons(routes: list[dict]) -> list[list[dict]]:
    """Two route buttons a row, each opening the wizard on that route."""
    btns = [{"text": f"{r['dep_name']} → {r['arr_name']}",
             "web_app": {"url": wizard_url(r["dep_code"], r["arr_code"], r["dep_name"], r["arr_name"])}}
            for r in routes]
    return [btns[i:i + 2] for i in range(0, len(btns), 2)]


# ---- premium ending -------------------------------------------------------------

async def warn_premium_ending(pool: asyncpg.Pool, now: datetime | None = None) -> int:
    """One note the day before premium ends, with a way to keep it."""
    now = now or datetime.now(timezone.utc)
    if not settings.bot_token or not daytime(now):
        return 0
    rows = await pool.fetch(
        """
        SELECT id, tg_user_id, lang, premium_until FROM users
        WHERE tier = 'premium'
          AND premium_until > $1::timestamptz + interval '12 hours'
          AND premium_until <= $1::timestamptz + interval '36 hours'
          AND premium_warned_for IS DISTINCT FROM premium_until
          AND blocked_at IS NULL
          AND NOT (tg_user_id = ANY($2::bigint[]))
        LIMIT 100
        """,
        now, list(settings.admin_id_set),
    )
    from app.worker.notifier_tg import _send
    sent = 0
    for r in rows:
        claimed = await pool.fetchval(
            "UPDATE users SET premium_warned_for = premium_until WHERE id = $1 "
            "AND premium_warned_for IS DISTINCT FROM premium_until RETURNING id", r["id"],
        )
        if not claimed:
            continue
        ru = r["lang"] == "ru"
        text = (
            f"⏰ <b>Premium завтра заканчивается</b> ({_until(r['premium_until'])})\n\n"
            "После этого — 1 уведомление и проверка раз в 30 секунд. "
            "Продлить можно в приложении, а за каждого приглашённого друга — +7 дней бесплатно: /invite"
            if ru else
            f"⏰ <b>Premium ertaga tugaydi</b> ({_until(r['premium_until'])})\n\n"
            "Keyin — 1 ta xabarnoma va har 30 soniyada tekshirish. "
            "Ilovada uzaytirishingiz mumkin, har bir taklif qilgan do'stingiz uchun esa +7 kun bepul: /invite"
        )
        if await _send({"chat_id": r["tg_user_id"], "text": text, "parse_mode": "HTML",
                        "reply_markup": {"inline_keyboard": [[{
                            "text": "⭐ Premium" if not ru else "⭐ Продлить",
                            "web_app": {"url": f"{_miniapp()}/premium"}}]]}}):
            sent += 1
    return sent


# ---- an alert whose day passed without seats ------------------------------------

async def follow_up_empty_alerts(pool: asyncpg.Pool, now: datetime | None = None) -> int:
    """'No seats came up for 24 Dec — watch the next days?' with +1 / +2 day buttons."""
    now = now or datetime.now(timezone.utc)
    if not settings.bot_token or not daytime(now):
        return 0
    today = now.astimezone(TASHKENT).date()
    rows = await pool.fetch(
        """
        SELECT s.id, s.travel_date, u.tg_user_id, u.lang,
               sd.name_uz || ' → ' || sa.name_uz AS route
        FROM subscriptions s
        JOIN users u ON u.id = s.user_id
        JOIN stations sd ON sd.code = s.dep_code
        JOIN stations sa ON sa.code = s.arr_code
        WHERE s.travel_date BETWEEN $1::date - 2 AND $1::date - 1
          AND s.followup_sent_at IS NULL
          AND u.blocked_at IS NULL
          AND NOT EXISTS (SELECT 1 FROM notification_log n WHERE n.subscription_id = s.id)
        LIMIT 100
        """,
        today,
    )
    from app.worker.notifier_tg import _send
    sent = 0
    for r in rows:
        claimed = await pool.fetchval(
            "UPDATE subscriptions SET followup_sent_at = now() WHERE id = $1 "
            "AND followup_sent_at IS NULL RETURNING id", r["id"],
        )
        if not claimed:
            continue
        d = r["travel_date"]
        ru = r["lang"] == "ru"
        text = (
            f"📅 <b>{r['route']}</b>, {d.day}.{d.month:02d} — мест так и не появилось.\n\n"
            "Последим за следующими днями?" if ru else
            f"📅 <b>{r['route']}</b>, {d.day}-{_MONTHS[d.month - 1]} — afsus, joy chiqmadi.\n\n"
            "Keyingi kunlarni kuzataylikmi?"
        )
        kb = [[{"text": f"+1 {'день' if ru else 'kun'} ({_short(d, 1)})", "callback_data": f"follow:{r['id']}:1"},
               {"text": f"+2 {'дня' if ru else 'kun'} ({_short(d, 2)})", "callback_data": f"follow:{r['id']}:2"}]]
        if await _send({"chat_id": r["tg_user_id"], "text": text, "parse_mode": "HTML",
                        "reply_markup": {"inline_keyboard": kb}}):
            sent += 1
    return sent


def _short(d: date, plus: int) -> str:
    x = d + timedelta(days=plus)
    return f"{x.day}.{x.month:02d}"


async def copy_alert_forward(pool: asyncpg.Pool, tg_user_id: int, sub_id: int, plus: int) -> str:
    """The +N day button: the same alert, N days after the one that found nothing."""
    from app.core.errors import SlotLimitReached
    from app.services import subscription_service
    row = await pool.fetchrow(
        """
        SELECT s.*, u.id AS uid FROM subscriptions s JOIN users u ON u.id = s.user_id
        WHERE s.id = $1 AND u.tg_user_id = $2
        """,
        sub_id, tg_user_id,
    )
    if not row or plus not in (1, 2):
        return "gone"
    new_date = max(row["travel_date"] + timedelta(days=plus), datetime.now(TASHKENT).date())
    exists = await pool.fetchval(
        "SELECT 1 FROM subscriptions WHERE user_id = $1 AND dep_code = $2 AND arr_code = $3 "
        "AND travel_date = $4 AND is_active", row["uid"], row["dep_code"], row["arr_code"], new_date,
    )
    if exists:
        return "exists"
    import json
    prefs = row["seat_prefs"]
    if isinstance(prefs, str):
        prefs = json.loads(prefs)
    try:
        await subscription_service.create(
            pool, row["uid"], row["dep_code"], row["arr_code"], new_date,
            list(row["train_numbers"] or []), list(row["car_types"] or []),
            row["berth"] or "any", prefs or None,
        )
    except SlotLimitReached:
        return "full"
    return "ok"


# ---- "did Chiptachi help?" ------------------------------------------------------

async def ask_feedback(pool: asyncpg.Pool, now: datetime | None = None) -> int:
    """The day after a trip we reminded about: one 👍/👎, at most once a month."""
    now = now or datetime.now(timezone.utc)
    if not settings.bot_token or not daytime(now):
        return 0
    rows = await pool.fetch(
        """
        SELECT DISTINCT ON (u.id) u.id, u.tg_user_id, u.lang
        FROM trip_reminders r JOIN users u ON u.id = r.user_id
        WHERE r.kind = 't24' AND r.status = 'sent'
          AND r.dep_at BETWEEN $1::timestamptz - interval '36 hours' AND $1::timestamptz - interval '8 hours'
          AND u.blocked_at IS NULL
          AND (u.feedback_asked_at IS NULL OR u.feedback_asked_at < $1::timestamptz - ($2 || ' days')::interval)
        LIMIT 50
        """,
        now, str(FEEDBACK_GAP_DAYS),
    )
    from app.worker.notifier_tg import _send
    sent = 0
    for r in rows:
        await pool.execute("UPDATE users SET feedback_asked_at = now() WHERE id = $1", r["id"])
        ru = r["lang"] == "ru"
        text = ("🚆 Как прошла поездка? <b>Chiptachi помог найти билет?</b>" if ru else
                "🚆 Safar qanday o'tdi? <b>Chiptachi chipta topishga yordam berdimi?</b>")
        if await _send({"chat_id": r["tg_user_id"], "text": text, "parse_mode": "HTML",
                        "reply_markup": {"inline_keyboard": [[
                            {"text": "👍 Ha" if not ru else "👍 Да", "callback_data": "fb:1"},
                            {"text": "👎 Yo'q" if not ru else "👎 Нет", "callback_data": "fb:-1"}]]}}):
            sent += 1
    return sent


FEEDBACK_ASK_MARK = "✍️"


async def save_feedback(pool: asyncpg.Pool, tg_user_id: int, rating: int | None,
                        text: str | None, context: str = "trip") -> None:
    await pool.execute(
        "INSERT INTO feedback (user_id, rating, text, context) "
        "SELECT id, $2, $3, $4 FROM users WHERE tg_user_id = $1",
        tg_user_id, rating, (text or None) and text[:1000], context,
    )


# ---- weekly channel post ----------------------------------------------------------

async def weekly_post(pool: asyncpg.Pool, now: datetime | None = None) -> str:
    """A draft for the channel: this week, the all-time totals, the routes in demand."""
    from app.services import growth_stats
    now = now or datetime.now(timezone.utc)
    today = now.astimezone(TASHKENT).date()
    week = await pool.fetchrow(
        """
        SELECT COALESCE(SUM(new_users), 0) AS users, COALESCE(SUM(alerts_created), 0) AS alerts,
               COALESCE(SUM(seat_found_events), 0) AS found, COALESCE(SUM(tickets_bought), 0) AS tickets
        FROM stats_daily WHERE day > $1::date - 7
        """,
        today,
    )
    t = await growth_stats.totals(pool)
    routes = await pool.fetch(
        """
        SELECT sd.name_uz || ' → ' || sa.name_uz AS route, COUNT(*) AS n
        FROM subscriptions s
        JOIN stations sd ON sd.code = s.dep_code
        JOIN stations sa ON sa.code = s.arr_code
        WHERE s.created_at > now() - interval '7 days'
        GROUP BY 1 ORDER BY n DESC LIMIT 3
        """,
    )
    lines = [
        "📊 <b>Chiptachi — haftalik hisobot</b>",
        "",
        "Shu hafta:",
        f"🎯 Bo'sh joy topilgan holatlar: <b>{week['found']}</b>",
        f"🔔 Yangi xabarnomalar: <b>{week['alerts']}</b>",
        f"👤 Yangi foydalanuvchilar: <b>{week['users']}</b>",
    ]
    if week["tickets"]:
        lines.append(f"🎫 Avto-xarid qilingan chiptalar: <b>{week['tickets']}</b>")
    if routes:
        lines += ["", "🔥 Eng ko'p kuzatilgan yo'nalishlar:"]
        lines += [f"{i}. {r['route']}" for i, r in enumerate(routes, 1)]
    lines += [
        "",
        f"Ishga tushganidan beri: {t['seats_found']} marta bo'sh joy topildi, "
        f"{t['alerts_created']} ta xabarnoma, {t['users']} foydalanuvchi.",
        "",
        f"👉 @{settings.bot_username}",
    ]
    return "\n".join(lines)


# ---- holiday campaign --------------------------------------------------------------

async def campaign_targets(pool: asyncpg.Pool, now: datetime | None = None) -> list[dict]:
    """People with no active alert who may get a promo: each with their last route."""
    now = now or datetime.now(timezone.utc)
    rows = await pool.fetch(
        """
        SELECT u.id, u.tg_user_id, u.lang, last.dep_code, last.arr_code, last.dep_name, last.arr_name
        FROM users u
        LEFT JOIN LATERAL (
            SELECT s.dep_code, s.arr_code, sd.name_uz AS dep_name, sa.name_uz AS arr_name
            FROM subscriptions s
            JOIN stations sd ON sd.code = s.dep_code
            JOIN stations sa ON sa.code = s.arr_code
            WHERE s.user_id = u.id ORDER BY s.created_at DESC LIMIT 1
        ) last ON TRUE
        WHERE u.blocked_at IS NULL AND NOT u.promo_opt_out
          AND (u.last_promo_at IS NULL OR u.last_promo_at < $1::timestamptz - ($2 || ' days')::interval)
          AND NOT EXISTS (SELECT 1 FROM subscriptions s WHERE s.user_id = u.id AND s.is_active)
        ORDER BY u.id
        """,
        now, str(PROMO_GAP_DAYS),
    )
    return [dict(r) for r in rows]


def campaign_payload(target: dict, holiday: str) -> dict:
    ru = target["lang"] == "ru"
    route = (f"{target['dep_name']} → {target['arr_name']}" if target.get("dep_code") else None)
    if ru:
        text = (f"🌷 <b>{holiday} уже близко!</b>\n\n"
                + (f"Билеты на <b>{route}</b> разбирают быстро — " if route else "Билеты разбирают быстро — ")
                + "поставьте уведомление сейчас, и Chiptachi сообщит, как только появится место.")
        btn, off = "➕ Поставить уведомление", "Не присылать такие сообщения"
    else:
        text = (f"🌷 <b>{holiday} yaqinlashmoqda!</b>\n\n"
                + (f"<b>{route}</b> chiptalari tez tugaydi — " if route else "Chiptalar tez tugaydi — ")
                + "hoziroq xabarnoma qo'ying, joy chiqishi bilan Chiptachi xabar beradi.")
        btn, off = "➕ Xabarnoma qo'yish", "Bunday xabarlar kerak emas"
    url = wizard_url(target.get("dep_code"), target.get("arr_code"),
                     target.get("dep_name"), target.get("arr_name"))
    return {"chat_id": target["tg_user_id"], "text": text, "parse_mode": "HTML",
            "reply_markup": {"inline_keyboard": [[{"text": btn, "web_app": {"url": url}}],
                                                 [{"text": off, "callback_data": "promo:off"}]]}}
