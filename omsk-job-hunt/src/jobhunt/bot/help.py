from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import BotCommand, CallbackQuery, Message

from ..config import Settings

USER_COMMANDS = (
    ("start", "начать настройку или открыть меню"),
    ("top", "вакансии: по дате, по ЗП, по близости"),
    ("direct", "прямые вакансии от работодателей в личном чате"),
    ("settings", "настройки: город, сферы, стоп-слова, ЗП"),
    ("subscribe", "включить рассылку новых вакансий"),
    ("unsubscribe", "выключить рассылку"),
    ("stop_digest", "переключить рассылку"),
    ("saved", "мои подборки: показать, удалить, сохранить текущие фильтры"),
    ("freelance", "заказы фриланса: Kwork и каналы, категории настраиваются"),
    ("donate", "поддержать проект в Telegram Stars"),
    ("invite", "пригласить друга: +7 дней Premium"),
    ("hire", "бесплатно подать вакансию на модерацию"),
    ("cancel", "отменить текущий диалог"),
    ("help", "этот список"),
)
ADMIN_COMMANDS = (
    ("refresh", "собрать вакансии сейчас"),
    ("stats", "статистика базы"),
    ("reply", "подготовить и отметить ручной отклик"),
    ("hire_pending", "вакансии на модерации"),
    ("monitor", "мониторинг Telegram: search, add, remove, recent, list, status"),
    ("test_ai", "проверить YandexGPT: тестовый запрос и время ответа"),
)


def commands_for(is_admin: bool) -> list[BotCommand]:
    pairs = USER_COMMANDS + (ADMIN_COMMANDS if is_admin else ())
    return [BotCommand(command=name, description=text) for name, text in pairs]


def help_text(is_admin: bool) -> str:
    lines = ["Команды OmWork:"]
    lines += [f"/{name} — {text}" for name, text in USER_COMMANDS]
    if is_admin:
        lines += ["", "Для администратора:"]
        lines += [f"/{name} — {text}" for name, text in ADMIN_COMMANDS]
    return "\n".join(lines)


def build_help_router(settings: Settings) -> Router:
    router = Router()

    def is_admin(user_id: int) -> bool:
        return settings.admin_id is not None and user_id == settings.admin_id

    @router.message(Command("help"))
    async def help_command(message: Message) -> None:
        private_admin = (
            message.chat.type == "private"
            and message.from_user is not None
            and is_admin(message.from_user.id)
        )
        await message.answer(help_text(private_admin))

    @router.callback_query(F.data == "help")
    async def help_button(callback: CallbackQuery) -> None:
        await callback.answer()
        if callback.message:
            private_admin = callback.message.chat.type == "private" and is_admin(callback.from_user.id)
            await callback.message.answer(help_text(private_admin))

    return router
