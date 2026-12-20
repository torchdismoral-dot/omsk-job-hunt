from __future__ import annotations

import asyncio
import functools
import json
import logging
import re
import sqlite3
import statistics
import time
from collections.abc import Iterable
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import aiohttp
from aiogram.utils.web_app import check_webapp_signature, parse_webapp_init_data
from aiohttp import web
from telethon.errors import RPCError

from ..bot.contacts import contact_kind
from ..collectors.kwork import CATEGORY_LABELS, category_for_source
from ..bot.keyboards import SALARY_CHOICES
from ..bot.monitor import MonitorInputError, MonitorService, MonitorUnavailable
from ..bot.prefs import (
    LOCATIONS,
    STOP_GROUPS,
    format_salary,
    group_selected,
    location_label,
    spheres_label,
    stop_words_label,
)
from ..bot.saved_searches import SAVED_LIMIT
from ..bot.referrals import REFERRAL_DAYS, invite_link, notify_inviter
from ..bot.webapp import apply_webapp_payload
from ..config import Settings
from ..db import DB, UserSettings, has_premium
from ..filters import SPHERES, matches_user
from ..ranker import rank
from ..telegram_reader import SourceError
from . import cover_letter, profile_ai, premium as platega, summary

log = logging.getLogger(__name__)

API_PREFIX = "/api"
SUMMARY_PATH = f"{API_PREFIX}/vacancy_summary"
AUTH_PATH = f"{API_PREFIX}/auth"
VACANCIES_PATH = f"{API_PREFIX}/vacancies"
FAVORITES_PATH = f"{API_PREFIX}/favorites"
REFERRALS_PATH = f"{API_PREFIX}/referrals"
FAVORITE_PATH = f"{API_PREFIX}/favorites/{{vacancy_id}}"
APPLICATIONS_PATH = f"{API_PREFIX}/applications"
APPLICATION_PATH = f"{API_PREFIX}/applications/{{vacancy_id}}"
PROFILE_PATH = f"{API_PREFIX}/profile"
PROFILE_IMPROVE_PATH = f"{API_PREFIX}/profile/improve"
PROFILE_FIELD_LIMITS = {"skills": 1000, "experience": 1500, "education": 500}
FREELANCE_PATH = f"{API_PREFIX}/freelance"
FREELANCE_LIMIT = 60
SAVED_SEARCHES_PATH = f"{API_PREFIX}/saved_searches"
SAVED_SEARCH_PATH = f"{API_PREFIX}/saved_searches/{{search_id}}"
SAVED_SEARCH_NAME_LIMIT = 60
APPLICATION_STATUSES = ("sent", "interview", "closed")
APPLICATION_REMIND_DAYS = 3
COVER_LETTER_PATH = f"{API_PREFIX}/generate_cover_letter"
SALARY_ANALYTICS_PATH = f"{API_PREFIX}/analytics/salaries"
PREMIUM_CHECKOUT_PATH = f"{API_PREFIX}/premium/checkout"
PLATEGA_CALLBACK_PATH = f"{API_PREFIX}/platega/callback"
SETTINGS_PATH = f"{API_PREFIX}/settings"
ADMIN_MONITOR_PATH = f"{API_PREFIX}/admin/monitor"
AUTH_HEADER_PREFIX = "tma "
# initData старше суток не принимаем: подпись вечная, а сессия шторки — нет.
MAX_AUTH_AGE_SECONDS = 24 * 60 * 60
VACANCIES_LIMIT = 50
SOURCE_PREVIEW_SIZE = 10
SOURCE_FRESH_DAYS = 7
ANALYTICS_KEYWORD_LIMIT = 60
ANALYTICS_MIN_SAMPLE = 3
DEMO_VACANCIES_PATH = f"{API_PREFIX}/demo_vacancies"
DEMO_VACANCIES_LIMIT = 8
PREMIUM_EARLY_HOURS = 2
DESCRIPTION_LIMIT = 600
MAX_MIN_SALARY = 1_000_000
DEFAULT_CITY = "Омск"

TOKEN_KEY = web.AppKey("bot_token", str)
SETTINGS_KEY = web.AppKey("settings", Settings)
DB_PATH_KEY = web.AppKey("db_path", str)
BOT_USERNAME_KEY = web.AppKey("bot_username", str)
# Bot нужен, чтобы после сохранения из шторки написать в чат; в тестах его нет.
BOT_KEY = web.AppKey("bot", object)
MONITOR_KEY = web.AppKey("monitor_service", MonitorService)
PREMIUM_USER_KEY = web.RequestKey("user_id", int)

CORS_HEADERS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET, POST, PATCH, DELETE, OPTIONS",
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


def can_manage_monitor(user_id: int, admin_id: int | None) -> bool:
    return bool(admin_id) and user_id == admin_id


def profile_json(prefs: UserSettings | None, user_id: int, admin_id: int | None = None) -> dict:
    profile = {
        "user_id": user_id,
        "registered": prefs is not None,
        "is_premium": has_premium(prefs, user_id, admin_id),
        "can_manage_monitor": can_manage_monitor(user_id, admin_id),
    }
    if prefs is None:
        return profile
    return {
        **profile,
        "city": prefs.city,
        "remote": prefs.remote,
        "job_types": list(prefs.job_types),
        "stop_words": list(prefs.stop_words),
        "stop_groups": [key for key in STOP_GROUPS if group_selected(prefs.stop_words, key)],
        "min_salary": prefs.min_salary,
        "digest_enabled": prefs.digest_enabled,
    }


def vacancy_json(vacancy, favorite: bool = False) -> dict:
    description = (vacancy.description or "").strip()
    if len(description) > DESCRIPTION_LIMIT:
        description = description[: DESCRIPTION_LIMIT - 1].rstrip() + "…"
    return {
        "key": vacancy.key,
        "source": vacancy.source,
        "is_favorite": favorite,
        "title": vacancy.title,
        "company": vacancy.company,
        "salary": {"from": vacancy.salary_from, "to": vacancy.salary_to, "currency": vacancy.currency},
        "city": vacancy.city,
        "is_remote": vacancy.is_remote,
        "published_at": vacancy.published_at,
        "url": vacancy.url,
        "description": description,
    }


def direct_contact_json(value: str) -> dict | None:
    if len(value) > 2048 or "\x7f" in value:
        return None
    kind = contact_kind(value)
    if kind == "hh":
        parsed = urlsplit(value)
        host = parsed.hostname
        if not host or not re.fullmatch(r"(?:[a-z0-9-]+\.)*hh\.ru", host):
            return None
        url = parsed._replace(scheme="https", netloc=host).geturl()
    elif kind == "telegram":
        url = f"https://t.me/{value[1:]}"
    elif kind == "phone":
        digits = re.sub(r"[^0-9]", "", value)
        url = "tel:" + ("+" if value.startswith("+") else "") + digits
    else:
        return None
    return {"kind": kind, "url": url}


def direct_vacancy_json(row: sqlite3.Row) -> dict:
    return {
        "key": f"direct:{row['id']}",
        "source": "direct",
        "title": row["title"],
        "company": row["company_name"],
        "salary_text": row["salary"],
        "published_at": row["created_at"],
        "contact": direct_contact_json(row["contact_info"]),
    }


@dataclass(frozen=True)
class FeedFilters:
    """Фильтры шторки. None — поле не задано, действует значение из профиля."""

    spheres: tuple[str, ...] | None = None
    remote: bool | None = None
    min_salary: int | None = None
    location: str | None = None
    stop_words: tuple[str, ...] | None = None

    @property
    def active(self) -> bool:
        return any(
            value is not None
            for value in (self.spheres, self.remote, self.min_salary, self.location, self.stop_words)
        )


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

    location = query.get("location", "").strip() or None
    if location is not None and location not in LOCATIONS:
        raise FilterError(f"location: ожидается один из {', '.join(LOCATIONS)}")
    words = [word.strip().lower() for raw in query.getall("stop_word", []) for word in raw.split(",")]
    stop_words = tuple(dict.fromkeys(word for word in words if word)) or None

    return FeedFilters(
        spheres=tuple(keys) or None,
        remote=remote,
        min_salary=min_salary,
        location=location,
        stop_words=stop_words,
    )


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
    if filters.location is not None:
        _, city, remote = LOCATIONS[filters.location]
        changes.update(remote=remote, city=city)
    elif filters.remote is True:
        changes.update(remote=True, city=None)
    elif filters.remote is False:
        changes.update(remote=False, city=base.city or DEFAULT_CITY)
    if filters.stop_words is not None:
        changes["stop_words"] = filters.stop_words
    return replace(base, **changes)


def filter_options() -> dict:
    return {
        "spheres": [{"key": key, "label": label} for key, (label, _) in SPHERES.items()],
        "salary_choices": list(SALARY_CHOICES),
    }


def onboarding_options() -> dict:
    return {
        **filter_options(),
        "stop_groups": [{"key": key, "label": label} for key, (label, _) in STOP_GROUPS.items()],
    }


def saved_text(prefs: UserSettings) -> str:
    return (
        "Настройки обновлены в приложении. Ищу: "
        f"{location_label(prefs.city, prefs.remote)}, сферы: {spheres_label(prefs.job_types)}, "
        f"ЗП от {format_salary(prefs.min_salary)}, исключаю: {stop_words_label(prefs.stop_words)}."
    )


def early_cutoff(now: datetime) -> str:
    return (now - timedelta(hours=PREMIUM_EARLY_HOURS)).isoformat(timespec="seconds")


def select_vacancies(
    vacancies: Iterable,
    prefs: UserSettings | None,
    home,
    filters: FeedFilters | None = None,
    user_id: int = 0,
    hidden_keys: frozenset[str] | set[str] = frozenset(),
    *,
    limit: int | None = VACANCIES_LIMIT,
) -> list:
    pool = [vacancy for vacancy in vacancies if not vacancy.red_flags and vacancy.key not in hidden_keys]
    effective = apply_filters(prefs, user_id, filters) if filters else prefs
    if effective is not None:
        pool = [vacancy for vacancy in pool if matches_user(vacancy, effective)]
    return rank(pool, "date", home)[:limit]


def mix_feed(items: list[dict]) -> list[dict]:
    """Одна свежая карточка каждой доступной площадки в начале общей ленты."""
    cutoff = (datetime.now(timezone.utc).date() - timedelta(days=SOURCE_FRESH_DAYS)).isoformat()
    preview = []
    seen_sources = set()
    selected_keys = set()
    for item in items:
        source = item["source"]
        if source in seen_sources or (item["published_at"] or "")[:10] < cutoff:
            continue
        preview.append(item)
        seen_sources.add(source)
        selected_keys.add(item["key"])
        if len(preview) == SOURCE_PREVIEW_SIZE:
            break
    preview.extend(item for item in items if item["key"] not in selected_keys)
    return preview[:VACANCIES_LIMIT]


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
        onboarded = db.webapp_onboarded(user_id)
    finally:
        db.close()
    admin_id = request.app[SETTINGS_KEY].admin_id
    profile = profile_json(prefs, user_id, admin_id)
    profile["onboarded"] = onboarded
    return _json({"ok": True, "profile": profile, "options": onboarding_options()})


def demo_vacancy_json(vacancy) -> dict:
    description = (vacancy.description or "").strip()
    if len(description) > DESCRIPTION_LIMIT:
        description = description[: DESCRIPTION_LIMIT - 1].rstrip() + "…"
    return {
        "title": vacancy.title,
        "company": vacancy.company,
        "salary": {"from": vacancy.salary_from, "to": vacancy.salary_to, "currency": vacancy.currency},
        "description": description,
    }


DEMO_FALLBACK_ITEMS = [
    {
        "title": "Продавец-консультант",
        "company": "Торговая сеть, Омск",
        "salary": {"from": 40000, "to": 55000, "currency": "RUB"},
        "description": "Работа в торговом зале: консультации покупателей, выкладка товара, работа с кассой. Опыт не нужен, обучение на месте.",
    },
    {
        "title": "Оператор call-центра",
        "company": "Удалённая работа",
        "salary": {"from": 35000, "to": None, "currency": "RUB"},
        "description": "Приём звонков и обращений клиентов по готовым скриптам. Подходит для удалённой работы, график гибкий.",
    },
]


async def demo_vacancies(request: web.Request) -> web.Response:
    items = []
    try:
        db = DB(request.app[DB_PATH_KEY])
        try:
            fresh = [vacancy for vacancy in db.all() if not vacancy.red_flags]
        finally:
            db.close()
        items = [demo_vacancy_json(vacancy) for vacancy in fresh[:DEMO_VACANCIES_LIMIT]]
    except Exception:
        log.exception("demo_vacancies: не удалось прочитать базу, отдаём примеры")
    if not items:
        items = DEMO_FALLBACK_ITEMS
    return _json({"count": len(items), "items": items})


async def vacancies(request: web.Request) -> web.Response:
    user_id = authorized_user(request)
    if user_id is None:
        return _error(401, "нужен Authorization: tma <initData>")
    try:
        filters = parse_filters(request.query)
    except FilterError as error:
        return _error(400, str(error))
    source = request.query.get("source")
    if source not in {None, "direct", "parsed"}:
        return _error(400, "source: ожидается direct или parsed")
    settings = request.app[SETTINGS_KEY]
    db = DB(request.app[DB_PATH_KEY])
    try:
        prefs = db.get_user_settings(user_id)
        premium = has_premium(prefs, user_id, settings.admin_id)
        items = []
        if source != "parsed":
            direct = db.list_approved_employer_vacancies(limit=VACANCIES_LIMIT)
            items.extend(map(direct_vacancy_json, direct))
        # Фильтры профиля и ранний доступ относятся только к собранным вакансиям.
        if source != "direct":
            hidden = frozenset() if premium else frozenset(
                db.recent_keys(early_cutoff(datetime.now(timezone.utc)))
            )
            chosen = select_vacancies(
                db.all(), prefs, settings.home, filters, user_id, hidden, limit=None,
            )
            items.extend({"key": v.key, "source": v.source, "published_at": v.published_at} for v in chosen)
        items.sort(key=lambda item: item["published_at"] or "", reverse=True)
        items = mix_feed(items) if source != "direct" else items[:VACANCIES_LIMIT]
        if source != "direct":
            selected = {v.key: v for v in chosen}
            saved = db.favorite_keys(user_id)
            applied = db.application_statuses(user_id)
            for index, item in enumerate(items):
                key = item["key"]
                if key in selected:
                    items[index] = vacancy_json(selected[key], key in saved)
                    items[index]["application"] = applied.get(key)
    finally:
        db.close()
    return _json(
        {
            "user_id": user_id,
            "premium": premium,
            "early_hours": PREMIUM_EARLY_HOURS,
            "count": len(items),
            "filters": {
                "spheres": list(filters.spheres or ()),
                "remote": filters.remote,
                "min_salary": filters.min_salary,
                "location": filters.location,
                "stop_words": list(filters.stop_words or ()),
            },
            "options": filter_options(),
            "items": items,
        }
    )


async def save_settings(request: web.Request) -> web.Response:
    """Онбординг шторки: тот же payload, что sendData, но сразу в базу."""
    user_id = authorized_user(request)
    if user_id is None:
        return _error(401, "нужен Authorization: tma <initData>")
    raw = await request.text()
    db = DB(request.app[DB_PATH_KEY])
    try:
        current = db.get_user_settings(user_id)
        # Шага локации в шторке нет: новичку показываем и Омск, и удалёнку.
        base = current or UserSettings(user_id=user_id, city=DEFAULT_CITY, remote=True)
        prefs, errors = apply_webapp_payload(base, raw)
        if errors:
            return _error(400, "; ".join(errors))
        db.save_user_settings(prefs)
        db.mark_webapp_onboarded(user_id)
        reward = db.reward_referrer(user_id, REFERRAL_DAYS)
        saved = db.get_user_settings(user_id)
    finally:
        db.close()
    admin_id = request.app[SETTINGS_KEY].admin_id
    bot = request.app.get(BOT_KEY)
    if bot is not None:
        try:
            await bot.send_message(user_id, saved_text(prefs))
        except Exception as error:  # чат недоступен — настройки всё равно сохранены
            log.info("не отправил подтверждение настроек %s: %s", user_id, error)
        if reward is not None:
            log.warning("REFERRAL: reward +%s days to %s for user %s (webapp)", REFERRAL_DAYS, reward[0], user_id)
            await notify_inviter(bot, *reward)
    profile = profile_json(saved, user_id, admin_id)
    profile["onboarded"] = True
    return _json({"ok": True, "profile": profile})


def authorized_user(request: web.Request) -> int | None:
    init_data = bearer_init_data(request)
    return verify_init_data(request.app[TOKEN_KEY], init_data) if init_data else None


async def get_profile(request: web.Request) -> web.Response:
    user_id = authorized_user(request)
    if user_id is None:
        return _error(401, "нужен Authorization: tma <initData>")
    db = DB(request.app[DB_PATH_KEY])
    try:
        profile = db.get_profile(user_id)
    finally:
        db.close()
    return _json({"ok": True, "profile": profile or dict.fromkeys(PROFILE_FIELD_LIMITS, "")})


async def improve_profile(request: web.Request) -> web.Response:
    user_id = authorized_user(request)
    if user_id is None:
        return _error(401, "нужен Authorization: tma <initData>")
    db = DB(request.app[DB_PATH_KEY])
    try:
        profile = db.get_profile(user_id)
    finally:
        db.close()
    if profile is None:
        return _error(404, "сначала пройдите онбординг в боте")
    try:
        body = await request.json()
    except ValueError:
        return _error(400, "тело должно быть JSON")
    if not isinstance(body, dict):
        return _error(400, "тело должно быть объектом")
    skills = body.get("skills", profile["skills"])
    experience = body.get("experience", profile["experience"])
    if not isinstance(skills, str) or not isinstance(experience, str):
        return _error(400, "навыки и опыт должны быть строками")
    if len(skills.strip()) > PROFILE_FIELD_LIMITS["skills"] or len(experience.strip()) > PROFILE_FIELD_LIMITS["experience"]:
        return _error(400, "проверьте длину навыков и опыта")
    if not (skills.strip() or experience.strip()):
        return _error(400, "заполните навыки или опыт перед улучшением")
    try:
        improved = await profile_ai.improve(skills.strip(), experience.strip())
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as error:
        log.warning("Улучшение профиля не удалось: %s", error)
        return _error(503, "ИИ сейчас недоступен, попробуйте позже")
    log.info("AI RESPONSE SUCCESS: улучшение профиля")
    return _json({"ok": True, "profile": improved})


async def save_profile(request: web.Request) -> web.Response:
    user_id = authorized_user(request)
    if user_id is None:
        return _error(401, "нужен Authorization: tma <initData>")
    try:
        body = await request.json()
    except ValueError:
        return _error(400, "тело должно быть JSON")
    if not isinstance(body, dict):
        return _error(400, "тело должно быть объектом")
    values = {}
    for field, limit in PROFILE_FIELD_LIMITS.items():
        raw = body.get(field, "")
        if not isinstance(raw, str):
            return _error(400, f"{field}: нужна строка")
        if len(raw.strip()) > limit:
            return _error(400, f"{field}: не длиннее {limit} символов")
        values[field] = raw.strip()
    db = DB(request.app[DB_PATH_KEY])
    try:
        saved = db.save_profile(user_id, **values)
    finally:
        db.close()
    if not saved:
        return _error(404, "сначала пройдите онбординг в боте")
    return _json({"ok": True, "profile": values})


def search_filters_from_body(raw) -> dict:
    """Нормализует фильтры подборки; FilterError — текст для ответа 400."""
    if not isinstance(raw, dict):
        raise FilterError("filters_json: ожидался объект")
    location = raw.get("location", "all")
    if location not in LOCATIONS:
        raise FilterError(f"location: ожидается один из {', '.join(LOCATIONS)}")
    spheres = raw.get("spheres", [])
    if not isinstance(spheres, list) or not all(isinstance(key, str) for key in spheres):
        raise FilterError("spheres: ожидался список ключей")
    unknown = [key for key in spheres if key not in SPHERES]
    if unknown:
        raise FilterError(f"sphere: неизвестная сфера {unknown[0]}")
    stop_words = raw.get("stop_words", [])
    if not isinstance(stop_words, list) or not all(isinstance(word, str) for word in stop_words):
        raise FilterError("stop_words: ожидался список строк")
    if len(stop_words) > 50 or any(len(word) > 60 for word in stop_words):
        raise FilterError("stop_words: не больше 50 слов по 60 символов")
    min_salary = raw.get("min_salary")
    if min_salary is not None:
        if isinstance(min_salary, bool) or not isinstance(min_salary, int):
            raise FilterError("min_salary: ожидается целое число")
        if not 0 <= min_salary <= MAX_MIN_SALARY:
            raise FilterError(f"min_salary: от 0 до {MAX_MIN_SALARY}")
    return {
        "location": location,
        "spheres": list(dict.fromkeys(spheres)),
        "stop_words": list(dict.fromkeys(word.strip().lower() for word in stop_words if word.strip())),
        "min_salary": min_salary,
    }


async def list_saved_searches(request: web.Request) -> web.Response:
    user_id = authorized_user(request)
    if user_id is None:
        return _error(401, "нужен Authorization: tma <initData>")
    db = DB(request.app[DB_PATH_KEY])
    try:
        rows = db.saved_searches(user_id)
    finally:
        db.close()
    items = [
        {
            "id": row["id"],
            "name": row["name"],
            "filters": json.loads(row["filters_json"]),
            "last_run_at": row["last_run_at"],
            "created_at": row["created_at"],
        }
        for row in rows
    ]
    return _json({"ok": True, "count": len(items), "items": items})


async def create_saved_search(request: web.Request) -> web.Response:
    user_id = authorized_user(request)
    if user_id is None:
        return _error(401, "нужен Authorization: tma <initData>")
    try:
        body = await request.json()
    except ValueError:
        return _error(400, "тело должно быть JSON")
    if not isinstance(body, dict):
        return _error(400, "тело должно быть объектом")
    name = body.get("name")
    if not isinstance(name, str) or not name.strip():
        return _error(400, "name: нужна непустая строка")
    name = name.strip()
    if len(name) > SAVED_SEARCH_NAME_LIMIT:
        return _error(400, f"name: не длиннее {SAVED_SEARCH_NAME_LIMIT} символов")
    try:
        filters = search_filters_from_body(body.get("filters_json"))
    except FilterError as error:
        return _error(400, str(error))
    db = DB(request.app[DB_PATH_KEY])
    try:
        if len(db.saved_searches(user_id)) >= SAVED_LIMIT:
            return _error(409, f"не больше {SAVED_LIMIT} подборок")
        search_id = db.add_saved_search(user_id, name, json.dumps(filters, ensure_ascii=False))
    finally:
        db.close()
    return _json({"ok": True, "id": search_id, "name": name, "filters": filters}, status=201)


async def remove_saved_search(request: web.Request) -> web.Response:
    user_id = authorized_user(request)
    if user_id is None:
        return _error(401, "нужен Authorization: tma <initData>")
    try:
        search_id = int(request.match_info["search_id"])
    except ValueError:
        return _error(400, "id: ожидается целое число")
    db = DB(request.app[DB_PATH_KEY])
    try:
        removed = db.remove_saved_search(user_id, search_id)
    finally:
        db.close()
    if not removed:
        return _error(404, "подборка не найдена")
    return _json({"ok": True, "id": search_id})


async def admin_monitor(request: web.Request) -> web.Response:
    user_id = authorized_user(request)
    if user_id is None:
        return _error(401, "нужен Authorization: tma <initData>")
    if not can_manage_monitor(user_id, request.app[SETTINGS_KEY].admin_id):
        return _error(403, "мониторинг доступен только администратору")
    service = request.app.get(MONITOR_KEY)
    if service is None:
        return _error(503, "сервис мониторинга недоступен")

    try:
        if request.method in ("GET", "HEAD"):
            return _json({"ok": True, **asdict(await service.status())})

        try:
            body = await request.json()
        except ValueError:
            return _error(400, "тело должно быть JSON")
        action = body.get("action") if isinstance(body, dict) else None
        if action not in ("search", "recent", "add", "remove"):
            return _error(400, "неизвестное действие мониторинга")
        key = "query" if action == "search" else "source"
        value = body.get(key)
        if not isinstance(value, str) or not value.strip():
            return _error(400, f"нужен {key}")
        if action == "search":
            return _json({"ok": True, "items": [asdict(item) for item in await service.search(value)]})
        if action == "recent":
            return _json({"ok": True, "items": [asdict(item) for item in await service.recent(value)]})
        change = await (service.add(value) if action == "add" else service.remove(value))
        return _json({"ok": True, **asdict(change)})
    except MonitorInputError as exc:
        return _error(400, str(exc))
    except SourceError:
        return _error(400, "не удалось прочитать публичный источник")
    except MonitorUnavailable as exc:
        return _error(503, str(exc))
    except (RPCError, OSError, sqlite3.Error) as exc:
        log.warning("Сервис мониторинга недоступен: %s", type(exc).__name__)
        return _error(503, "сервис мониторинга временно недоступен")
    except Exception as exc:
        log.error("Ошибка API мониторинга: %s", type(exc).__name__)
        return _error(500, "не удалось выполнить действие мониторинга")


async def referrals(request: web.Request) -> web.Response:
    user_id = authorized_user(request)
    if user_id is None:
        return _error(401, "нужен Authorization: tma <initData>")
    db = DB(request.app[DB_PATH_KEY])
    try:
        invited = db.referral_count(user_id)
        until = db.active_premium_until(user_id)
    finally:
        db.close()
    username = request.app[BOT_USERNAME_KEY]
    return _json(
        {
            "invited": invited,
            "premium_until": until.date().isoformat() if until else None,
            "link": invite_link(username, user_id) if username else None,
            "reward_days": REFERRAL_DAYS,
        }
    )


async def favorites(request: web.Request) -> web.Response:
    user_id = authorized_user(request)
    if user_id is None:
        return _error(401, "нужен Authorization: tma <initData>")
    db = DB(request.app[DB_PATH_KEY])
    try:
        items = db.favorites(user_id)
    finally:
        db.close()
    return _json(
        {
            "user_id": user_id,
            "count": len(items),
            "items": [vacancy_json(vacancy, favorite=True) for vacancy in items],
        }
    )


def premium_only(handler):
    """Пускает дальше только Premium-пользователей; остальным — 403 premium_required."""

    @functools.wraps(handler)
    async def guarded(request: web.Request) -> web.Response:
        user_id = authorized_user(request)
        if user_id is None:
            return _error(401, "нужен Authorization: tma <initData>")
        db = DB(request.app[DB_PATH_KEY])
        try:
            prefs = db.get_user_settings(user_id)
        finally:
            db.close()
        if not has_premium(prefs, user_id, request.app[SETTINGS_KEY].admin_id):
            return _json({"error": "premium_required", "message": "Доступно только в Premium"}, status=403)
        request[PREMIUM_USER_KEY] = user_id
        return await handler(request)

    return guarded


async def generate_cover_letter(request: web.Request) -> web.Response:
    try:
        body = await request.json()
    except ValueError:
        return _error(400, "тело должно быть JSON")
    vacancy_id = body.get("vacancy_id") if isinstance(body, dict) else None
    if not isinstance(vacancy_id, str) or not vacancy_id:
        return _error(400, "нужен vacancy_id")
    db = DB(request.app[DB_PATH_KEY])
    try:
        vacancy = db.get_vacancy(vacancy_id)
        profile = db.get_profile(request[PREMIUM_USER_KEY]) or {}
    finally:
        db.close()
    if vacancy is None:
        return _error(404, "вакансия не найдена")
    letter = await cover_letter.generate(
        cover_letter.LetterSource(
            title=vacancy.title,
            company=vacancy.company,
            description=vacancy.description,
            skills=profile.get("skills", ""),
            experience=profile.get("experience", ""),
        )
    )
    return _json({"ok": True, "vacancy_id": vacancy_id, "letter": letter})


async def vacancy_summary(request: web.Request) -> web.Response:
    try:
        body = await request.json()
    except ValueError:
        return _error(400, "тело должно быть JSON")
    vacancy_id = body.get("vacancy_id") if isinstance(body, dict) else None
    if not isinstance(vacancy_id, str) or not vacancy_id:
        return _error(400, "нужен vacancy_id")
    db = DB(request.app[DB_PATH_KEY])
    try:
        vacancy = db.get_vacancy(vacancy_id)
    finally:
        db.close()
    if vacancy is None:
        return _error(404, "вакансия не найдена")
    text = await summary.generate(vacancy.description)
    return _json({"ok": True, "vacancy_id": vacancy_id, "summary": text})


def sphere_of(vacancy) -> str | None:
    title = (vacancy.title or "").lower()
    for key, (_, pattern) in SPHERES.items():
        if pattern.search(title):
            return key
    return None


def in_salary_scope(vacancy) -> bool:
    return (
        not vacancy.red_flags
        and (vacancy.city or "").strip().casefold() == DEFAULT_CITY.casefold()
        and (vacancy.experience or "").strip().casefold() in {"без опыта", "не имеет значения"}
        and vacancy.currency == "RUB"
    )


def has_salary(vacancy) -> bool:
    return vacancy.salary_from is not None and vacancy.salary_from > 0


def salary_stats(vacancies: Iterable) -> list[dict]:
    """Средняя нижняя граница зарплаты по сферам для вакансий в Омске без опыта."""
    buckets: dict[str, list[int]] = {}
    for vacancy in vacancies:
        if not in_salary_scope(vacancy) or not has_salary(vacancy):
            continue
        key = sphere_of(vacancy)
        if key is None:
            continue
        buckets.setdefault(key, []).append(vacancy.salary_from)
    rows = [
        {
            "sphere": key,
            "label": SPHERES[key][0],
            "average": round(sum(values) / len(values)),
            "count": len(values),
        }
        for key, values in buckets.items()
    ]
    return sorted(rows, key=lambda row: row["average"], reverse=True)


def keyword_stats(vacancies: Iterable, keyword: str) -> dict:
    """Поиск по названиям: сколько вакансий нашлось и медиана/среднее их зарплат."""
    needle = keyword.casefold()
    matched = [v for v in vacancies if in_salary_scope(v) and needle in (v.title or "").casefold()]
    salaries = [v.salary_from for v in matched if has_salary(v)]
    sufficient = len(salaries) >= ANALYTICS_MIN_SAMPLE
    return {
        "keyword": keyword,
        "found": len(matched),
        "with_salary": len(salaries),
        "sufficient": sufficient,
        "median": round(statistics.median(salaries)) if sufficient else None,
        "average": round(statistics.fmean(salaries)) if sufficient else None,
    }


async def salary_analytics(request: web.Request) -> web.Response:
    raw = request.query.get("keyword", "").strip()
    keyword = " ".join(raw.split())
    if len(keyword) > ANALYTICS_KEYWORD_LIMIT:
        return _error(400, f"keyword: не больше {ANALYTICS_KEYWORD_LIMIT} символов")
    db = DB(request.app[DB_PATH_KEY])
    try:
        vacancies = db.all()
    finally:
        db.close()
    if keyword:
        return _json({"currency": "RUB", **keyword_stats(vacancies, keyword)})
    rows = salary_stats(vacancies)
    return _json({"currency": "RUB", "total_count": sum(row["count"] for row in rows), "items": rows})


async def premium_checkout(request: web.Request) -> web.Response:
    user_id = authorized_user(request)
    if user_id is None:
        return _error(401, "нужен Authorization: tma <initData>")
    creds = platega.credentials()
    username = request.app[BOT_USERNAME_KEY]
    if creds is None or not username:
        return _error(503, "оплата пока не настроена")
    return_url = f"https://t.me/{username}"
    try:
        transaction_id, url = await platega.create_transaction(creds, return_url)
    except platega.PlategaError as error:
        log.warning("Platega не создала платёж для %s: %s", user_id, error)
        return _error(502, "платёжный сервис не ответил, попробуй позже")
    db = DB(request.app[DB_PATH_KEY])
    try:
        db.create_premium_payment(transaction_id, user_id, platega.PREMIUM_PRICE_RUB)
    finally:
        db.close()
    return _json({"ok": True, "url": url})


async def platega_callback(request: web.Request) -> web.Response:
    creds = platega.credentials()
    if creds is None or not platega.callback_authorized(creds, request.headers):
        return _error(403, "неверные учётные данные")
    try:
        body = await request.json()
    except ValueError:
        return _error(400, "тело должно быть JSON")
    transaction_id = body.get("id") if isinstance(body, dict) else None
    if not isinstance(transaction_id, str) or not transaction_id:
        return _error(400, "нужен id транзакции")
    try:
        status = await platega.transaction_status(creds, transaction_id)
    except platega.PlategaError as error:
        log.warning("Platega не отдала статус %s: %s", transaction_id, error)
        return _error(502, "статус не получен")
    if status != platega.CONFIRMED_STATUS:
        return _json({"ok": True, "granted": False})
    db = DB(request.app[DB_PATH_KEY])
    try:
        granted = db.grant_premium_payment(transaction_id, platega.PREMIUM_DAYS)
    finally:
        db.close()
    if granted is None:
        return _json({"ok": True, "granted": False})
    user_id, until = granted
    bot = request.app.get(BOT_KEY)
    if bot is not None:
        try:
            await bot.send_message(
                user_id,
                f"Premium активен до {until:%d.%m.%Y}. Спасибо за поддержку проекта!",
            )
        except Exception as error:  # чат недоступен — Premium уже выдан
            log.info("не отправил подтверждение Premium %s: %s", user_id, error)
    return _json({"ok": True, "granted": True})


async def add_favorite(request: web.Request) -> web.Response:
    return await _change_favorite(request, add=True)


async def remove_favorite(request: web.Request) -> web.Response:
    return await _change_favorite(request, add=False)


async def _change_favorite(request: web.Request, add: bool) -> web.Response:
    user_id = authorized_user(request)
    if user_id is None:
        return _error(401, "нужен Authorization: tma <initData>")
    vacancy_id = request.match_info["vacancy_id"]
    db = DB(request.app[DB_PATH_KEY])
    try:
        if add:
            if not db.vacancy_exists(vacancy_id):
                return _error(404, "вакансия не найдена")
            db.add_favorite(user_id, vacancy_id)
        else:
            db.remove_favorite(user_id, vacancy_id)
    finally:
        db.close()
    return _json({"ok": True, "vacancy_id": vacancy_id, "favorite": add})


async def applications(request: web.Request) -> web.Response:
    user_id = authorized_user(request)
    if user_id is None:
        return _error(401, "нужен Authorization: tma <initData>")
    db = DB(request.app[DB_PATH_KEY])
    try:
        rows = db.applications(user_id)
    finally:
        db.close()
    items = [application_json(row) for row in rows]
    return _json({"user_id": user_id, "count": len(items), "items": items})


async def add_application(request: web.Request) -> web.Response:
    user_id = authorized_user(request)
    if user_id is None:
        return _error(401, "нужен Authorization: tma <initData>")
    vacancy_id = request.match_info["vacancy_id"]
    db = DB(request.app[DB_PATH_KEY])
    try:
        if not db.vacancy_exists(vacancy_id):
            return _error(404, "вакансия не найдена")
        created = db.add_application(user_id, vacancy_id, _remind_at(APPLICATION_REMIND_DAYS))
    finally:
        db.close()
    return _json({"ok": True, "vacancy_id": vacancy_id, "created": created}, status=201 if created else 200)


async def update_application(request: web.Request) -> web.Response:
    user_id = authorized_user(request)
    if user_id is None:
        return _error(401, "нужен Authorization: tma <initData>")
    try:
        body = await request.json()
    except ValueError:
        return _error(400, "тело должно быть JSON")
    status = body.get("status") if isinstance(body, dict) else None
    if status not in APPLICATION_STATUSES:
        return _error(400, "status: ожидается sent, interview или closed")
    remind_at = _remind_at(APPLICATION_REMIND_DAYS) if status == "sent" else None
    vacancy_id = request.match_info["vacancy_id"]
    db = DB(request.app[DB_PATH_KEY])
    try:
        found = db.update_application(user_id, vacancy_id, status, remind_at)
    finally:
        db.close()
    if not found:
        return _error(404, "отклика нет")
    return _json({"ok": True, "vacancy_id": vacancy_id, "status": status, "remind_at": remind_at})


async def remove_application(request: web.Request) -> web.Response:
    user_id = authorized_user(request)
    if user_id is None:
        return _error(401, "нужен Authorization: tma <initData>")
    vacancy_id = request.match_info["vacancy_id"]
    db = DB(request.app[DB_PATH_KEY])
    try:
        db.remove_application(user_id, vacancy_id)
    finally:
        db.close()
    return _json({"ok": True, "vacancy_id": vacancy_id})


def application_json(row) -> dict:
    vacancy = {
        "key": row["vacancy_id"],
        "source": row["source"],
        "title": row["title"],
        "company": row["company"],
        "salary": {"from": row["salary_from"], "to": row["salary_to"], "currency": row["currency"]},
        "city": row["city"],
        "is_remote": bool(row["is_remote"]),
        "published_at": row["published_at"],
        "url": row["url"],
    }
    return {
        "vacancy": vacancy,
        "status": row["status"],
        "remind_at": row["remind_at"],
        "updated_at": row["updated_at"],
    }


def _remind_at(days: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(days=days)).isoformat(timespec="seconds")


async def preflight(request: web.Request) -> web.Response:
    return web.Response(status=204, headers=CORS_HEADERS)


VALID_FREELANCE_CATEGORIES = frozenset(CATEGORY_LABELS)


async def freelance(request: web.Request) -> web.Response:
    """Свежие заказы фриланса + категории и статус входа пользователя."""
    user_id = authorized_user(request)
    if user_id is None:
        return _error(401, "нужен Authorization: tma <initData>")
    settings = request.app[SETTINGS_KEY]
    db = DB(request.app[DB_PATH_KEY])
    try:
        categories, onboarded = db.freelance_prefs(user_id)
        orders = [order for order in db.freelance_items() if not order.red_flags]
        saved = db.favorite_keys(user_id)
        applied = db.application_statuses(user_id)
        items = []
        for order in orders:
            item = vacancy_json(order, order.key in saved)
            item["application"] = applied.get(order.key)
            item["freelance_category"] = category_for_source(order.source_id)
            items.append(item)
    finally:
        db.close()
    return _json(
        {
            "user_id": user_id,
            "onboarded": onboarded,
            "categories": list(categories),
            "category_labels": CATEGORY_LABELS,
            "count": len(items),
            "items": items[:FREELANCE_LIMIT],
        }
    )


async def save_freelance(request: web.Request) -> web.Response:
    """Сохраняет выбранные категории и помечает вход в раздел."""
    user_id = authorized_user(request)
    if user_id is None:
        return _error(401, "нужен Authorization: tma <initData>")
    try:
        body = await request.json()
    except (ValueError, UnicodeDecodeError):
        return _error(400, "ожидается JSON")
    raw_categories = body.get("categories") if isinstance(body, dict) else None
    if not isinstance(raw_categories, list):
        return _error(400, "categories: ожидается список")
    categories = []
    for raw in raw_categories:
        key = str(raw).strip().lower()
        if key in VALID_FREELANCE_CATEGORIES and key not in categories:
            categories.append(key)
    if not categories:
        return _error(400, "выбери хотя бы одну категорию")
    db = DB(request.app[DB_PATH_KEY])
    try:
        db.save_freelance_prefs(user_id, categories, True)
    finally:
        db.close()
    return _json({"ok": True, "categories": categories})


def register(
    application: web.Application,
    bot_token: str,
    settings: Settings,
    db_path: str,
    bot_username: str | None = None,
    bot=None,
    monitor_service: MonitorService | None = None,
) -> None:
    application[TOKEN_KEY] = bot_token
    application[SETTINGS_KEY] = settings
    application[DB_PATH_KEY] = db_path
    application[BOT_USERNAME_KEY] = bot_username
    if bot is not None:
        application[BOT_KEY] = bot
    if monitor_service is not None:
        application[MONITOR_KEY] = monitor_service
    application.router.add_get(ADMIN_MONITOR_PATH, admin_monitor)
    application.router.add_post(ADMIN_MONITOR_PATH, admin_monitor)
    application.router.add_post(AUTH_PATH, auth)
    application.router.add_post(SETTINGS_PATH, save_settings)
    application.router.add_get(PROFILE_PATH, get_profile)
    application.router.add_post(PROFILE_PATH, save_profile)
    application.router.add_post(PROFILE_IMPROVE_PATH, improve_profile)
    application.router.add_get(SAVED_SEARCHES_PATH, list_saved_searches)
    application.router.add_post(SAVED_SEARCHES_PATH, create_saved_search)
    application.router.add_delete(SAVED_SEARCH_PATH, remove_saved_search)
    application.router.add_get(VACANCIES_PATH, vacancies)
    application.router.add_get(FREELANCE_PATH, freelance)
    application.router.add_post(FREELANCE_PATH, save_freelance)
    application.router.add_get(DEMO_VACANCIES_PATH, demo_vacancies)
    application.router.add_get(FAVORITES_PATH, favorites)
    application.router.add_get(REFERRALS_PATH, referrals)
    application.router.add_post(COVER_LETTER_PATH, premium_only(generate_cover_letter))
    application.router.add_post(SUMMARY_PATH, premium_only(vacancy_summary))
    application.router.add_get(SALARY_ANALYTICS_PATH, premium_only(salary_analytics))
    application.router.add_post(PREMIUM_CHECKOUT_PATH, premium_checkout)
    application.router.add_post(PLATEGA_CALLBACK_PATH, platega_callback)
    application.router.add_post(FAVORITE_PATH, add_favorite)
    application.router.add_delete(FAVORITE_PATH, remove_favorite)
    application.router.add_get(APPLICATIONS_PATH, applications)
    application.router.add_post(APPLICATION_PATH, add_application)
    application.router.add_patch(APPLICATION_PATH, update_application)
    application.router.add_delete(APPLICATION_PATH, remove_application)
    application.router.add_route("OPTIONS", f"{API_PREFIX}/{{tail:.*}}", preflight)
