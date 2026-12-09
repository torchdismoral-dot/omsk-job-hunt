from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from html import escape

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from ..db import DB, UserSettings
from ..filters import matches_user
from .prefs import LOCATIONS, location_key

log = logging.getLogger(__name__)

FIRST_RUN_WINDOW = timedelta(days=1)
SAVED_LIMIT = 20
MAX_PUSH_SEARCHES_PER_RUN = 200


def filters_to_json(filters: dict) -> str:
    return json.dumps(filters, ensure_ascii=False, sort_keys=True)


def search_prefs(user_id: int, filters: dict) -> UserSettings:
    """Подборка как настройки: тот же matches_user, что у ленты и дайджеста."""
    location = filters.get("location") or "all"
    _, city, remote = LOCATIONS[location]
    return UserSettings(
        user_id=user_id,
        city=city,
        remote=remote,
        stop_words=tuple(filters.get("stop_words", ())),
        job_types=tuple(filters.get("spheres", ())),
        min_salary=filters.get("min_salary") or 0,
    )


def location_of(prefs: UserSettings) -> str:
    return location_key(prefs.city, prefs.remote)


def search_from_prefs(prefs: UserSettings) -> dict:
    """Текущие настройки пользователя в виде фильтров подборки."""
    return {
        "location": location_of(prefs),
        "spheres": list(prefs.job_types),
        "stop_words": list(prefs.stop_words),
        "min_salary": prefs.min_salary,
    }


def matching_vacancies(db: DB, user_id: int, filters: dict, since: str | None):
    """Вакансии под подборку, появившиеся после since (ISO-строка) или за сутки."""
    if since is None:
        since = (datetime.now(timezone.utc) - FIRST_RUN_WINDOW).isoformat(timespec="seconds")
    prefs = search_prefs(user_id, filters)
    fresh = [
        vacancy
        for vacancy in db.vacancies_first_seen_after(since)
        if not vacancy.red_flags and matches_user(vacancy, prefs)
    ]
    return fresh


def push_text(name: str, count: int) -> str:
    return (
        f"🔔 По твоей подборке «{escape(name)}» появились новые вакансии ({count})!\n"
        "Посмотреть в боте — кнопка ниже."
    )


def push_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="📌 Мои подборки", callback_data="sv:list")]]
    )


async def send_saved_pushes(bot, db: DB, now: datetime | None = None) -> int:
    """Пуш по подборкам с новыми вакансиями. Возвращает число отправленных пушей."""
    moment = (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")
    sent = 0
    for row in db.all_saved_searches(limit=MAX_PUSH_SEARCHES_PER_RUN):
        filters = json.loads(row["filters_json"])
        fresh = matching_vacancies(db, row["user_id"], filters, row["last_run_at"])
        if fresh:
            try:
                await bot.send_message(
                    row["user_id"],
                    push_text(row["name"], len(fresh)),
                    parse_mode="HTML",
                    reply_markup=push_keyboard(),
                )
            except Exception:
                log.exception("пуш по подборке %s не ушёл", row["id"])
                continue
            sent += 1
        db.mark_saved_search_run(row["id"], moment)
    return sent


async def saved_searches_job(bot, db_path: str) -> int:
    db = DB(db_path)
    try:
        sent = await send_saved_pushes(bot, db)
        if sent:
            log.info("пушей по подборкам отправлено: %s", sent)
        return sent
    finally:
        db.close()
