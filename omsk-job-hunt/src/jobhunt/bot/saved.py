from __future__ import annotations

import json
import logging

from aiogram import F, Router
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from ..config import Settings
from ..db import DB
from .feed import send_slice
from .saved_searches import SAVED_LIMIT, filters_to_json, search_from_prefs, search_prefs

log = logging.getLogger(__name__)

NAME_PROMPT = "Как назвать подборку? Например: «Удалёнка IT». /cancel — отмена."
NAME_LIMIT = 60
STALE_TEXT = "Кнопка устарела"
EMPTY_TEXT = "Подборок пока нет. Настрой фильтры в приложении или в /settings и нажми «➕ Сохранить текущие фильтры»."


class SavedSearch(StatesGroup):
    name = State()


def parse_search_id(data: str) -> int | None:
    try:
        return int(data.rsplit(":", 1)[1])
    except ValueError:
        return None


def saved_keyboard(rows) -> InlineKeyboardMarkup:
    lines = []
    for row in rows:
        lines.append(
            [
                InlineKeyboardButton(text=f"▶️ {row['name']}", callback_data=f"sv:show:{row['id']}"),
                InlineKeyboardButton(text="🗑", callback_data=f"sv:del:{row['id']}"),
            ]
        )
    lines.append([InlineKeyboardButton(text="➕ Сохранить текущие фильтры", callback_data="sv:new")])
    return InlineKeyboardMarkup(inline_keyboard=lines)


def build_saved_router(settings: Settings, db_path: str) -> Router:
    router = Router()

    def rows_for(user_id: int):
        db = DB(db_path)
        try:
            return db.saved_searches(user_id)
        finally:
            db.close()

    @router.message(Command("saved"))
    async def list_saved(message: Message) -> None:
        rows = rows_for(message.from_user.id)
        text = "📌 Мои подборки:" if rows else EMPTY_TEXT
        await message.answer(text, reply_markup=saved_keyboard(rows))

    @router.callback_query(F.data == "sv:list")
    async def list_saved_callback(callback: CallbackQuery) -> None:
        await callback.answer()
        rows = rows_for(callback.from_user.id)
        text = "📌 Мои подборки:" if rows else EMPTY_TEXT
        await callback.message.answer(text, reply_markup=saved_keyboard(rows))

    @router.callback_query(F.data == "sv:new")
    async def ask_name(callback: CallbackQuery, state: FSMContext) -> None:
        db = DB(db_path)
        try:
            prefs = db.get_user_settings(callback.from_user.id)
            if prefs is None:
                await callback.answer("Сначала настроим выдачу: /start", show_alert=True)
                return
        finally:
            db.close()
        await state.set_state(SavedSearch.name)
        await state.update_data(filters=search_from_prefs(prefs))
        await callback.answer()
        await callback.message.answer(NAME_PROMPT)

    @router.message(StateFilter(SavedSearch.name), F.text, ~F.text.startswith("/"))
    async def save_name(message: Message, state: FSMContext) -> None:
        name = (message.text or "").strip()
        if not name or len(name) > NAME_LIMIT:
            await message.answer(f"Название от 1 до {NAME_LIMIT} символов. Попробуй ещё раз.")
            return
        data = await state.get_data()
        filters = data.get("filters")
        if filters is None:
            await state.clear()
            await message.answer("Не нашёл фильтры для сохранения. Попробуй ещё раз: /saved")
            return
        db = DB(db_path)
        try:
            if len(db.saved_searches(message.from_user.id)) >= SAVED_LIMIT:
                await message.answer(f"Лимит {SAVED_LIMIT} подборок. Удали одну через /saved.")
                await state.clear()
                return
            db.add_saved_search(message.from_user.id, name, filters_to_json(filters))
        finally:
            db.close()
        await state.clear()
        await message.answer(f"Сохранил подборку «{name}». Новые вакансии по ней пришлю в 10:00.")

    @router.callback_query(F.data.startswith("sv:show:"))
    async def show_search(callback: CallbackQuery) -> None:
        search_id = parse_search_id(callback.data)
        if search_id is None:
            await callback.answer(STALE_TEXT, show_alert=True)
            return
        db = DB(db_path)
        try:
            row = db.get_saved_search(callback.from_user.id, search_id)
            if row is None:
                await callback.answer("Подборка не найдена", show_alert=True)
                return
            prefs = search_prefs(callback.from_user.id, json.loads(row["filters_json"]))
            await callback.answer()
            await send_slice(callback.message, settings, db_path, "date", 0, prefs)
        finally:
            db.close()

    @router.callback_query(F.data.startswith("sv:del:"))
    async def delete_search(callback: CallbackQuery) -> None:
        search_id = parse_search_id(callback.data)
        if search_id is None:
            await callback.answer(STALE_TEXT, show_alert=True)
            return
        db = DB(db_path)
        try:
            removed = db.remove_saved_search(callback.from_user.id, search_id)
        finally:
            db.close()
        if not removed:
            await callback.answer("Подборка не найдена", show_alert=True)
            return
        await callback.answer("Удалил")
        rows = rows_for(callback.from_user.id)
        text = "📌 Мои подборки:" if rows else EMPTY_TEXT
        await callback.message.edit_text(text, reply_markup=saved_keyboard(rows))

    return router
