from __future__ import annotations

import asyncio
import logging
import os
import sys
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from aiogram import BaseMiddleware, Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiogram.exceptions import TelegramNetworkError
from aiogram.fsm.storage.memory import SimpleEventIsolation
from aiogram.methods import GetUpdates
from aiogram.types import (
    BotCommandScopeChat,
    MenuButtonCommands,
    MenuButtonWebApp,
    Update,
    WebAppInfo,
)
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from ..config import (
    DEFAULT_POLLING_TIMEOUT,
    Settings,
    load_config,
    load_dotenv,
)
from ..db import DB, persistence_warning
import html

from ..collectors.kwork import category_for_source
from ..pipeline import refresh
from ..web.server import ApiDeps, start_webapp, stop_webapp
from .digest import send_digests
from .employer import EmployerVacancy
from .handlers import build_router
from .help import commands_for
from .keyboards import SHUTTER_BUTTON_TEXT
from .reminders import reminders_job
from .saved_searches import saved_searches_job
from .manual_reply import REPLY_PROMPT
from .moderation import Moderation
from .monitor import MonitorService, is_monitor_command
from .storage import SQLiteStorage

RETRY_SECONDS = 15.0
DIGEST_MINUTE = 5
SAVED_PUSH_HOUR = 10
FREELANCE_PUSH_HOUR = 9
FREELANCE_PUSH_MINUTE = 35
FREELANCE_PAGE = 5
BOT_TZ = ZoneInfo("Asia/Omsk")
log = logging.getLogger(__name__)

# Одна коллекция за раз: автосбор на старте, планировщик и /refresh не должны
# выкачивать площадки параллельно.
_refresh_lock = asyncio.Lock()


def setup_logging(path: str | None = None) -> None:
    """stdout — основной поток логов: PaaS (Amvera, Docker) собирает их оттуда.

    Файл пишем дополнительно и только если он открывается; на read-only ФС
    это не должно ронять бота. Пустая строка в JOBHUNT_LOG_FILE отключает файл.
    """
    if path is None:
        path = os.environ.get("JOBHUNT_LOG_FILE", "bot.log")
    handlers: list[logging.Handler] = []
    # pythonw (Планировщик Windows) оставляет оба потока пустыми.
    stream = sys.stdout if sys.stdout is not None else sys.stderr
    if stream is not None:
        handlers.append(logging.StreamHandler(stream))
    if path:
        try:
            handlers.append(logging.FileHandler(path, encoding="utf-8"))
        except OSError as error:
            logging.getLogger(__name__).warning(
                "файл лога %s недоступен (%s), пишу только в stdout", path, error
            )
    if not handlers:
        handlers.append(logging.NullHandler())
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=handlers,
        force=True,
    )


def next_digest_at(
    hour: int, minute: int, period_hours: int, now: datetime | None = None
) -> datetime:
    """Ближайший слот дайджеста на сетке от фиксированной точки отсчёта.

    Сетка не зависит от момента запуска: перезапуск не сдвигает слот вперёд.
    """
    now = now or datetime.now(BOT_TZ)
    anchor = datetime(2024, 1, 1, hour, minute, tzinfo=BOT_TZ)
    period = timedelta(hours=period_hours)
    steps = -((anchor - now) // period)
    return anchor + max(steps, 0) * period


def describe_update(update: Update) -> str:
    if update.message is not None:
        message = update.message
        if is_monitor_command(message.text or ""):
            return f"message chat={message.chat.id} monitor input (redacted)"
        command = (message.text or "").split(maxsplit=1)
        if (command and command[0].split("@", 1)[0] == "/reply") or (
            message.reply_to_message and message.reply_to_message.text == REPLY_PROMPT
        ):
            return f"message chat={message.chat.id} manual reply input (redacted)"
        return f"message chat={message.chat.id} text={message.text!r}"
    if update.callback_query is not None:
        query = update.callback_query
        return f"callback chat={query.message.chat.id if query.message else query.from_user.id} data={query.data!r}"
    return f"update type={update.event_type}"


class LogUpdates(BaseMiddleware):
    async def __call__(self, handler, event: Update, data):
        message = event.message
        # FSM middleware заполняет raw_state до логирования обновления.
        if (
            message is not None
            and message.chat.type == "private"
            and data.get("raw_state") in EmployerVacancy.__all_states_names__
        ):
            description = f"message chat={message.chat.id} employer input (redacted)"
        elif (
            message is not None
            and message.chat.type == "private"
            and data.get("raw_state") == Moderation.reason.state
        ):
            description = f"message chat={message.chat.id} moderation input (redacted)"
        else:
            description = describe_update(event)
        log.info("входящее: %s", description)
        return await handler(event, data)


async def poll_forever(
    bot: Bot,
    dispatcher: Dispatcher,
    delay: float = RETRY_SECONDS,
    polling_timeout: int = DEFAULT_POLLING_TIMEOUT,
    *,
    close_bot_session: bool = True,
) -> None:
    """Бесконечный polling: сетевые сбои переживаем ретраями, процесс не роняем."""
    options = {} if close_bot_session else {"close_bot_session": False}
    while True:
        try:
            await dispatcher.start_polling(bot, polling_timeout=polling_timeout, **options)
            return
        except TelegramNetworkError as error:
            logging.warning("Telegram недоступен (%s), повтор через %.0f с", error, delay)
            await asyncio.sleep(delay)


async def refresh_job(
    settings: Settings,
    db_path: str,
    refresh_fn=refresh,
    freelance_only: bool = False,
) -> dict | None:
    """Ежедневное обновление базы вакансий."""

    def run_refresh():
        # SQLite-соединение живёт в том же потоке, где и работа с ним
        db = DB(db_path)
        try:
            return refresh_fn(settings, db, freelance_only=freelance_only)
        finally:
            db.close()

    try:
        async with _refresh_lock:
            stats = await asyncio.to_thread(run_refresh)
        log.info("база обновлена: %s", stats)
        return stats
    except Exception:
        log.exception("обновление базы не удалось")
        return None


BOOTSTRAP_DELAY = 10.0
BOOTSTRAP_ATTEMPTS = 3
BOOTSTRAP_RETRY_DELAY = 60.0


async def ensure_database(
    settings: Settings,
    db_path: str,
    refresh_fn=refresh,
    delay: float = BOOTSTRAP_DELAY,
    attempts: int = BOOTSTRAP_ATTEMPTS,
    retry_delay: float = BOOTSTRAP_RETRY_DELAY,
) -> dict | None:
    """Пустая база после старта или redeploy — наполняем сразу, не ждём 09:00.

    Иначе первые сутки после деплоя бот показывал бы «пусто» всем подряд.
    Повторы нужны потому, что источники могут отказать выборочно: пустой
    результат первого прогона обычно значит именно это, а не отсутствие
    вакансий.
    """

    def count() -> int:
        db = DB(db_path)
        try:
            return db.count()
        finally:
            db.close()

    total = await asyncio.to_thread(count)
    if total:
        log.info("вакансий в базе: %d — немедленный сбор не нужен", total)
        return None
    log.warning("база пуста (%s) — запускаю сбор через %.0f с", db_path, delay)
    await asyncio.sleep(delay)
    stats = None
    for attempt in range(1, attempts + 1):
        stats = await refresh_job(settings, db_path, refresh_fn)
        if stats and stats.get("total"):
            return stats
        if attempt < attempts:
            log.warning(
                "после попытки %d база пуста — повтор через %.0f с", attempt, retry_delay
            )
            await asyncio.sleep(retry_delay)
    return stats


async def digest_job(bot: Bot, settings: Settings, db_path: str, refresh_fn=refresh) -> int:
    """Обновляет базу и рассылает новое. Молчит, если новых нет."""
    await refresh_job(settings, db_path, refresh_fn)
    db = DB(db_path)
    try:
        sent = await send_digests(bot, db, settings)
        log.info("дайджест: отправлено вакансий %s", sent)
        return sent
    finally:
        db.close()


def _freelance_money(vacancy) -> str:
    if vacancy.salary_from:
        return f"от {vacancy.salary_from:,}".replace(",", " ") + " ₽"
    return "Бюджет не указан"


async def freelance_digest_job(bot: Bot, settings: Settings, db_path: str) -> int:
    """Утренний пуш новых заказов фриланса по категориям пользователя.

    Раз в день (Алексей: пуши по фрилансу — только раз): краткий список,
    дальше — в раздел /freelance или в шторку.
    """
    db = DB(db_path)
    try:
        sent_total = 0
        for user_id in db.freelance_recipients():
            categories, _ = db.freelance_prefs(user_id)
            wanted = set(categories)
            orders = [
                order for order in db.unsent_freelance(user_id)
                if not order.red_flags and category_for_source(order.source_id) in wanted
            ]
            if not orders:
                continue
            window = orders[:FREELANCE_PAGE]
            lines = ["🧰 <b>Новые заказы фриланса</b>", ""]
            for index, order in enumerate(window, start=1):
                price = _freelance_money(order)
                lines.append(f"<b>{index}. {html.escape(order.title)}</b>")
                lines.append(f"{html.escape(price)} — {order.url}")
            extra = len(orders) - len(window)
            if extra > 0:
                lines.append("")
                lines.append(f"…и ещё {extra}: /freelance")
            try:
                await bot.send_message(
                    user_id, "\n".join(lines),
                    disable_web_page_preview=True,
                )
                db.mark_freelance_sent([o.key for o in window], user_id)
                sent_total += len(window)
            except Exception:
                log.exception("фриланс-пуш для %s не ушёл", user_id)
        log.info("фриланс-пуш: отправлено заказов %s", sent_total)
        return sent_total
    finally:
        db.close()


class ThrottledSession(AiohttpSession):
    """AiohttpSession с паузой между опросами getUpdates.

    Cloudflare Worker не переносит long poll: запрос, живущий дольше ~4 с, он
    дублирует, и Telegram отвечает 409 Conflict (измерено с телефона: timeout=0
    -> 200 за 0.4 с, timeout>=2 -> 409 через 4.5 с). Поэтому через reverse-proxy
    поллим короткими запросами (polling_timeout=0), но с паузой: без неё вышло
    бы 2-3 запроса в секунду, и дневной лимит Worker (100 000 запросов) сгорал
    бы за полдня. poll_delay=0 (по умолчанию) — обычное поведение aiogram.
    """

    def __init__(self, *args, poll_delay: float = 0.0, **kwargs):
        super().__init__(*args, **kwargs)
        self.poll_delay = poll_delay
        self._poll_not_before = 0.0

    async def make_request(self, bot, method, *args, **kwargs):
        throttled = self.poll_delay > 0 and isinstance(method, GetUpdates)
        if throttled:
            wait = self._poll_not_before - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
        try:
            return await super().make_request(bot, method, *args, **kwargs)
        finally:
            # и после ошибки ждём паузу: иначе ретраи пошли бы шквалом
            if throttled:
                self._poll_not_before = time.monotonic() + self.poll_delay


def build_session(settings: Settings) -> AiohttpSession:
    """Сессия aiogram: база API из TELEGRAM_PROXY, пауза опроса из TELEGRAM_POLL_DELAY.

    Cloudflare Worker — HTTP-эндпоинт, а не CONNECT-прокси: aiohttp с `proxy=`
    туннелирует api.telegram.org:443 и получает от воркера 400 (проверено).
    Воркер же отдаёт путь {base}/bot{token}/{method} один в один, поэтому
    подменяем базу API, а не транспорт.
    """
    base = settings.telegram_proxy
    if base:
        log.info("Bot API через reverse-proxy: %s", base)
        session = ThrottledSession(
            api=TelegramAPIServer.from_base(base), poll_delay=settings.poll_delay
        )
    else:
        session = ThrottledSession(poll_delay=settings.poll_delay)
    if settings.poll_delay:
        log.info("пауза между опросами getUpdates: %.2f с", settings.poll_delay)
    return session


def build_bot(token: str, settings: Settings) -> Bot:
    """Бот с сессией из build_session; parse_mode=HTML — как до появления прокси.

    Превью ссылок выключено глобально: выдача и дайджест шлют ссылки кнопками.
    """
    return Bot(
        token=token,
        session=build_session(settings),
        default=DefaultBotProperties(parse_mode="HTML", link_preview_is_disabled=True),
    )


async def bot_username(bot: Bot) -> str | None:
    """Нужен для ссылки приглашения; без неё бот работает, просто ссылку не отдаём."""
    try:
        return (await bot.get_me()).username
    except Exception:
        log.exception("не удалось узнать username бота")
        return None


async def publish_bot_menu(bot: Bot, settings: Settings) -> None:
    """Команды в меню Telegram и синяя кнопка WebApp слева от поля ввода.

    Админские команды видны только администратору: для него отдельный scope по chat_id.
    Ошибка Telegram здесь не должна ронять запуск, поэтому не пробрасываем.
    """
    try:
        await bot.set_my_commands(commands_for(is_admin=False))
        if settings.admin_id:
            await bot.set_my_commands(
                commands_for(is_admin=True),
                scope=BotCommandScopeChat(chat_id=settings.admin_id),
            )
        if settings.webapp.url:
            await bot.set_chat_menu_button(
                menu_button=MenuButtonWebApp(
                    text=SHUTTER_BUTTON_TEXT,
                    web_app=WebAppInfo(url=settings.webapp.url),
                )
            )
        else:
            await bot.set_chat_menu_button(menu_button=MenuButtonCommands())
    except Exception:
        log.exception("не удалось опубликовать меню бота")


async def run_monitor(bot: Bot, service: MonitorService, admin_id: int | None) -> None:
    try:
        await service.run(bot, admin_id)
    except Exception:
        # Не выводим детали исключения: они могут содержать путь к сессии или запрос.
        log.error("фоновый мониторинг Telegram остановился из-за ошибки")


async def main() -> None:
    load_dotenv()
    setup_logging()
    settings = load_config(os.environ.get("JOBHUNT_CONFIG", "config.yaml"))
    token = os.environ.get("BOT_TOKEN")
    if not token:
        raise SystemExit("BOT_TOKEN не задан: положи его в .env")
    bot = build_bot(token, settings)
    fsm_path = os.environ.get("JOBHUNT_FSM_DB", "fsm.db")
    dispatcher = Dispatcher(
        storage=SQLiteStorage(fsm_path), events_isolation=SimpleEventIsolation(),
    )
    dispatcher.update.outer_middleware(LogUpdates())
    db_path = os.environ.get("JOBHUNT_DB", "jobhunt.db")
    log.info("база вакансий: %s", db_path)
    warning = persistence_warning(db_path)
    if warning:
        log.warning(warning)
    monitor_service = MonitorService(db_path, bot)
    dispatcher.include_router(build_router(settings, db_path, monitor_service=monitor_service))

    scheduler = AsyncIOScheduler(timezone=BOT_TZ)
    scheduler.add_job(
        refresh_job,
        "cron",
        hour=settings.refresh_hour,
        minute=0,
        args=[settings, db_path],
        coalesce=True,
        max_instances=1,
        misfire_grace_time=3600,
    )
    scheduler.add_job(
        digest_job,
        "interval",
        hours=settings.digest_hours,
        start_date=next_digest_at(settings.refresh_hour, DIGEST_MINUTE, settings.digest_hours),
        args=[bot, settings, db_path],
        coalesce=True,
        max_instances=1,
        misfire_grace_time=3600,
    )
    scheduler.add_job(
        reminders_job,
        "interval",
        hours=1,
        args=[bot, db_path],
        coalesce=True,
        max_instances=1,
        misfire_grace_time=600,
    )
    scheduler.add_job(
        saved_searches_job,
        "cron",
        hour=SAVED_PUSH_HOUR,
        minute=0,
        args=[bot, db_path],
        coalesce=True,
        max_instances=1,
        misfire_grace_time=3600,
    )
    scheduler.add_job(
        refresh_job,
        "interval",
        hours=settings.freelance_refresh_hours,
        args=[settings, db_path, refresh, True],
        coalesce=True,
        max_instances=1,
        misfire_grace_time=1800,
    )
    scheduler.add_job(
        freelance_digest_job,
        "cron",
        hour=settings.freelance_push_hour,
        minute=FREELANCE_PUSH_MINUTE,
        args=[bot, settings, db_path],
        coalesce=True,
        max_instances=1,
        misfire_grace_time=3600,
    )
    scheduler.start()
    log.info(
        "обновление базы ежедневно в %02d:00, дайджест каждые %d ч",
        settings.refresh_hour,
        settings.digest_hours,
    )
    background: set[asyncio.Task] = set()
    bootstrap = asyncio.create_task(ensure_database(settings, db_path))
    background.add(bootstrap)
    bootstrap.add_done_callback(background.discard)
    monitor_task = asyncio.create_task(
        run_monitor(bot, monitor_service, settings.admin_id), name="telegram-monitor"
    )
    runner = None
    try:
        # HTTP-сервер шторки стартует до polling: Amvera проверяет живость по порту,
        # а отказ поднять порт не должен оставлять бота без связи с Telegram.
        runner = await start_webapp(
            settings,
            ApiDeps(
                bot_token=token,
                settings=settings,
                db_path=db_path,
                bot_username=await bot_username(bot),
                bot=bot,
                monitor_service=monitor_service,
            ),
        )
        await publish_bot_menu(bot, settings)
        await poll_forever(
            bot, dispatcher, polling_timeout=settings.polling_timeout, close_bot_session=False
        )
    finally:
        monitor_task.cancel()
        await asyncio.gather(monitor_task, return_exceptions=True)
        try:
            await stop_webapp(runner)
        finally:
            await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
