from __future__ import annotations

import json
import logging
import time
from collections.abc import Iterable

from aiogram.utils.web_app import check_webapp_signature, parse_webapp_init_data
from aiohttp import web

from ..config import Settings
from ..db import DB, UserSettings
from ..filters import matches_user
from ..ranker import rank

log = logging.getLogger(__name__)

API_PREFIX = "/api"
AUTH_PATH = f"{API_PREFIX}/auth"
VACANCIES_PATH = f"{API_PREFIX}/vacancies"
AUTH_HEADER_PREFIX = "tma "
# initData старше суток не принимаем: подпись вечная, а сессия шторки — нет.
MAX_AUTH_AGE_SECONDS = 24 * 60 * 60
VACANCIES_LIMIT = 50
DESCRIPTION_LIMIT = 600

TOKEN_KEY = web.AppKey("bot_token", str)
SETTINGS_KEY = web.AppKey("settings", Settings)
DB_PATH_KEY = web.AppKey("db_path", str)

CORS_HEADERS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type, Authorization",
    "Access-Control-Max-Age": "600",
}


def _json(data, status: int = 200) -> web.Response:
    return web.json_response(
        data, status=status, headers=CORS_HEADERS, dumps=lambda obj: json.dumps(obj, ensure_ascii=False)
    )


def _error(status: int, message: str) -> web.Response:
    return _json({"error": message}, status=status)


def verify_init_data(token: str, init_data: str, now: float | None = None) -> int | None:
    """user_id, если подпись верна и initData свежий; иначе None."""
    if not init_data or not check_webapp_signature(token, init_data):
        return None
    try:
        parsed = parse_webapp_init_data(init_data)
    except (TypeError, ValueError):
        return None
    if parsed.user is None:
        return None
    auth_date = parsed.auth_date.timestamp()
    current = time.time() if now is None else now
    if current - auth_date > MAX_AUTH_AGE_SECONDS:
        return None
    return int(parsed.user.id)


def bearer_init_data(request: web.Request) -> str | None:
    header = request.headers.get("Authorization", "")
    if not header.startswith(AUTH_HEADER_PREFIX):
        return None
    return header[len(AUTH_HEADER_PREFIX) :].strip() or None


def profile_json(prefs: UserSettings | None, user_id: int) -> dict:
    if prefs is None:
        return {"user_id": user_id, "registered": False}
    return {
        "user_id": user_id,
        "registered": True,
        "city": prefs.city,
        "remote": prefs.remote,
        "job_types": list(prefs.job_types),
        "stop_words": list(prefs.stop_words),
        "min_salary": prefs.min_salary,
        "digest_enabled": prefs.digest_enabled,
    }


def vacancy_json(vacancy) -> dict:
    description = (vacancy.description or "").strip()
    if len(description) > DESCRIPTION_LIMIT:
        description = description[: DESCRIPTION_LIMIT - 1].rstrip() + "…"
    return {
        "key": vacancy.key,
        "title": vacancy.title,
        "company": vacancy.company,
        "salary": {"from": vacancy.salary_from, "to": vacancy.salary_to, "currency": vacancy.currency},
        "city": vacancy.city,
        "is_remote": vacancy.is_remote,
        "published_at": vacancy.published_at,
        "url": vacancy.url,
        "description": description,
    }


def select_vacancies(vacancies: Iterable, prefs: UserSettings | None, home) -> list:
    pool = [vacancy for vacancy in vacancies if not vacancy.red_flags]
    if prefs is not None:
        pool = [vacancy for vacancy in pool if matches_user(vacancy, prefs)]
    return rank(pool, "date", home)[:VACANCIES_LIMIT]


async def auth(request: web.Request) -> web.Response:
    try:
        body = await request.json()
    except ValueError:
        return _error(400, "тело должно быть JSON")
    init_data = body.get("initData") if isinstance(body, dict) else None
    if not isinstance(init_data, str):
        return _error(400, "нужен initData")
    user_id = verify_init_data(request.app[TOKEN_KEY], init_data)
    if user_id is None:
        return _error(401, "подпись initData неверна или устарела")
    db = DB(request.app[DB_PATH_KEY])
    try:
        prefs = db.get_user_settings(user_id)
    finally:
        db.close()
    return _json({"ok": True, "profile": profile_json(prefs, user_id)})


async def vacancies(request: web.Request) -> web.Response:
    init_data = bearer_init_data(request)
    user_id = verify_init_data(request.app[TOKEN_KEY], init_data) if init_data else None
    if user_id is None:
        return _error(401, "нужен Authorization: tma <initData>")
    settings = request.app[SETTINGS_KEY]
    db = DB(request.app[DB_PATH_KEY])
    try:
        prefs = db.get_user_settings(user_id)
        chosen = select_vacancies(db.all(), prefs, settings.home)
    finally:
        db.close()
    return _json(
        {
            "user_id": user_id,
            "count": len(chosen),
            "items": [vacancy_json(vacancy) for vacancy in chosen],
        }
    )


async def preflight(request: web.Request) -> web.Response:
    return web.Response(status=204, headers=CORS_HEADERS)


def register(application: web.Application, bot_token: str, settings: Settings, db_path: str) -> None:
    application[TOKEN_KEY] = bot_token
    application[SETTINGS_KEY] = settings
    application[DB_PATH_KEY] = db_path
    application.router.add_post(AUTH_PATH, auth)
    application.router.add_get(VACANCIES_PATH, vacancies)
    application.router.add_route("OPTIONS", f"{API_PREFIX}/{{tail:.*}}", preflight)
