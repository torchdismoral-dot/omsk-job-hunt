from __future__ import annotations

import asyncio
import logging
import math
import os
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TypeVar

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject
from aiogram.types import LinkPreviewOptions, Message

from ..config import Settings
from ..db import DB
from ..telegram_reader import MonitorReader, Source, SourceError, normalize, parse_monitor_source

log = logging.getLogger(__name__)
INTERVAL = 60
MAX_SOURCES = 10
PAGE_SIZE = 50
# Keep intent and the desired work in the same clause, with only known modifiers.
_WORK = r"(?:работ[уаы]|подработк[уаи]|удаленк[уаи]|занятость|ваканси[юия])"
_MODIFIERS = (
    r"(?:(?:срочно|себе|любую|новую|разовую|временную|постоянную|вечернюю|"
    r"дневную|официальную|неполную|удаленн(?:ую|ой)|вечерней|временной) ){0,3}"
)
_INTENT = re.compile(
    rf"\b(?:ищу|нужн[ао]|(?:нахожусь )?в поиске|"
    rf"(?:подскажите|кто знает),? (?:где|как) (?:можно )?найти) "
    rf"{_MODIFIERS}{_WORK}\b"
)
_NEGATED = re.compile(r"\b(?:не|никогда не) (?:очень |особо |срочно )?$")
_THIRD_PARTY = re.compile(r"^\s+(?:для (?!себя\b)\w+|кому[- ]нибудь\b)")
_QUOTED = re.compile(r'«[^»]*»|“[^”]*”|"[^"]*"')
_CLAUSES = re.compile(r"[.!?;…\r\n]+|,\s*(?=(?:а|но|зато)\s)")
_RECRUITING = re.compile(
    r"\b(?:ищем (?:в команду|сотрудник\w*|работник\w*)|"
    r"требуется сотрудник\w*|откликайтесь|приглашаем на работу)\b"
)
NO_PREVIEW = LinkPreviewOptions(is_disabled=True)
HELP = (
    "/monitor search работа Омск — найти публичные группы\n"
    "/monitor add <источник> — включить мониторинг\n"
    "/monitor recent <источник> — до 5 совпадений из 100 последних сообщений\n"
    "/monitor list — включённые источники\n"
    "/monitor remove <источник> — отключить источник\n"
    "/monitor status — состояние мониторинга\n\n"
    "Источник: @группа или https://t.me/канал/123 для комментариев. "
    "Примеры совпадений: «ищу подработку», «нужна удалёнка», «где найти работу» "
    "в вопросе с «подскажите» или «кто знает». Проверка раз в 60 секунд."
)


class MonitorUnavailable(Exception):
    pass


class MonitorInputError(ValueError):
    pass


@dataclass(frozen=True)
class MonitorStatus:
    state: str
    pause: str
    read_error: str
    delivery_state: str
    last_poll: str | None
    interval: int
    source_limit: int
    sources: list[str]


@dataclass(frozen=True)
class SearchItem:
    title: str
    handle: str


@dataclass(frozen=True)
class RecentItem:
    text: str
    link: str


@dataclass(frozen=True)
class SourceChange:
    outcome: str
    message: str


T = TypeVar("T")


def is_monitor_command(text: str) -> bool:
    return bool(re.match(r"^\s*/monitor(?:@\w+)?(?:\s|$)", text, re.I))


def _matches(text: str) -> bool:
    for raw_clause in _CLAUSES.split(_QUOTED.sub(" … ", text)):
        clause = normalize(raw_clause)
        if _RECRUITING.search(clause):
            continue
        for match in _INTENT.finditer(clause):
            if not (_NEGATED.search(clause[:match.start()]) or _THIRD_PARTY.match(clause[match.end():])):
                return True
    return False


def _excerpt_text(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text[:limit] + "…" if len(text) > limit else text


def _excerpt(entry, limit: int) -> str:
    return f"{entry.link}\n{_excerpt_text(entry.text, limit)}"


def _client():
    from telethon import TelegramClient
    from telethon.sessions import SQLiteSession

    api_id = os.getenv("TELEGRAM_API_ID", "").strip()
    api_hash = os.getenv("TELEGRAM_API_HASH", "").strip()
    raw_path = os.getenv("TELEGRAM_SESSION_PATH", "").strip()
    if not re.fullmatch(r"[0-9]{1,10}", api_id) or not 1 <= int(api_id) <= 2**31 - 1 or not api_hash:
        raise MonitorUnavailable("Не настроены TELEGRAM_API_ID и TELEGRAM_API_HASH.")
    path = Path(raw_path)
    if not path.is_absolute():
        raise MonitorUnavailable("Укажи абсолютный TELEGRAM_SESSION_PATH к авторизованной .session.")
    path = path.resolve()
    project = Path(__file__).resolve().parents[3]
    checkout = next((p for p in (project, *project.parents) if (p / ".git").exists()), project)
    if path.is_relative_to(checkout) or path.suffix != ".session" or not path.is_file():
        raise MonitorUnavailable("Нужен существующий файл .session вне репозитория.")
    session = SQLiteSession(str(path))
    session.save_entities = False
    logger = logging.Logger("telegram-monitor-client")
    logger.addHandler(logging.NullHandler())
    try:
        return TelegramClient(session, int(api_id), api_hash, receive_updates=False,
                              flood_sleep_threshold=0, request_retries=0, connection_retries=0,
                              base_logger=logger)
    except BaseException:
        session.close()
        raise


class MonitorService:
    def __init__(self, db_path: str, bot: Bot | None = None):
        self.db_path = db_path
        self.bot = bot
        self.reader: MonitorReader | None = None
        self.lock = asyncio.Lock()
        self.pause_until = 0.0
        self.search_after = 0.0
        self.state = "Чтение Telegram ещё не запущено."
        self.read_error = ""
        self.delivery_state = "Уведомления ещё не отправлялись после запуска."
        self.last_poll: str | None = None

    async def db(self, method: str, *args):
        def call():
            db = DB(self.db_path)
            try:
                return getattr(db, method)(*args)
            finally:
                db.close()

        return await asyncio.to_thread(call)

    def _pause_message(self) -> str:
        seconds = math.ceil(self.pause_until - time.monotonic())
        return f"Telegram ограничил запросы. Пауза: ещё {seconds} с." if seconds > 0 else ""

    async def _read(self, action: Callable[[MonitorReader], Awaitable[T]]) -> T:
        from telethon import errors

        try:
            async with asyncio.timeout(25), self.lock:
                if pause := self._pause_message():
                    raise MonitorUnavailable(pause)
                if self.reader is None:
                    raise MonitorUnavailable(self.state)
                try:
                    return await action(self.reader)
                except errors.FloodError as exc:
                    self.pause_until = time.monotonic() + max(1, getattr(exc, "seconds", None) or INTERVAL)
                    raise MonitorUnavailable(self._pause_message()) from None
        except TimeoutError:
            raise MonitorUnavailable("Telegram не ответил вовремя. Попробуй позже.") from None

    async def list_sources(self) -> list[str]:
        return [row["label"] for row in await self.db("monitor_sources")]

    def _status_text_fields(self) -> tuple[str, str, str, str, str | None]:
        return self.state, self._pause_message(), self.read_error, self.delivery_state, self.last_poll

    async def status(self) -> MonitorStatus:
        sources = await self.list_sources()
        return MonitorStatus(*self._status_text_fields(), INTERVAL, MAX_SOURCES, sources)

    async def search(self, query: str) -> list[SearchItem]:
        query = query.strip()
        if not 2 <= len(query) <= 100:
            raise MonitorInputError("Укажи запрос от 2 до 100 символов: /monitor search работа Омск")

        async def search(reader: MonitorReader) -> list[tuple[str, str]]:
            now = time.monotonic()
            if now < self.search_after:
                raise MonitorUnavailable("Между поисковыми запросами подожди 15 секунд.")
            self.search_after = now + 15
            return await reader.search(query, 10)

        return [SearchItem(title[:100], handle) for title, handle in await self._read(search)]

    @staticmethod
    def _source(value: str) -> Source:
        try:
            return parse_monitor_source(value)
        except ValueError:
            raise MonitorInputError(
                "Укажи @группу или публичную ссылку на пост: https://t.me/канал/123."
            ) from None

    @staticmethod
    async def _resolve(reader: MonitorReader, source: Source):
        from telethon.errors import ChannelPrivateError, UsernameInvalidError, UsernameNotOccupiedError

        try:
            return await reader.resolve(source)
        except (ValueError, ChannelPrivateError, UsernameInvalidError, UsernameNotOccupiedError) as exc:
            # Telethon uses ValueError for handles that do not resolve.
            raise SourceError("public source could not be resolved") from exc

    async def recent(self, value: str) -> list[RecentItem]:
        source = self._source(value)

        async def history(reader: MonitorReader):
            return await reader.messages(await self._resolve(reader, source), limit=100)

        entries = [entry for entry in await self._read(history) if entry.link and _matches(entry.text)][:5]
        return [RecentItem(_excerpt_text(entry.text, 350), entry.link) for entry in entries]

    @staticmethod
    def _outcome_message(outcome: str, label: str) -> str:
        return {
            "added": f"Мониторинг включён: {label}. Старые сообщения не вызовут уведомлений.",
            "exists": "Этот источник уже включён. Курсор не сброшен.",
            "full": f"Достигнут лимит источников ({MAX_SOURCES}). Сначала отключи один из них.",
        }[outcome]

    async def _add_group(self, source: Source) -> SourceChange:
        if self.bot is None:
            raise MonitorUnavailable("Бот не подключён к мониторингу.")
        try:
            chat = await self.bot.get_chat(source.label)
            member = await self.bot.get_chat_member(chat.id, self.bot.id)
        except TelegramBadRequest:
            raise MonitorInputError(
                "Не нашёл публичную группу. Добавь @omwork_bot в группу и повтори."
            ) from None
        if chat.type not in {"group", "supergroup"}:
            raise MonitorInputError("Бот читает только группы, не каналы.")
        if member.status not in {"member", "administrator"}:
            raise MonitorInputError("Бот не состоит в этой группе. Добавь @omwork_bot и повтори.")
        if not (await self.bot.get_me()).can_read_all_group_messages:
            raise MonitorInputError(
                "В BotFather выключи Privacy Mode: /setprivacy → Disable. "
                "Потом удали бота из группы и добавь заново."
            )
        outcome = await self.db("monitor_add", source.label, chat.id, None, 0, MAX_SOURCES)
        return SourceChange(outcome, self._outcome_message(outcome, source.label))

    async def add(self, value: str) -> SourceChange:
        source = self._source(value)
        if source.post_id is None:
            return await self._add_group(source)
        if self.reader is None:
            raise MonitorUnavailable(self.state)

        async def snapshot(reader: MonitorReader) -> str:
            target = await self._resolve(reader, source)
            entries = await reader.messages(target, limit=1)
            cursor = entries[0].id if entries else 0
            return await self.db("monitor_add", source.label, target.peer_id, source.post_id,
                                 cursor, MAX_SOURCES)

        outcome = await self._read(snapshot)
        return SourceChange(outcome, self._outcome_message(outcome, source.label))

    async def remove(self, value: str) -> SourceChange:
        source = self._source(value)
        if await self.db("monitor_remove", source.label):
            return SourceChange("removed", f"Мониторинг отключён: {source.label}")
        return SourceChange("not_found", "Этот источник не включён. Проверь /monitor list.")

    async def command(self, raw: str) -> str:
        parts = raw.split(maxsplit=1)
        if not parts:
            return HELP
        action = parts[0].lower()
        arg = parts[1] if len(parts) == 2 else ""
        try:
            if action == "search":
                results = await self.search(arg)
                return "\n".join(f"{item.title} — https://t.me/{item.handle}" for item in results) or (
                    "Публичных групп по запросу не найдено. Попробуй другой запрос."
                )
            if action == "status" and not arg:
                *lines, last_poll = self._status_text_fields()
                lines += [f"Последний успешный опрос (UTC): {last_poll or '—'}.",
                          f"Интервал опроса: {INTERVAL} с."]
                return "\n".join(line for line in lines if line)
            if action == "list" and not arg:
                return "\n".join(await self.list_sources()) or "Нет включённых источников."
            if arg:
                if action == "add":
                    return (await self.add(arg)).message
                if action == "remove":
                    return (await self.remove(arg)).message
                if action == "recent":
                    items = await self.recent(arg)
                    return "\n\n".join(f"{item.link}\n{item.text}" for item in items) or (
                        "В последних сообщениях совпадений нет."
                    )
        except MonitorInputError as exc:
            return str(exc)
        return HELP

    async def _deliver(self, bot: Bot, admin_id: int, excerpt: str) -> None:
        try:
            async with asyncio.timeout(15):
                await bot.send_message(admin_id, "Новое совпадение\n" + excerpt,
                                       parse_mode=None, link_preview_options=NO_PREVIEW)
        except Exception as exc:
            self.delivery_state = "Была ошибка доставки. Повтора не будет; проверь /monitor recent."
            log.warning("Ошибка доставки мониторинга: %s", type(exc).__name__)
        else:
            if not self.delivery_state.startswith("Была ошибка"):
                self.delivery_state = "Уведомления отправляются."

    async def group_message(self, message: Message, admin_id: int) -> None:
        if self.bot is None or not message.text:
            return
        rows = await self.db("monitor_sources")
        row = next((r for r in rows if r["post_id"] is None and r["peer_id"] == message.chat.id), None)
        if row is None:
            return
        claimed = await self.db("monitor_advance", row["activation_id"], row["peer_id"],
                                message.message_id, _matches(message.text))
        if not claimed or not await self.db("monitor_active", row["activation_id"]):
            return
        link = f"https://t.me/{row['label'].removeprefix('@')}/{message.message_id}"
        await self._deliver(self.bot, admin_id, f"{link}\n{_excerpt_text(message.text, 700)}")

    async def poll_once(self, bot: Bot, admin_id: int) -> None:
        failures = 0
        rows = await self.db("monitor_sources")
        for row in rows:
            if row["post_id"] is None:
                continue
            if self._pause_message():
                break

            async def read_page(reader):
                target = await reader.resolve(parse_monitor_source(row["label"]))
                if target.peer_id != row["peer_id"]:
                    raise MonitorUnavailable("Изменился идентификатор источника.")
                return await reader.messages(target, limit=PAGE_SIZE, after=row["cursor"])

            try:
                entries = await self._read(read_page)
            except Exception as exc:
                failures += 1
                log.warning("Ошибка чтения источника мониторинга: %s", type(exc).__name__)
                continue
            for entry in entries:
                claimed = await self.db("monitor_advance", row["activation_id"], row["peer_id"],
                                        entry.id, bool(entry.link) and _matches(entry.text))
                if not claimed or not await self.db("monitor_active", row["activation_id"]):
                    continue
                await self._deliver(bot, admin_id, _excerpt(entry, 700))
        self.read_error = f"Не удалось прочитать источников: {failures}." if failures else ""
        if not failures and not self._pause_message():
            self.last_poll = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime())

    async def run(self, bot: Bot, admin_id: int | None) -> None:
        if not admin_id:
            self.state = "Мониторинг выключен: не задан администратор."
            return
        client = None
        try:
            client = _client()
            async with asyncio.timeout(25):
                await client.connect()
                if not await client.is_user_authorized() or await client.is_bot():
                    raise MonitorUnavailable("Нужна авторизованная сессия пользовательского аккаунта Telegram.")
            self.reader = MonitorReader(client)
            self.state = "Чтение Telegram подключено."
            while True:
                try:
                    await self.poll_once(bot, admin_id)
                except Exception as exc:
                    self.read_error = "Ошибка цикла мониторинга. Следующая попытка по расписанию."
                    log.warning("Ошибка цикла мониторинга: %s", type(exc).__name__)
                await asyncio.sleep(INTERVAL)
        except MonitorUnavailable as exc:
            self.state = str(exc)
        except Exception as exc:
            self.state = "Не удалось открыть сессию Telegram. Проверь настройки и перезапусти приложение."
            log.warning("Ошибка подключения мониторинга: %s", type(exc).__name__)
        finally:
            self.reader = None
            if client is not None:
                try:
                    async with asyncio.timeout(10):
                        await client.disconnect()
                except Exception as exc:
                    log.warning("Ошибка закрытия сессии мониторинга: %s", type(exc).__name__)


def build_monitor_router(settings: Settings, service: MonitorService) -> Router:
    router = Router()
    router.message.filter(F.chat.type == "private")

    @router.message(Command("monitor"))
    async def monitor_command(message: Message, command: CommandObject) -> None:
        if not message.from_user or not (message.from_user.id == settings.admin_id == message.chat.id):
            return
        try:
            answer = await service.command((command.args or "").strip())
        except MonitorUnavailable as exc:
            answer = str(exc)
        except Exception as exc:
            log.warning("Ошибка команды мониторинга: %s", type(exc).__name__)
            answer = "Не удалось выполнить команду. Проверь публичность источника и /monitor status."
        await message.answer(answer, parse_mode=None, link_preview_options=NO_PREVIEW)

    return router


def build_monitor_group_router(settings: Settings, service: MonitorService) -> Router:
    router = Router()
    router.message.filter(F.chat.type.in_({"group", "supergroup"}), F.text)

    @router.message()
    async def group_message(message: Message) -> None:
        if settings.admin_id is None:
            return
        try:
            await service.group_message(message, settings.admin_id)
        except Exception as exc:
            log.warning("Ошибка сообщения группы мониторинга: %s", type(exc).__name__)

    return router
