"""Раздел «Фриланс» в чате бота.

Первый вход — приветствие и выбор категорий (как онбординг вакансий),
дальше — свежие заказы с бюджетом и ссылкой. Пагинация «Показать ещё».
"""

from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message

from ..config import Settings
from ..db import DB
from ..collectors.kwork import category_for_source
from .keyboards import freelance_categories_keyboard, freelance_more_keyboard

log = logging.getLogger(__name__)

PAGE = 10

WELCOME = (
    "🧰 <b>Фриланс — заказы вместо найма</b>\n\n"
    "Здесь заказы с биржи Kwork и из Telegram-каналов: их берут без "
    "собеседований — сделал и сдал. Подходит, чтобы заработать между "
    "вакансиями или попробовать себя в деле.\n\n"
    "Выбери темы, которые интересны:"
)

EMPTY_TEXT = (
    "Свежих заказов по твоим категориям пока нет — они появляются постоянно, "
    "загляни чуть позже или добавь «Другое» в категориях."
)

CATEGORY_NONE_TEXT = "Выбери хотя бы одну категорию — иначе не знаю, что показывать."


def _money(vacancy) -> str:
    if vacancy.salary_from:
        return f"от {vacancy.salary_from:,}".replace(",", " ") + " ₽"
    return "Бюджет не указан"


def _order_text(index: int, vacancy) -> str:
    import html

    lines = [f"<b>{index}. {html.escape(vacancy.title)}</b>"]
    lines.append(_money(vacancy))
    if vacancy.published_at:
        # Kwork отдаёт '2026-12-19 13:59:24' — показываем только дату.
        lines.append(f"<i>{html.escape(str(vacancy.published_at)[:10])}</i>")
    if vacancy.description:
        snippet = vacancy.description[:200]
        lines.append(html.escape(snippet))
    return "\n".join(lines)


def _filtered_items(db: DB, user_id: int):
    categories, _ = db.freelance_prefs(user_id)
    orders = [order for order in db.freelance_items() if not order.red_flags]
    if categories:
        wanted = set(categories)
        orders = [
            order for order in orders
            if category_for_source(order.source_id) in wanted
        ]
    return orders


def build_freelance_router(settings: Settings, db_path: str) -> Router:
    router = Router()

    def db_for():
        return DB(db_path)

    async def show_orders(message: Message, user_id: int, offset: int = 0) -> None:
        db = db_for()
        try:
            categories, onboarded = db.freelance_prefs(user_id)
            if not onboarded:
                await message.answer(WELCOME, reply_markup=freelance_categories_keyboard())
                return
            orders = _filtered_items(db, user_id)
        finally:
            db.close()
        if not orders:
            await message.answer(EMPTY_TEXT)
            return
        if offset and offset >= len(orders):
            await message.answer("Это все заказы.")
            return
        window = orders[offset : offset + PAGE]
        lines = [f"🧰 <b>Заказы</b> — показано {offset + len(window)} из {len(orders)}", ""]
        for index, order in enumerate(window, start=offset + 1):
            lines.append(_order_text(index, order))
        from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

        rows = [
            [InlineKeyboardButton(text=f"🔗 {index}", url=order.url)]
            for index, order in zip(range(offset + 1, offset + 1 + len(window)), window)
            if order.url
        ]
        if offset + PAGE < len(orders):
            rows.append(
                [InlineKeyboardButton(text="Показать ещё", callback_data=f"fl:more:{offset + PAGE}")]
            )
        keyboard = InlineKeyboardMarkup(inline_keyboard=rows) if rows else None
        await message.answer("\n".join(lines), reply_markup=keyboard, disable_web_page_preview=True)

    @router.message(Command("freelance"))
    async def freelance_command(message: Message) -> None:
        if message.from_user is None:
            return
        await show_orders(message, message.from_user.id)

    @router.callback_query(F.data == "fl:open")
    async def open_section(callback: CallbackQuery) -> None:
        if callback.from_user is None or callback.message is None:
            return
        await callback.answer()
        await show_orders(callback.message, callback.from_user.id)

    @router.callback_query(F.data == "fl:cats")
    async def edit_categories(callback: CallbackQuery) -> None:
        if callback.from_user is None or callback.message is None:
            return
        db = db_for()
        try:
            categories, _ = db.freelance_prefs(callback.from_user.id)
        finally:
            db.close()
        await callback.answer()
        await callback.message.answer(WELCOME, reply_markup=freelance_categories_keyboard(categories))

    @router.callback_query(F.data.startswith("fl:cat:") & (F.data != "fl:cat:done"))
    async def toggle_category(callback: CallbackQuery) -> None:
        if callback.from_user is None or callback.data is None:
            return
        key = callback.data.rsplit(":", 1)[1]
        if key not in ("texts", "design", "dev", "smm", "other"):
            await callback.answer("Неизвестная категория", show_alert=True)
            return
        db = db_for()
        try:
            categories, _ = db.freelance_prefs(callback.from_user.id)
            chosen = list(categories)
            if key in chosen:
                chosen.remove(key)
            else:
                chosen.append(key)
            db.save_freelance_prefs(callback.from_user.id, chosen, True)
        finally:
            db.close()
        await callback.answer()
        try:
            await callback.message.edit_reply_markup(
                reply_markup=freelance_categories_keyboard(chosen)
            )
        except Exception:
            await callback.message.answer(WELCOME, reply_markup=freelance_categories_keyboard(chosen))

    @router.callback_query(F.data == "fl:cat:done")
    async def finish_categories(callback: CallbackQuery) -> None:
        if callback.from_user is None or callback.message is None:
            return
        db = db_for()
        try:
            categories, _ = db.freelance_prefs(callback.from_user.id)
        finally:
            db.close()
        if not categories:
            await callback.answer(CATEGORY_NONE_TEXT, show_alert=True)
            return
        await callback.answer()
        await show_orders(callback.message, callback.from_user.id)

    @router.callback_query(F.data.startswith("fl:more:"))
    async def more_orders(callback: CallbackQuery) -> None:
        if callback.from_user is None or callback.message is None:
            return
        try:
            offset = int(callback.data.rsplit(":", 1)[1])
        except ValueError:
            offset = 0
        await callback.answer()
        await show_orders(callback.message, callback.from_user.id, offset)

    return router
