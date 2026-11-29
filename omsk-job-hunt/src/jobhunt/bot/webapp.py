"""Настройки из шторки (Mini App): приём sendData и запись в базу.

Шторка живёт на статик-хостинге и про базу не знает: она отправляет JSON
через Telegram.WebApp.sendData, бот получает его как message.web_app_data.
Вся валидация — здесь, теми же словарями, что пользуют клавиатуры чата.
"""

from __future__ import annotations

import json
import logging

from aiogram import F, Router
from aiogram.types import Message

from ..config import Settings
from ..db import DB, UserSettings
from ..filters import SPHERES
from ..web.meta import SALARY_SLIDER_MAX, SALARY_SLIDER_MIN
from .feed import load, send_slice
from .keyboards import main_menu_keyboard
from .prefs import LOCATIONS, STOP_GROUPS, custom_words, summary

log = logging.getLogger(__name__)

# Версия формата payload: совпадает с META_VERSION в web/meta.py.
PAYLOAD_VERSION = 1


def apply_webapp_payload(
    prefs: UserSettings, raw: str
) -> tuple[UserSettings, tuple[str, ...]]:
    """(новые prefs, список ошибок). При любой ошибке prefs не меняется."""
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return prefs, ("payload не является JSON",)
    if not isinstance(data, dict):
        return prefs, ("payload не является объектом",)

    errors: list[str] = []
    city, remote = prefs.city, prefs.remote
    location = data.get("location")
    if location is not None:
        if location in LOCATIONS:
            _, city, remote = LOCATIONS[location]
        else:
            errors.append(f"неизвестная локация: {location!r}")

    job_types = tuple(prefs.job_types)
    spheres = data.get("spheres")
    if spheres is not None:
        if isinstance(spheres, list) and all(isinstance(x, str) for x in spheres):
            # Неизвестные ключи игнорируем: мета могла уехать вперёд бота.
            job_types = tuple(key for key in spheres if key in SPHERES)
        else:
            errors.append("spheres: ожидался список ключей")

    stop_words = tuple(prefs.stop_words)
    groups = data.get("stop_groups")
    if groups is not None:
        if isinstance(groups, list) and all(isinstance(x, str) for x in groups):
            # Кастомные стоп-слова шторка не редактирует — сохраняем их.
            words: list[str] = list(custom_words(stop_words))
            for key in groups:
                if key in STOP_GROUPS:
                    words.extend(w for w in STOP_GROUPS[key][1] if w not in words)
                else:
                    errors.append(f"неизвестная стоп-группа: {key!r}")
            stop_words = tuple(words)
        else:
            errors.append("stop_groups: ожидался список ключей")

    min_salary = prefs.min_salary
    salary = data.get("min_salary")
    if salary is not None:
        if isinstance(salary, (int, float)) and not isinstance(salary, bool):
            min_salary = max(SALARY_SLIDER_MIN, min(SALARY_SLIDER_MAX, int(salary)))
        else:
            errors.append("min_salary: ожидалось число")

    if errors:
        return prefs, tuple(errors)
    return (
        UserSettings(
            user_id=prefs.user_id,
            city=city,
            remote=remote,
            stop_words=stop_words,
            job_types=job_types,
            min_salary=min_salary,
            digest_enabled=prefs.digest_enabled,
        ),
        (),
    )


def build_webapp_router(settings: Settings, db_path: str) -> Router:
    router = Router()

    @router.message(F.web_app_data)
    async def webapp_settings(message: Message) -> None:
        payload = message.web_app_data.data
        db = DB(db_path)
        try:
            prefs = db.get_user_settings(message.from_user.id)
            if prefs is None:
                prefs = UserSettings(user_id=message.from_user.id)
            prefs, errors = apply_webapp_payload(prefs, payload)
            if errors:
                log.warning(
                    "payload шторки от %d с ошибками: %s",
                    message.from_user.id,
                    "; ".join(errors),
                )
                await message.answer(
                    "Часть настроек из шторки не распознал — ничего не менял. "
                    "Открой шторку ещё раз."
                )
                return
            db.save_user_settings(prefs)
            found = load(db, settings, prefs, "date")
        finally:
            db.close()
        await message.answer(
            summary(prefs, has_vacancies=bool(found)),
            reply_markup=main_menu_keyboard(prefs.digest_enabled, settings.webapp.url),
        )
        if found:
            await send_slice(message, settings, db_path, "date", 0, prefs, limit=5)

    return router
