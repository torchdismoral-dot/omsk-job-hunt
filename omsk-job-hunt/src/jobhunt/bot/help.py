from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import BotCommand, CallbackQuery, Message

from ..config import Settings
from .keyboards import MENU_BUTTON_LABEL, menu_reply_keyboard

USER_COMMANDS = (
    ("start", "начать настройку или открыть меню"),
    ("top", "вакансии: по дате, по ЗП, по близости"),
    ("settings", "настройки: город, сферы, стоп-слова, ЗП"),
    ("subscribe", "включить рассылку новых вакансий"),
    ("unsubscribe", "выключить рассылку"),
    ("stop_digest", "переключить рассылку"),
    ("donate", "поддержать проект в Telegram Stars"),
    ("cancel", "отменить текущую настройку"),
    ("help", "этот список"),
)
ADMIN_COMMANDS = (
    ("refresh", "собрать вакансии сейчас"),
    ("stats", "статистика базы"),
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

    async def send_help(message: Message, user_id: int) -> None:
        await message.answer(help_text(is_admin(user_id)), reply_markup=menu_reply_keyboard())

    @router.message(Command("help"))
    async def help_command(message: Message) -> None:
        await send_help(message, message.from_user.id)

    @router.message(F.text == MENU_BUTTON_LABEL)
    async def menu_button(message: Message) -> None:
        await send_help(message, message.from_user.id)

    @router.callback_query(F.data == "help")
    async def help_button(callback: CallbackQuery) -> None:
        await callback.answer()
        await send_help(callback.message, callback.from_user.id)

    return router
