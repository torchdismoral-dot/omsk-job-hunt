from __future__ import annotations

import json
import logging

from .cover_letter import ask_yandex

log = logging.getLogger(__name__)

IMPROVE_PROMPT_TEMPLATE = (
    "Ты профессиональный карьерный консультант. Перепиши эти навыки и опыт, чтобы они звучали "
    "максимально привлекательно для HR, но не придумывай новые факты. Выдай результат красивым текстом.\n"
    "Верни ответ строго одним JSON-объектом без пояснений и без markdown, в формате "
    '{{"skills": "...", "experience": "..."}}. Если поле пустое, верни для него пустую строку.\n'
    "Навыки: {skills}\n"
    "Опыт: {experience}"
)


def improve_prompt(skills: str, experience: str) -> str:
    return IMPROVE_PROMPT_TEMPLATE.format(
        skills=skills or "не указаны",
        experience=experience or "не указан",
    )


def parse_improved(raw: str) -> dict | None:
    start, end = raw.find("{"), raw.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        data = json.loads(raw[start:end + 1])
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    skills, experience = data.get("skills"), data.get("experience")
    if not isinstance(skills, str) or not isinstance(experience, str):
        return None
    return {"skills": skills.strip(), "experience": experience.strip()}


async def improve(skills: str, experience: str) -> dict:
    raw = await ask_yandex(improve_prompt(skills, experience))
    improved = parse_improved(raw)
    if improved is None:
        raise ValueError("YandexGPT вернула ответ без JSON с полями skills и experience")
    return improved
