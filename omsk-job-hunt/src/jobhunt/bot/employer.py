from __future__ import annotations

import logging
import re
import sqlite3
from contextlib import closing
from secrets import token_hex
from urllib.parse import urlsplit

from aiogram import F, Router
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from ..db import DB
from .moderation import notify_admin

log = logging.getLogger(__name__)

CATEGORY_PREFIX = "hire:category:"
TITLE_PROMPT = (
    "Кого ищете и сколько готовы платить? Например: «Менеджер по продажам, "
    "от 40 000 ₽». Можно написать должность и оплату на двух строках."
)
CONTACT_PROMPT = "Как с вами связаться? Пришлите ссылку на hh.ru, @username или телефон."
SUBMITTED = "Спасибо! Ваша вакансия отправлена на модерацию."


class EmployerVacancy(StatesGroup):
    company = State()
    category = State()
    title_salary = State()
    description = State()
    contact = State()


def _valid_contact(value: str) -> bool:
    if re.fullmatch(r"@[A-Za-z][A-Za-z0-9_]{4,31}", value):
        return True
    if re.fullmatch(r"\+?[0-9(][0-9() -]*[0-9]", value):
        return 10 <= sum(char.isdigit() for char in value) <= 15
    if any(char.isspace() or ord(char) < 32 for char in value) or "\\" in value:
        return False
    try:
        url = urlsplit(value)
        host = url.hostname or ""
        port = url.port  # Проверяем, что порт, если указан, корректен.
        return (
            url.scheme in {"https", "http"}
            and url.username is None
            and port in {None, 80, 443}
            and (host == "hh.ru" or host.endswith(".hh.ru"))
        )
    except ValueError:
        return False


def build_employer_router(db_path: str, admin_id: int | None = None) -> Router:
    router = Router(name="employer")
    router.message.filter(F.chat.type == "private")
    router.callback_query.filter(F.message.chat.type == "private")
    text_input = F.text & ~F.text.startswith("/")

    @router.message(Command("hire"))
    async def start(message: Message, state: FSMContext) -> None:
        await state.clear()
        await state.set_state(EmployerVacancy.company)
        await message.answer("Давайте бесплатно разместим вакансию. Как называется ваша компания?")

    @router.message(StateFilter(*EmployerVacancy.__all_states__), Command("cancel"))
    async def cancel(message: Message, state: FSMContext) -> None:
        await state.clear()
        await message.answer("Подача вакансии отменена. Чтобы начать заново, нажмите /hire.")

    @router.message(EmployerVacancy.company, text_input)
    async def company(message: Message, state: FSMContext) -> None:
        name = message.text.strip()
        if not name:
            await message.answer("Напишите название компании одним сообщением.")
            return
        if message.from_user is None:
            return
        try:
            with closing(DB(db_path)) as db:
                categories = db.list_categories()
                employer_id = db.upsert_employer(
                    message.from_user.id, message.from_user.username, name,
                )
        except sqlite3.Error:
            log.exception("Не удалось сохранить профиль работодателя")
            await message.answer("Не удалось сохранить профиль. Пришлите название ещё раз.")
            return

        token = token_hex(8)
        keyboard = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(
                text=row["name"], callback_data=f"{CATEGORY_PREFIX}{token}:{row['id']}",
            )]
            for row in categories
        ])
        await state.update_data(employer_id=employer_id, category_token=token)
        await state.set_state(EmployerVacancy.category)
        await message.answer("В какой категории разместим вакансию?", reply_markup=keyboard)

    @router.callback_query(EmployerVacancy.category, F.data.startswith(CATEGORY_PREFIX))
    async def category(callback: CallbackQuery, state: FSMContext) -> None:
        token, _, raw_id = callback.data.removeprefix(CATEGORY_PREFIX).partition(":")
        draft = await state.get_data()
        if token != draft.get("category_token") or not raw_id.isascii() or not raw_id.isdecimal():
            await callback.answer("Эта кнопка уже не действует.")
            return
        category_id = int(raw_id)
        try:
            with closing(DB(db_path)) as db:
                found = any(row["id"] == category_id for row in db.list_categories())
        except sqlite3.Error:
            log.exception("Не удалось проверить категорию вакансии")
            await callback.answer("Не удалось проверить категорию. Нажмите ещё раз.")
            return
        if not found:
            await callback.answer("Категория недоступна. Выберите другую.")
            return
        await callback.answer()
        await state.update_data(category_id=category_id)
        await state.set_state(EmployerVacancy.title_salary)
        await callback.message.answer(TITLE_PROMPT)

    @router.callback_query(F.data.startswith(CATEGORY_PREFIX))
    async def stale_category(callback: CallbackQuery) -> None:
        await callback.answer("Эта кнопка уже не действует. Начать заново: /hire")

    @router.message(EmployerVacancy.category, text_input)
    async def category_text(message: Message) -> None:
        await message.answer("Выберите категорию кнопкой под предыдущим сообщением.")

    @router.message(EmployerVacancy.title_salary, text_input)
    async def title_salary(message: Message, state: FSMContext) -> None:
        value = message.text.strip()
        title, _, salary = value.partition("\n" if "\n" in value else ",")
        if not title.strip() or not salary.strip():
            await message.answer(TITLE_PROMPT)
            return
        await state.update_data(title=title.strip(), salary=salary.strip())
        await state.set_state(EmployerVacancy.description)
        await message.answer("Расскажите коротко: что нужно делать, где и когда? До 600 символов.")

    @router.message(EmployerVacancy.description, text_input)
    async def description(message: Message, state: FSMContext) -> None:
        value = message.text.strip()
        if not 1 <= len(value) <= 600:
            await message.answer("Нужно непустое описание до 600 символов. Пришлите его ещё раз.")
            return
        await state.update_data(description=value)
        await state.set_state(EmployerVacancy.contact)
        await message.answer(CONTACT_PROMPT)

    @router.message(EmployerVacancy.contact, text_input)
    async def contact(message: Message, state: FSMContext) -> None:
        value = message.text.strip()
        if not _valid_contact(value):
            await message.answer(CONTACT_PROMPT)
            return
        draft = await state.get_data()
        try:
            with closing(DB(db_path)) as db:
                vacancy_id = db.submit_employer_vacancy(
                    employer_id=draft["employer_id"],
                    category_id=draft["category_id"],
                    title=draft["title"],
                    salary=draft["salary"],
                    description=draft["description"],
                    contact_info=value,
                )
        except sqlite3.Error:
            log.exception("Не удалось сохранить вакансию работодателя")
            await message.answer("Не удалось сохранить вакансию. Пришлите контакт ещё раз или начните заново: /hire.")
            return
        await state.clear()
        try:
            await message.answer(SUBMITTED)
        finally:
            if admin_id is not None:
                await notify_admin(message.bot, db_path, admin_id, vacancy_id)

    return router
