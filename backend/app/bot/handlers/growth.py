"""/invite, the follow-up buttons, feedback, and the admin /weekly and /campaign."""

from __future__ import annotations

import asyncio

from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import (
    CallbackQuery, ForceReply, InlineKeyboardButton, InlineKeyboardMarkup, Message,
)

from app.bot.filters import IsAdmin, is_admin
from app.bot.handlers._helpers import ensure_user
from app.core.logging import logger
from app.db import get_pool
from app.services import growth

router = Router()


# ---- /invite --------------------------------------------------------------------

@router.message(Command("invite"))
async def cmd_invite(msg: Message) -> None:
    user = await ensure_user(msg.from_user)
    ru = user.lang == "ru"
    link = growth.ref_link(user.id)
    text = (
        "🎁 <b>Пригласите друга — обоим +7 дней Premium</b>\n\n"
        "Друг переходит по вашей ссылке и ставит первое уведомление — и вы оба получаете "
        f"7 дней Premium.\n\nВаша ссылка:\n{link}"
        if ru else
        "🎁 <b>Do'stingizni taklif qiling — ikkalangizga +7 kun Premium</b>\n\n"
        "Do'stingiz havolangiz orqali kirib, birinchi xabarnomani qo'shsa — ikkalangiz "
        f"7 kunlik Premium olasiz.\n\nSizning havolangiz:\n{link}"
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(
        text="📤 Отправить другу" if ru else "📤 Do'stga yuborish",
        url=growth.share_url(user.id, user.lang))]])
    await msg.answer(text, reply_markup=kb, disable_web_page_preview=True)


# ---- "no seats came up — watch the next days?" -------------------------------------

@router.callback_query(F.data.startswith("follow:"))
async def on_follow(cq: CallbackQuery) -> None:
    try:
        _, sid, plus = cq.data.split(":")
        result = await growth.copy_alert_forward(get_pool(), cq.from_user.id, int(sid), int(plus))
    except Exception as exc:
        logger.warning("follow_up_failed", error=str(exc)[:200])
        result = "error"
    ru = (cq.from_user.language_code or "")[:2] == "ru"
    answer = {
        "ok": "Готово — следим за новой датой 👀" if ru else "Tayyor — yangi sanani kuzatyapmiz 👀",
        "exists": "Эта дата уже отслеживается" if ru else "Bu sana allaqachon kuzatilmoqda",
        "full": "Все слоты заняты — поставьте одно на паузу" if ru else
                "Slotlar to'lgan — bittasini pauzaga qo'ying",
    }.get(result, "Не получилось" if ru else "Bo'lmadi")
    await cq.answer(answer, show_alert=result != "ok")
    if result in ("ok", "exists") and cq.message:
        try:
            await cq.message.edit_reply_markup(reply_markup=None)
        except Exception:
            pass


# ---- feedback ---------------------------------------------------------------------

@router.callback_query(F.data.in_({"fb:1", "fb:-1"}))
async def on_feedback(cq: CallbackQuery) -> None:
    rating = 1 if cq.data == "fb:1" else -1
    await growth.save_feedback(get_pool(), cq.from_user.id, rating, None)
    ru = (cq.from_user.language_code or "")[:2] == "ru"
    await cq.answer("Спасибо!" if ru else "Rahmat!")
    if cq.message:
        try:
            await cq.message.edit_reply_markup(reply_markup=None)
        except Exception:
            pass
        ask = (
            f"{growth.FEEDBACK_ASK_MARK} Напишите в ответ одно предложение — чем помог Chiptachi? "
            "С вашего разрешения можем поделиться им в канале."
            if rating > 0 and ru else
            f"{growth.FEEDBACK_ASK_MARK} Bir jumla bilan javob yozing — Chiptachi qanday yordam berdi? "
            "Ruxsatingiz bilan kanalda ulashishimiz mumkin."
            if rating > 0 else
            f"{growth.FEEDBACK_ASK_MARK} Что пошло не так? Ответьте одним сообщением — исправим."
            if ru else
            f"{growth.FEEDBACK_ASK_MARK} Nima yoqmadi? Bitta xabar bilan javob yozing — tuzatamiz."
        )
        await cq.message.answer(ask, reply_markup=ForceReply(selective=True))


@router.message(F.reply_to_message.text.startswith(growth.FEEDBACK_ASK_MARK) & F.text)
async def on_feedback_text(msg: Message) -> None:
    await growth.save_feedback(get_pool(), msg.from_user.id, None, msg.text, context="trip_text")
    logger.info("feedback_text_saved", tg_user_id=msg.from_user.id)
    ru = (msg.from_user.language_code or "")[:2] == "ru"
    await msg.answer("Спасибо, передали команде 🙏" if ru else "Rahmat, jamoaga yetkazdik 🙏")


# ---- admin: /weekly ------------------------------------------------------------------

@router.message(Command("weekly"), IsAdmin())
async def cmd_weekly(msg: Message) -> None:
    text = await growth.weekly_post(get_pool())
    await msg.answer("📝 <b>Kanal uchun qoralama</b> — nusxa olib, tekshirib joylang:")
    await msg.answer(text, disable_web_page_preview=True)


# ---- admin: /campaign <bayram nomi> -------------------------------------------------

_pending_campaign: dict[int, str] = {}


@router.message(Command("campaign"), IsAdmin())
async def cmd_campaign(msg: Message, command: CommandObject) -> None:
    holiday = (command.args or "").strip()
    if not holiday:
        await msg.answer("Foydalanish: <code>/campaign Navro'z</code>")
        return
    targets = await growth.campaign_targets(get_pool())
    _pending_campaign[msg.from_user.id] = holiday
    sample = targets[0] if targets else {"tg_user_id": msg.from_user.id, "lang": "uz",
                                         "dep_code": None, "arr_code": None}
    preview = growth.campaign_payload(sample, holiday)["text"]
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=f"✅ Yuborish ({len(targets)})", callback_data="adm_camp:go"),
        InlineKeyboardButton(text="✖️ Bekor", callback_data="adm_camp:no"),
    ]])
    await msg.answer(
        f"🌷 <b>Kampaniya oldindan ko'rish</b>\n\nKimga: faol xabarnomasi yo'q, reklamadan voz "
        f"kechmagan, bloklamagan va 7 kun ichida reklama olmagan — <b>{len(targets)}</b> kishi. "
        "Har biriga o'zining oxirgi yo'nalishi qo'yiladi.\n\n— — —\n" + preview,
        reply_markup=kb,
    )


@router.callback_query(F.data.in_({"adm_camp:go", "adm_camp:no"}))
async def on_campaign(cq: CallbackQuery) -> None:
    if not is_admin(cq.from_user.id):
        await cq.answer("✗ Ruxsat yo'q", show_alert=True)
        return
    holiday = _pending_campaign.pop(cq.from_user.id, None)
    if cq.data == "adm_camp:no" or not holiday:
        await cq.answer("Bekor qilindi" if holiday else "Eskirgan, qayta /campaign")
        return
    await cq.answer("Yuborilmoqda…")
    asyncio.create_task(_run_campaign(cq.from_user.id, holiday))


async def _run_campaign(admin_id: int, holiday: str) -> None:
    from app.bot.dispatcher import get_bot
    from app.worker.notifier_tg import _send
    pool = get_pool()
    targets = await growth.campaign_targets(pool)
    sent = 0
    for t in targets:
        claimed = await pool.fetchval(
            "UPDATE users SET last_promo_at = now() WHERE id = $1 "
            "AND (last_promo_at IS NULL OR last_promo_at < now() - interval '7 days') RETURNING id",
            t["id"],
        )
        if claimed and await _send(growth.campaign_payload(t, holiday)):
            sent += 1
        await asyncio.sleep(0.05)
    logger.info("campaign_done", holiday=holiday, sent=sent, targets=len(targets))
    try:
        await get_bot().send_message(
            admin_id, f"🌷 <b>Kampaniya tugadi</b>\n\nYuborildi: <b>{sent}</b> / {len(targets)}")
    except Exception:
        pass
