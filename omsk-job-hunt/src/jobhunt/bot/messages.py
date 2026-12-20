from __future__ import annotations

import html
from typing import NamedTuple

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from ..normalize import Vacancy
from ..render import details_text, money_text

MAX_MESSAGE = 4000
PER_MESSAGE = 8
SITE_NAMES = {
    "hh": "hh.ru",
    "superjob": "SuperJob",
    "trudvsem": "trudvsem.ru",
    "kwork": "Kwork",
    "tg_freelance": "Telegram",
    "telegram_web": "Telegram",
}


class Page(NamedTuple):
    text: str
    keyboard: InlineKeyboardMarkup | None


EMPTY_FEED_TEXT = (
    "По твоим фильтрам пока пусто 😔\n"
    "Попробуй:\n"
    "• Снизить минимальную ЗП (например, до 30 000 ₽)\n"
    "• Добавить сферы в ⚙️ Настройках\n"
    "• Заглянуть позже (база обновляется каждые 48 часов)"
)

EMPTY_DB_TEXT = (
    "База пока пустая — вакансии ещё не успели собраться 😴\n"
    "Дело не в твоих фильтрах: сбор стартует сам сразу после запуска бота "
    "и потом каждые 48 часов.\n"
    "Загляни сюда через пару минут."
)

DONATE_TEXT = (
    "Привет! Я делаю этого бота один, в свободное время. "
    "Если он экономит твоё время, ты можешь поддержать проект. "
    "Любая сумма — мотивация пилить новые фичи! 🚀"
)

DONATION_THANKS = (
    "Огромное спасибо за поддержку! 🫶 Ты лучший. "
    "Твой вклад помогает боту становиться лучше."
)

NO_ACCESS_TEXT = "Нет доступа."
REFRESH_START_TEXT = "Начинаю сбор вакансий..."
REFRESH_FAILED_TEXT = "Сбор не удался, подробности в логах."
STATS_FAILED_TEXT = "Не удалось прочитать статистику, подробности в логах."


def vacancy_html(index: int, vacancy: Vacancy, home: tuple[float, float] | None = None) -> str:
    lines = [f"<b>{index}. {html.escape(vacancy.title)}</b>"]
    if vacancy.company:
        lines.append(f"<i>{html.escape(vacancy.company)}</i>")
    lines.append(f"<b>{html.escape(money_text(vacancy))}</b>")
    lines.append(html.escape(details_text(vacancy, home)))
    return "\n".join(lines)


def open_keyboard(indexed: list[tuple[int, Vacancy]]) -> InlineKeyboardMarkup | None:
    rows = [
        [
            InlineKeyboardButton(
                text=f"{index}. Открыть на {SITE_NAMES.get(vacancy.source, vacancy.source)}",
                url=vacancy.url,
            )
        ]
        for index, vacancy in indexed
        if vacancy.url
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows) if rows else None


def render_pages(
    vacancies: list[Vacancy],
    start_index: int = 1,
    home: tuple[float, float] | None = None,
    per_message: int = PER_MESSAGE,
) -> list[Page]:
    pages: list[Page] = []
    for offset in range(0, len(vacancies), per_message):
        chunk = vacancies[offset : offset + per_message]
        indexed = [(start_index + offset + position, vacancy) for position, vacancy in enumerate(chunk)]
        text = "\n\n".join(vacancy_html(index, vacancy, home) for index, vacancy in indexed)
        pages.append(Page(text=text, keyboard=open_keyboard(indexed)))
    return pages
