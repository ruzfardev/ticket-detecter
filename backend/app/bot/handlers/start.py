"""/start, /menu — entry points."""

from __future__ import annotations

from aiogram import Router
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message, WebAppInfo

from app.bot.handlers._helpers import ensure_user
from app.bot.i18n import t
from app.bot.keyboards import main_menu
from app.db import get_pool
from app.services import growth, user_service

router = Router()


@router.message(CommandStart())
async def cmd_start(message: Message, command: CommandObject) -> None:
    user = await ensure_user(message.from_user)
    pool = get_pool()
    await user_service.mark_reachable(pool, user.id)
    # t.me/<bot>?start=src_channel — which channel, ad or invite brought them
    if command.args:
        await user_service.record_source(pool, user.id, command.args)
    name = message.from_user.first_name or "🙂"
    text = "\n\n".join([
        t("start.greeting", user.lang, name=name),
        t("start.intro", user.lang),
    ])
    await message.answer(text, reply_markup=main_menu(user.lang))
    await _offer_quick_routes(message, user)


async def _offer_quick_routes(message: Message, user) -> None:
    """No alert yet: the most-watched routes as one-tap starts."""
    pool = get_pool()
    if await pool.fetchval("SELECT 1 FROM subscriptions WHERE user_id = $1 LIMIT 1", user.id):
        return
    routes = await growth.top_routes(pool)
    rows = growth.route_buttons(routes)
    ru = user.lang == "ru"
    rows.append([InlineKeyboardButton(
        text="➕ Другой маршрут" if ru else "➕ Boshqa yo'nalish",
        web_app=WebAppInfo(url=growth.wizard_url()))])
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [b if isinstance(b, InlineKeyboardButton)
         else InlineKeyboardButton(text=b["text"], web_app=WebAppInfo(url=b["web_app"]["url"]))
         for b in row]
        for row in rows
    ])
    await message.answer(
        "🚆 <b>Популярные маршруты</b> — один тап, и уведомление почти готово:" if ru else
        "🚆 <b>Mashhur yo'nalishlar</b> — bir tap, va xabarnoma deyarli tayyor:",
        reply_markup=kb,
    )


@router.message(Command("menu"))
async def cmd_menu(message: Message) -> None:
    user = await ensure_user(message.from_user)
    await message.answer(t("start.intro", user.lang), reply_markup=main_menu(user.lang))
