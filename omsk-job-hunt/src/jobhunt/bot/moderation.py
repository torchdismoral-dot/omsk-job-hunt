from __future__ import annotations

import logging
import sqlite3
from contextlib import closing
from secrets import token_hex

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from ..db import DB

log = logging.getLogger(__name__)
PREFIX = "hiremod:"
APPROVED = "Ваша вакансия одобрена и опубликована в /direct на 7 дней."
DIRECT = {"direct": "🏢 Прямой", "agency": "🤝 Агентство"}
EXPERIENCE = {"no": "✅ Без опыта", "yes": "❌ С опытом"}
FORMATS = {"remote": "🏠 Удаленка", "office": "🏢 Офис", "hybrid": "🔄 Гибрид"}
DECISIONS = {"approve": "✅ Одобрить", "reject": "❌ Отклонить"}


class Moderation(StatesGroup):
    employer_type = State()
    experience = State()
    work_format = State()
    decision = State()
    reason = State()


def _keyboard(prefix: str, choices: dict[str, str]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=label, callback_data=prefix + key)
        for key, label in choices.items()
    ]])


def _card(row: sqlite3.Row) -> str:
    return (
        f"Вакансия №{row['id']}\n"
        f"{row['title'][:350]} — {row['salary'][:350]}\n"
        f"Компания: {(row['company_name'] or 'не указана')[:250]}\n"
        f"Категория: {row['category_name'][:150]}\n\n"
        f"{row['description'][:600]}\n\nКонтакт: {row['contact_info'][:1000]}"
    )


async def notify_admin(bot: Bot, db_path: str, admin_id: int, vacancy_id: int) -> None:
    try:
        with closing(DB(db_path)) as db:
            row = db.get_employer_vacancy(vacancy_id)
        if row is not None and row["status"] == "pending":
            await bot.send_message(
                admin_id, _card(row), parse_mode=None,
                reply_markup=_keyboard(f"{PREFIX}start:", {str(vacancy_id): "🛠 Начать модерацию"}),
            )
    except (TelegramAPIError, sqlite3.Error) as error:
        log.warning("Не удалось уведомить администратора о вакансии %s: %s", vacancy_id, type(error).__name__)


def build_moderation_router(db_path: str, admin_id: int) -> Router:
    router = Router(name="hire_moderation")
    router.message.filter(F.chat.type == "private", F.chat.id == admin_id, F.from_user.id == admin_id)
    router.callback_query.filter(
        F.message.chat.type == "private", F.message.chat.id == admin_id, F.from_user.id == admin_id,
    )

    async def finish(message: Message, state: FSMContext, reason: str | None = None) -> None:
        draft = await state.get_data()
        vacancy_id = draft["vacancy_id"]
        try:
            with closing(DB(db_path)) as db:
                row = db.get_employer_vacancy(vacancy_id)
                if row is None:
                    changed = False
                elif reason is not None:
                    changed = db.reject_employer_vacancy(vacancy_id, reason)
                else:
                    changed = db.approve_employer_vacancy(
                        vacancy_id, is_direct_employer=draft["direct"] == "direct",
                        needs_experience=draft["experience"] == "yes", work_format=draft["format"],
                    )
        except sqlite3.Error as error:
            log.warning("Не удалось сохранить решение по вакансии %s: %s", vacancy_id, type(error).__name__)
            await message.answer("Не удалось сохранить решение. Попробуйте ещё раз.")
            return
        await state.clear()
        if not changed:
            await message.answer("Эта вакансия уже не ждёт модерации.")
            return
        text = APPROVED if reason is None else f"Ваша вакансия отклонена.\nПричина: {reason}"
        try:
            await message.bot.send_message(row["telegram_id"], text, parse_mode=None)
        except TelegramAPIError as error:
            log.warning("Не удалось уведомить работодателя по вакансии %s: %s", vacancy_id, type(error).__name__)
            await message.answer("Решение сохранено, но уведомление работодателю не доставлено.")
        else:
            await message.answer("Решение сохранено. Работодатель уведомлён.")

    @router.message(Command("hire_pending"))
    async def queue(message: Message) -> None:
        with closing(DB(db_path)) as db:
            rows = db.list_pending_employer_vacancies()
        if not rows:
            await message.answer("Нет вакансий на модерации.")
            return
        # Заголовки короткие, чтобы очередь помещалась в одно сообщение.
        markup = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(
                text=f"№{row['id']} · {row['title'][:45]}",
                callback_data=f"{PREFIX}start:{row['id']}",
            ),
        ] for row in rows])
        await message.answer("Вакансии на модерации:", reply_markup=markup)

    @router.message(StateFilter(*Moderation.__all_states__), Command("cancel"))
    async def cancel(message: Message, state: FSMContext) -> None:
        await state.clear()
        await message.answer("Модерация отменена. Вакансия осталась в очереди: /hire_pending.")

    @router.callback_query(F.data.regexp(r"^hiremod:start:[0-9]{1,19}$"))
    async def start(callback: CallbackQuery, state: FSMContext) -> None:
        vacancy_id = int(callback.data.rsplit(":", 1)[1])
        if vacancy_id > 2**63 - 1:
            await callback.answer("Вакансия не найдена.")
            return
        with closing(DB(db_path)) as db:
            row = db.get_employer_vacancy(vacancy_id)
        if row is None or row["status"] != "pending":
            await callback.answer("Эта вакансия уже не ждёт модерации.")
            return
        await callback.answer()
        token = token_hex(8)
        await state.set_data({"vacancy_id": vacancy_id, "review_token": token})
        await state.set_state(Moderation.employer_type)
        await callback.message.answer(
            f"{_card(row)}\n\nЭто прямой работодатель или агентство?", parse_mode=None,
            reply_markup=_keyboard(f"{PREFIX}{token}:direct:", DIRECT),
        )

    @router.callback_query(F.data.startswith(PREFIX))
    async def choose(callback: CallbackQuery, state: FSMContext) -> None:
        token, _, choice = callback.data.removeprefix(PREFIX).partition(":")
        step, _, value = choice.partition(":")
        draft = await state.get_data()
        current = await state.get_state()
        allowed = {
            Moderation.employer_type.state: ("direct", DIRECT),
            Moderation.experience.state: ("experience", EXPERIENCE),
            Moderation.work_format.state: ("format", FORMATS),
            Moderation.decision.state: ("decision", DECISIONS),
        }.get(current)
        if token != draft.get("review_token") or not allowed or step != allowed[0] or value not in allowed[1]:
            await callback.answer("Эта кнопка больше не действует.")
            return
        await callback.answer()
        message = callback.message
        if step == "direct":
            await state.update_data(direct=value)
            await state.set_state(Moderation.experience)
            await message.answer("Нужен ли опыт?", reply_markup=_keyboard(f"{PREFIX}{token}:experience:", EXPERIENCE))
        elif step == "experience":
            await state.update_data(experience=value)
            await state.set_state(Moderation.work_format)
            await message.answer("Формат работы?", reply_markup=_keyboard(f"{PREFIX}{token}:format:", FORMATS))
        elif step == "format":
            await state.update_data(format=value)
            await state.set_state(Moderation.decision)
            await message.answer(
                f"Вакансия №{draft['vacancy_id']}: {DIRECT[draft['direct']]} · "
                f"{EXPERIENCE[draft['experience']]} · {FORMATS[value]}\n\nОдобряем?",
                reply_markup=_keyboard(f"{PREFIX}{token}:decision:", DECISIONS),
            )
        elif value == "reject":
            await state.set_state(Moderation.reason)
            await message.answer(f"Почему отклоняем вакансию №{draft['vacancy_id']}? Напишите до 600 символов — отправлю работодателю.")
        else:
            await finish(message, state)

    @router.message(Moderation.reason, F.text, ~F.text.startswith("/"))
    async def rejection_reason(message: Message, state: FSMContext) -> None:
        reason = message.text.strip()
        if not 1 <= len(reason) <= 600:
            await message.answer("Пришлите непустую причину отказа до 600 символов.")
            return
        await finish(message, state, reason)

    return router
