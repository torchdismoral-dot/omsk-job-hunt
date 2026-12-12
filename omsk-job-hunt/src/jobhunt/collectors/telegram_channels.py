from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterable

from ..normalize import Vacancy

log = logging.getLogger(__name__)

SOURCE = "telegram_web"
KEYWORDS = ("ищу", "вакансия", "работа", "требуется", "набираем", "ищем")
KEYWORD_RE = re.compile("|".join(re.escape(word) for word in KEYWORDS), re.IGNORECASE)
TITLE_CHARS = 120


def is_candidate_post(text: str) -> bool:
    return bool(KEYWORD_RE.search(text or ""))


def to_vacancy(channel: str, message_id: int, url: str, text: str, date: str | None) -> Vacancy:
    first_line = (text or "").strip().splitlines()[0] if (text or "").strip() else ""
    return Vacancy(
        key=f"{SOURCE}:{channel}/{message_id}",
        source=SOURCE,
        source_id=f"{channel}/{message_id}",
        title=first_line[:TITLE_CHARS] or f"Пост @{channel}",
        company=f"@{channel}",
        city="Омск",
        url=url,
        published_at=date,
        description=text,
    )


def collect(
    channels: Iterable[str],
    scrape: Callable[..., list],
    limit: int = 30,
) -> list[Vacancy]:
    found: list[Vacancy] = []
    for channel in channels:
        name = channel.strip().lstrip("@").lower()
        if not name:
            continue
        try:
            messages = scrape(name, limit)
        except Exception as error:
            log.warning("Telegram @%s недоступен: %s", name, error)
            continue
        for message in messages:
            if not is_candidate_post(message.text):
                continue
            date = message.date.isoformat() if message.date else None
            found.append(to_vacancy(name, message.id, message.url, message.text, date))
    return found


def save(vacancies: Iterable[Vacancy], db) -> int:
    """Число вакансий, которых раньше не было в базе."""
    return sum(1 for vacancy in vacancies if db.upsert(vacancy))
