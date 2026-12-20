"""Коллектор заказов фриланса из публичных Telegram-каналов.

Использует тот же scrape() t.me/s/ страниц, что и источник вакансий
telegram_web, но отбирает посты с ЗАКАЗАМИ (нужно сделать), а не с
вакансиями (нужен работник). Ключевая разница: заказ публикует заказчик —
«требуется исполнить», «нужен кто сделает», «ищу мастера». Отдельный source
tg_freelance держит эти посты в разделе «Фриланс», не в ленте вакансий.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterable

from ..normalize import Vacancy
from .telegram_channels import to_vacancy as tg_to_vacancy

log = logging.getLogger(__name__)

SOURCE = "tg_freelance"

# Формулировки заказа, который надо ВЫПОЛНИТЬ (а не «ищу работу»).
ORDER_PATTERNS = (
    r"нужен\s+(?:человек|исполнитель|специалист|мастер|фрилансер|верстальщик"
    r"|дизайнер|копирайтер|программист|разработчик|редактор|монтажер)",
    r"нужно\s+(?:сделать|написать|нарисовать|сверстать|создать|сделат[ьи])",
    r"ищу\s+(?:мастера|исполнителя|специалиста|фрилансера|дизайнера"
    r"|программиста|верстальщика|копирайтера|редактора)",
    r"(?:требуется|нужны)\s+(?:услуги|помощь) ",
    r"вُзы|возьму\s+заказ",
    r"работа\s+для\s+",
    r"заказ(?:ов|ы|а)?\s+(?:есть|принимаем|на\s)",
)
ORDER_RE = re.compile("|".join(ORDER_PATTERNS), re.IGNORECASE)

_TENDER_ONE_OFF = re.compile(r"^\s*тип работы:[ \t]*разовая\b", re.I | re.M)
_TENDER_TASK = re.compile(r"^\s*задача:[ \t]*\S", re.I | re.M)
_DESIGN_PROJECT = re.compile(
    r"\b(?:разов(?:ый|ая|ое)\s+(?:заказ|проект|задача|работа|задание)|"
    r"на\s+один\s+проект|на\s+разов(?:ый|ую)\s+(?:проект|заказ|задачу))\b",
    re.I,
)
_DESIGN_NON_ORDER = re.compile(
    r"\b(?:в штат|на постоянную работу|полная занятость|оклад|"
    r"ищу работу|открыт[аы]? к заказам|возьму заказ|принимаю заказы|"
    r"предлагаю услуги|мои услуги|купить рекламу)\b",
    re.I,
)


def _channel_order(name: str, text: str) -> bool:
    if name == "digitaltender":
        return bool(_TENDER_ONE_OFF.search(text) and _TENDER_TASK.search(text))
    if name == "zakaz_design":
        return bool(
            _DESIGN_PROJECT.search(text)
            and not _DESIGN_NON_ORDER.search(text)
            and (is_order_post(text) or _TENDER_TASK.search(text))
        )
    return is_order_post(text)

BUDGET_RE = re.compile(
    r"(?:бюджет|оплата|за\s)?\s*([0-9][0-9\s]{2,8}(?:[.,][0-9]{1,3})?)\s*(?:₽|руб|р\.?|тыс)",
    re.IGNORECASE,
)

TITLE_CHARS = 120


def is_order_post(text: str) -> bool:
    """Пост — это заказ на исполнение, а не поиск работы соискателем."""
    return bool(ORDER_RE.search(text or ""))


def budget_from_text(text: str | None) -> int | None:
    if not text:
        return None
    match = BUDGET_RE.search(text.replace(" ", " ").replace(" ", " "))
    if not match:
        return None
    digits = re.sub(r"\D", "", match.group(1))
    try:
        value = int(digits)
    except ValueError:
        return None
    # Защита от 10-значных мусорных чисел и от явной даты вида 2026.
    if not 100 <= value <= 5_000_000:
        return None
    return value


def collect(
    channels: Iterable[str],
    scrape: Callable[..., list],
    limit: int = 30,
) -> list[Vacancy]:
    found: list[Vacancy] = []
    for channel in channels:
        name = str(channel).strip().lstrip("@").lower()
        if not name:
            continue
        try:
            messages = scrape(name, limit)
        except Exception as error:
            log.warning("Telegram @%s недоступен для фриланса: %s", name, error)
            continue
        for message in messages:
            if not _channel_order(name, message.text):
                continue
            date = message.date.isoformat() if message.date else None
            vacancy = tg_to_vacancy(name, message.id, message.url, message.text, date)
            # Перекладываем на наш source, чтобы пост ушёл во вкладку «Фриланс»,
            # а не в общую ленту вакансий.
            found.append(replace_source(vacancy))
    return found


def replace_source(vacancy: Vacancy) -> Vacancy:
    return Vacancy(
        key=f"{SOURCE}:{vacancy.source_id}",
        source=SOURCE,
        source_id=vacancy.source_id,
        title=vacancy.title,
        company=vacancy.company,
        salary_from=budget_from_text(vacancy.description),
        salary_to=None,
        currency=vacancy.currency,
        city=vacancy.city,
        district=vacancy.district,
        is_remote=True,
        experience=vacancy.experience,
        url=vacancy.url,
        published_at=vacancy.published_at,
        description=vacancy.description,
        lat=vacancy.lat,
        lng=vacancy.lng,
    )
