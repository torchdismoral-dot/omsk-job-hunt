from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from html import escape

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from ..db import DB
from .contacts import contact_kind

PAGE_SIZE = 3
PREFIX = "direct:"
HEADING = "🏢 <b>Прямые вакансии</b>"
EMPTY = "Одобренных вакансий пока нет. Загляните позже: /direct."
REFRESH = "На этой странице больше нет вакансий. Откройте /direct, чтобы обновить список."
CURSOR = re.compile(r"([0-9]{4}-[0-9]{2}-[0-9]{2}(?:T[0-9]{2}:[0-9]{2}:[0-9]{2}\+00:00)?)/([0-9]{1,19})")


def _short(text: str, limit: int) -> str:
    return escape(text if len(text) <= limit else text[:limit - 1] + "…")


def _contact(value: str) -> str:
    kind = contact_kind(value)
    if kind == "hh" and len(value) <= 2048:
        return f'<a href="{escape(value, quote=True)}">Откликнуться на hh.ru</a>'
    if kind == "telegram":
        return f'<a href="https://t.me/{value[1:]}">{escape(value)}</a>'
    if kind == "phone":
        return escape(value)
    return _short(value, 90)


def _card(row: sqlite3.Row) -> str:
    badges = []
    if not row["needs_experience"]:
        badges.append("Без опыта")
    if row["work_format"] == "hybrid":
        badges.append("Гибрид")
    elif row["is_remote"]:
        badges.append("Удалёнка")
    if not row["is_direct_employer"]:
        badges.append("Агентство")
    lines = [
        f"<b>{_short(row['title'], 100)}</b>",
        f"🏢 {_short(row['company_name'] or 'Компания не указана', 80)}",
        f"💰 {_short(row['salary'], 80)}",
        " · ".join([_short(row["category_name"], 50), *badges]),
        _short(row["description"], 190),
        f"📩 {_contact(row['contact_info'])}",
    ]
    return "\n".join(lines)


def build_direct_router(db_path: str) -> Router:
    router = Router(name="direct_vacancies")
    router.message.filter(F.chat.type == "private")
    router.callback_query.filter(F.message.chat.type == "private")

    def page(before: tuple[str, int] | None = None) -> tuple[str, InlineKeyboardMarkup | None]:
        with closing(DB(db_path)) as db:
            results = db.list_approved_employer_vacancies(limit=PAGE_SIZE + 1, before=before)
        rows = results[:PAGE_SIZE]
        if not rows:
            return f"{HEADING}\n\n{REFRESH if before else EMPTY}", None
        markup = None
        if len(results) > PAGE_SIZE:
            last = rows[-1]
            markup = InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text="Ещё", callback_data=f"{PREFIX}{last['created_at']}/{last['id']}"),
            ]])
        return "\n\n".join([HEADING, *map(_card, rows)]), markup

    @router.message(Command("direct"))
    async def direct_command(message: Message) -> None:
        text, markup = page()
        await message.answer(text, parse_mode="HTML", reply_markup=markup)

    @router.callback_query(F.data.startswith(PREFIX))
    async def next_page(callback: CallbackQuery) -> None:
        match = CURSOR.fullmatch(callback.data.removeprefix(PREFIX))
        if match is None or int(match[2]) > 2**63 - 1 or not isinstance(callback.message, Message):
            await callback.answer("Откройте /direct, чтобы обновить список.")
            return
        text, markup = page((match[1], int(match[2])))
        await callback.answer()
        # Повторный клик с уже обработанной кнопки не должен ломать обновление.
        if (callback.message.html_text, callback.message.reply_markup) != (text, markup):
            await callback.message.edit_text(text, parse_mode="HTML", reply_markup=markup)

    return router
