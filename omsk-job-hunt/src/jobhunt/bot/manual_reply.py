from __future__ import annotations

import asyncio
import logging
import re
from urllib.parse import urlsplit

from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import (
    CopyTextButton,
    ForceReply,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    LinkPreviewOptions,
    Message,
)

from ..config import Settings
from ..db import DB

log = logging.getLogger(__name__)

REPLY_PROMPT = (
    "Вставь ссылку на сообщение и текст ответа. Ответь на этот запрос: "
    "в первой строке — публичная ссылка Telegram, со второй — текст отклика. "
    "Бот ничего не отправит за тебя."
)
REPLY_FORMAT = "Нужна публичная ссылка вида t.me/username/123 и текст отклика со второй строки."
DAILY_WARNING = 40
COPY_LIMIT = 256
PUBLIC_PATH = re.compile(r"/([a-z][a-z0-9_]{0,31})/([0-9]+)(?:/([0-9]+))?/?", re.I | re.ASCII)
# Telegram service routes, not public chats.
RESERVED_HANDLES = {"c", "s", "joinchat", "proxy", "socks", "share", "addlist", "iv", "login", "boost", "invoice"}


def _message_id(raw: str) -> str:
    value = raw.lstrip("0")
    if not value or len(value) > 10 or int(value) > 2**31 - 1:
        raise ValueError("Invalid Telegram message ID")
    return value


def normalize_public_message_link(raw: str) -> str:
    """Normalize public post, forum message and comment links without resolving them."""
    raw = raw.strip()
    if not raw or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in raw):
        raise ValueError("Invalid Telegram message link")
    url = urlsplit(raw if "://" in raw else "https://" + raw)
    path = PUBLIC_PATH.fullmatch(url.path)
    if (
        url.scheme not in {"http", "https"}
        or url.netloc.lower() != "t.me"
        or not path
        or "#" in raw
    ):
        raise ValueError("Expected a public t.me message link")

    handle, first, last = path.groups()
    handle = handle.lower()
    if handle in RESERVED_HANDLES:
        raise ValueError("Expected a public Telegram chat handle")
    message_id = _message_id(last or first)
    thread_id = _message_id(first) if last else None
    comment_id = None
    if "?" in raw:
        query = re.fullmatch(r"(comment|thread)=([0-9]+)", url.query)
        if query is None:
            raise ValueError("Invalid Telegram message query")
        key, value = query.groups()
        if key == "comment":
            comment_id = _message_id(value)
        elif thread_id is None:
            thread_id = _message_id(value)
        else:
            raise ValueError("Ambiguous Telegram thread ID")

    prefix = f"https://t.me/{handle}/"
    thread = f"{thread_id}/" if thread_id else ""
    comment = f"?comment={comment_id}" if comment_id else ""
    return f"{prefix}{thread}{message_id}{comment}"


def _target_key(link: str) -> str:
    # A message ID is unique within a chat; the topic ID is just navigation context.
    url = urlsplit(link)
    handle, *_, message_id = url.path.strip("/").split("/")
    return f"https://t.me/{handle}/{message_id}" + (f"?{url.query}" if url.query else "")


def is_reply_to_manual_prompt(message: Message, bot_id: int) -> bool:
    prompt = message.reply_to_message
    return bool(
        prompt
        and prompt.chat.id == message.chat.id
        and prompt.text == REPLY_PROMPT
        and prompt.from_user
        and prompt.from_user.is_bot
        and prompt.from_user.id == bot_id
    )


def _daily_status(count: int) -> str:
    status = f"Отмечено сегодня (Омск): {count} / {DAILY_WARNING}."
    if count >= DAILY_WARNING:
        status += f"\nВнимание: достигнут дневной ориентир — {DAILY_WARNING} откликов."
    return status


def _reply_stats(db_path: str, admin_id: int, link: str | None) -> str:
    db = DB(db_path)
    try:
        if link is None:
            return _daily_status(db.count_manual_replies(admin_id))
        inserted, count = db.mark_manual_reply_sent(admin_id, _target_key(link))
        result = "Отмечено как отправленное." if inserted else "Этот отклик уже был отмечен."
        return f"{result}\n{_daily_status(count)}"
    finally:
        db.close()


def build_manual_reply_router(settings: Settings, db_path: str) -> Router:
    router = Router()
    router.message.filter(F.chat.type == "private")

    def allowed(message: Message) -> bool:
        return bool(
            message.from_user
            and message.from_user.id == settings.admin_id == message.chat.id
        )

    @router.message(Command("reply"))
    async def manual_reply_command(message: Message, command: CommandObject) -> None:
        if not allowed(message):
            return
        args = (command.args or "").split(maxsplit=1)
        if not args:
            await message.answer(
                REPLY_PROMPT,
                reply_markup=ForceReply(force_reply=True, input_field_placeholder="Ссылка, затем текст"),
            )
            return
        if args == ["count"]:
            link = None
        elif len(args) == 2 and args[0] == "sent":
            try:
                link = normalize_public_message_link(args[1])
            except ValueError:
                await message.answer("Нужна публичная ссылка: /reply sent t.me/username/123")
                return
        else:
            await message.answer("Команды: /reply, /reply sent t.me/username/123, /reply count")
            return
        try:
            status = await asyncio.to_thread(_reply_stats, db_path, message.chat.id, link)
        except Exception:
            log.exception("не удалось прочитать или сохранить счётчик ручных откликов")
            await message.answer("Не удалось обновить или прочитать счётчик. Попробуй ещё раз.")
            return
        await message.answer(status)

    @router.message(allowed, lambda message, bot: is_reply_to_manual_prompt(message, bot.id),
                    ~F.text.startswith("/"))
    async def prepare_manual_reply(message: Message) -> None:
        first_line, _, draft = (message.text or "").partition("\n")
        draft = draft.strip()
        try:
            link = normalize_public_message_link(first_line)
        except ValueError:
            link = None
        if not link or not draft:
            await message.answer(REPLY_FORMAT + " Ответь ещё раз на исходный запрос бота.")
            return

        buttons = []
        if len(draft) <= COPY_LIMIT:
            buttons.append(InlineKeyboardButton(text="Скопировать текст", copy_text=CopyTextButton(text=draft)))
        buttons.append(InlineKeyboardButton(text="Открыть оригинал", url=link))
        caption = "Скопируй текст вручную. " if len(draft) > COPY_LIMIT else ""
        await message.answer(
            f"{caption}Открой оригинал, вставь текст и отправь вручную.\n"
            "После отправки отметь: /reply sent <ссылка на отправленный ответ>",
            parse_mode=None,
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[buttons]),
            link_preview_options=LinkPreviewOptions(is_disabled=True),
        )

    return router
