from __future__ import annotations

import json
import logging
import os
from collections.abc import Mapping
from pathlib import Path

from aiohttp import web

from dataclasses import dataclass

from ..bot.monitor import MonitorService
from ..config import Settings
from . import api as api_module
from .meta import build_meta

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class ApiDeps:
    """Всё, что нужно JSON API: токен для проверки initData, настройки и путь к базе."""

    bot_token: str
    settings: Settings
    db_path: str
    bot_username: str | None = None
    bot: object | None = None
    monitor_service: MonitorService | None = None

STATIC_DIR = Path(__file__).resolve().parent / "static"

HEALTH_PATH = "/healthz"
MINIAPP_PATH = "/miniapp/"
INDEX_NAME = "index.html"
META_NAME = "meta.json"
# Белый список важнее «отдать всё, что лежит рядом»: в каталог не должно
# утекать ничего лишнего, даже если файл туда положат по ошибке.
PUBLIC_FILES = frozenset({INDEX_NAME, "app.js", "styles.css", "tailwind-config.js"})

API_ORIGIN = "https://omwork-moralcode.msk1.amvera.tech"

DEFAULT_PORT = 80
# Каталог статики живёт в app: AppKey вместо строки — aiohttp предупреждает о строковых ключах.
STATIC_KEY = web.AppKey("static_dir", Path)
# Amvera задаёт PORT и ждёт, что приложение слушает containerPort; локально
# 80 часто занят, поэтому WEBAPP_PORT имеет приоритет.
PORT_KEYS = ("WEBAPP_PORT", "PORT")

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    # Telegram кэширует шторку агрессивно: разметку и справочники не кэшируем.
    "Cache-Control": "no-store",
    "Content-Security-Policy": (
        "default-src 'self'; "
        "script-src 'self' 'unsafe-eval' https://telegram.org https://cdn.tailwindcss.com "
        "https://cdn.jsdelivr.net; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:; "
        f"connect-src 'self' {API_ORIGIN}"
    ),
}


def _file(request: web.Request, name: str) -> web.FileResponse:
    return web.FileResponse(request.app[STATIC_KEY] / name, headers=SECURITY_HEADERS)


def _missing(name: str) -> web.HTTPNotFound:
    return web.HTTPNotFound(text=f"нет такого файла: {name}")


async def healthz(request: web.Request) -> web.Response:
    """Живость контейнера: без базы и без диска, иначе healthcheck тяжёлый."""
    return web.json_response({"ok": True}, headers=SECURITY_HEADERS)


def readable_json(data) -> str:
    """ensure_ascii=False: подписи сфер читаются в отладке, а не как \\u041e\\u043c."""
    return json.dumps(data, ensure_ascii=False)


async def meta(request: web.Request) -> web.Response:
    """Справочники фильтров: один источник правды для чата и для шторки."""
    return web.json_response(build_meta(), headers=SECURITY_HEADERS, dumps=readable_json)


async def index(request: web.Request) -> web.FileResponse:
    return _file(request, INDEX_NAME)


async def static_file(request: web.Request) -> web.FileResponse:
    name = request.match_info["name"]
    if name not in PUBLIC_FILES:
        raise _missing(name)
    if not (request.app[STATIC_KEY] / name).is_file():
        raise _missing(name)
    return _file(request, name)


async def trailing_slash(request: web.Request) -> web.Response:
    """`/miniapp` без слэша — тот же экран: относительные пути статики целы."""
    raise web.HTTPMovedPermanently(MINIAPP_PATH)


def create_app(
    static_dir: Path | str | None = None,
    api: ApiDeps | None = None,
) -> web.Application:
    application = web.Application()
    application[STATIC_KEY] = Path(static_dir or STATIC_DIR)
    application.router.add_get(HEALTH_PATH, healthz)
    # Порядок регистрации важен: конкретные пути идут раньше {name}.
    application.router.add_get(MINIAPP_PATH, index)
    application.router.add_get(MINIAPP_PATH.rstrip("/"), trailing_slash)
    application.router.add_get(f"{MINIAPP_PATH}{META_NAME}", meta)
    application.router.add_get(f"{MINIAPP_PATH}{{name}}", static_file)
    if api is not None:
        api_module.register(
            application, api.bot_token, api.settings, api.db_path, api.bot_username, api.bot,
            monitor_service=api.monitor_service,
        )
    return application


def resolve_port(configured: int | None = None, env: Mapping[str, str] | None = None) -> int:
    """WEBAPP_PORT → PORT → порт из config.yaml → 80."""
    env = os.environ if env is None else env
    for key in PORT_KEYS:
        raw = str(env.get(key) or "").strip()
        if not raw:
            continue
        try:
            value = int(raw)
        except ValueError:
            log.warning("%s=%r не число — беру порт из конфига", key, raw)
            continue
        if 1 <= value <= 65535:
            return value
        log.warning("%s=%d вне диапазона портов — беру порт из конфига", key, value)
    if isinstance(configured, int) and 1 <= configured <= 65535:
        return configured
    return DEFAULT_PORT


async def start(
    port: int, host: str = "0.0.0.0", app: web.Application | None = None
) -> web.AppRunner:
    """Поднимает сервер. 0.0.0.0 обязателен: на localhost Amvera даёт 502."""
    runner = web.AppRunner(app or create_app(), handle_signals=False)
    await runner.setup()
    await web.TCPSite(runner, host, port).start()
    return runner


async def stop_webapp(runner: web.AppRunner | None) -> None:
    if runner is None:
        return
    try:
        await runner.cleanup()
    except Exception:  # остановка не должна мешать завершению polling
        log.exception("HTTP-сервер не остановился корректно")


async def start_webapp(settings: Settings, api: ApiDeps | None = None) -> web.AppRunner | None:
    """None, если Mini App выключен или порт не освободился: бот важнее шторки."""
    webapp = settings.webapp
    if not webapp.enabled:
        log.info("Mini App выключен в конфиге — HTTP-сервер не поднимаю")
        return None
    port = resolve_port(webapp.port)
    try:
        runner = await start(port, app=create_app(api=api))
    except OSError as error:
        log.error("HTTP-сервер на %d не поднялся (%s) — работаю только как бот", port, error)
        return None
    log.info(
        "Mini App слушает 0.0.0.0:%d%s (публичный адрес: %s)",
        port,
        webapp.path,
        webapp.url or "не задан",
    )
    if webapp.url and not webapp.url.startswith("https://"):
        log.warning(
            "WEBAPP_URL=%r без https — Telegram не откроет шторку", webapp.url
        )
    return runner
