from __future__ import annotations

import logging
from datetime import datetime

from aiogram import Bot, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command
from aiogram.types import Message

log = logging.getLogger(__name__)

REFERRAL_DAYS = 7
REF_PREFIX = "ref_"


def parse_referrer(args: str | None, user_id: int) -> int | None:
    """id пригласившего из deep link ref_<id>; себя и мусор не принимаем."""
    if not args or not args.startswith(REF_PREFIX):
        return None
    raw = args[len(REF_PREFIX):]
    if not raw.isdigit():
        return None
    inviter = int(raw)
    return None if inviter == user_id else inviter


def invite_link(bot_username: str, user_id: int) -> str:
    return f"https://t.me/{bot_username}?start={REF_PREFIX}{user_id}"


def reward_text(until: datetime) -> str:
    return (
        f"По твоей ссылке прошёл настройку новый пользователь: +{REFERRAL_DAYS} дней Premium. "
        f"Premium активен до {until:%Y-%m-%d}."
    )


def build_referral_router() -> Router:
    router = Router()

    @router.message(Command("invite"))
    async def invite(message: Message, bot: Bot) -> None:
        me = await bot.get_me()
        link = invite_link(me.username, message.from_user.id)
        await message.answer(
            "Приглашай друзей: когда друг пройдёт настройку по твоей ссылке, "
            f"ты получишь +{REFERRAL_DAYS} дней Premium.\n\n{link}"
        )

    return router


async def notify_inviter(bot: Bot, inviter: int, until: datetime) -> None:
    try:
        await bot.send_message(inviter, reward_text(until))
    except TelegramAPIError as error:
        log.info("не отправил награду пригласившему %s: %s", inviter, error)
