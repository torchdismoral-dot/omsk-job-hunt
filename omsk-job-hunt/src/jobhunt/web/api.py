from __future__ import annotations

import json
import logging
import time
from collections.abc import Iterable
from dataclasses import dataclass, replace

from aiogram.utils.web_app import check_webapp_signature, parse_webapp_init_data
from aiohttp import web

from ..bot.keyboards import SALARY_CHOICES
from ..config import Settings
from ..db import DB, UserSettings
from ..filters import SPHERES, matches_user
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
MAX_MIN_SALARY = 1_000_000
DEFAULT_CITY = "Омск"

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


@dataclass(frozen=True)
class FeedFilters:
    """Фильтры шторки. None — поле не задано, действует значение из профиля."""

    spheres: tuple[str, ...] | None = None
    remote: bool | None = None
    min_salary: int | None = None

    @property
    def active(self) -> bool:
        return self.spheres is not None or self.remote is not None or self.min_salary is not None


class FilterError(ValueError):
    pass


def parse_bool(raw: str) -> bool:
    value = raw.strip().lower()
    if value in ("true", "1"):
        return True
    if value in ("false", "0"):
        return False
    raise FilterError("remote: ожидается true или false")


def parse_filters(query) -> FeedFilters:
    """sphere=it,support (или повтором ключа), remote=true|false, min_salary=40000."""
    keys = [part.strip() for raw in query.getall("sphere", []) for part in raw.split(",")]
    keys = list(dict.fromkeys(key for key in keys if key))
    unknown = [key for key in keys if key not in SPHERES]
    if unknown:
        raise FilterError(f"sphere: неизвестная сфера {unknown[0]}")

    remote_raw = query.get("remote", "").strip()
    remote = parse_bool(remote_raw) if remote_raw else None

    salary_raw = query.get("min_salary", "").strip()
    min_salary = None
    if salary_raw:
        try:
            min_salary = int(salary_raw)
        except ValueError:
            raise FilterError("min_salary: ожидается целое число") from None
        if not 0 <= min_salary <= MAX_MIN_SALARY:
            raise FilterError(f"min_salary: от 0 до {MAX_MIN_SALARY}")

    return FeedFilters(spheres=tuple(keys) or None, remote=remote, min_salary=min_salary)


def apply_filters(prefs: UserSettings | None, user_id: int, filters: FeedFilters) -> UserSettings | None:
    """Профиль, перекрытый фильтрами шторки. Без фильтров профиль не меняется."""
    if not filters.active:
        return prefs
    # Для незарегистрированного «без настроек» значит «всё»: порог 0, город и удалёнка открыты.
    base = prefs or UserSettings(user_id=user_id, city=DEFAULT_CITY, remote=True, min_salary=0)
    changes: dict = {}
    if filters.spheres is not None:
        changes["job_types"] = filters.spheres
    if filters.min_salary is not None:
        changes["min_salary"] = filters.min_salary
    if filters.remote is True:
        changes.update(remote=True, city=None)
    elif filters.remote is False:
        changes.update(remote=False, city=base.city or DEFAULT_CITY)
    return replace(base, **changes)


def filter_options() -> dict:
    return {
        "spheres": [{"key": key, "label": label} for key, (label, _) in SPHERES.items()],
        "salary_choices": list(SALARY_CHOICES),
    }


def select_vacancies(
    vacancies: Iterable,
    prefs: UserSettings | None,
    home,
    filters: FeedFilters | None = None,
    user_id: int = 0,
) -> list:
    pool = [vacancy for vacancy in vacancies if not vacancy.red_flags]
    effective = apply_filters(prefs, user_id, filters) if filters else prefs
    if effective is not None:
        pool = [vacancy for vacancy in pool if matches_user(vacancy, effective)]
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
    try:
        filters = parse_filters(request.query)
    except FilterError as error:
        return _error(400, str(error))
    settings = request.app[SETTINGS_KEY]
    db = DB(request.app[DB_PATH_KEY])
    try:
        prefs = db.get_user_settings(user_id)
        chosen = select_vacancies(db.all(), prefs, settings.home, filters, user_id)
    finally:
        db.close()
    return _json(
        {
            "user_id": user_id,
            "count": len(chosen),
            "filters": {
                "spheres": list(filters.spheres or ()),
                "remote": filters.remote,
                "min_salary": filters.min_salary,
            },
            "options": filter_options(),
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
