from __future__ import annotations

import asyncio
import logging
import os
import time
from dataclasses import dataclass

import aiohttp

log = logging.getLogger(__name__)

OPENAI_URL = "https://api.openai.com/v1/chat/completions"
OPENAI_MODEL = "gpt-4o-mini"
YANDEX_URL = "https://llm.api.cloud.yandex.net/foundationModels/v1/completion"
YANDEX_MODEL = "yandexgpt-5.1/latest"
LLM_TIMEOUT_SECONDS = 30
DESCRIPTION_CHARS = 3000
PROMPT_TEMPLATE = (
    "Напиши короткое, цепляющее сопроводительное письмо на вакансию {title} в {company}. "
    "Текст вакансии: {description}"
)
PROFILE_PROMPT_TEMPLATE = (
    "Напиши короткое, цепляющее сопроводительное письмо на вакансию {title} в {company}. "
    "Текст вакансии: {description}\n"
    "Обязательно используй следующие навыки кандидата: {skills}.\n"
    "Опыт кандидата: {experience}."
)
SYSTEM_PROMPT = (
    "Ты помогаешь соискателю написать сопроводительное письмо на русском языке. "
    "Пиши 4-6 предложений, без канцелярита, без подписи в конце. "
    "Опирайся только на навыки и опыт из запроса, ничего не выдумывай."
)


@dataclass(frozen=True)
class LetterSource:
    title: str
    company: str | None
    description: str | None
    skills: str = ""
    experience: str = ""


def build_prompt(source: LetterSource) -> str:
    description = (source.description or "").strip()[:DESCRIPTION_CHARS]
    skills = source.skills.strip()
    experience = source.experience.strip()
    if not (skills or experience):
        return PROMPT_TEMPLATE.format(
            title=source.title,
            company=source.company or "компании",
            description=description or "описание не указано",
        )
    return PROFILE_PROMPT_TEMPLATE.format(
        title=source.title,
        company=source.company or "компании",
        description=description or "описание не указано",
        skills=skills or "не указаны, опирайся на опыт",
        experience=experience or "не указан, опирайся на навыки",
    )


def template_letter(source: LetterSource) -> str:
    company = source.company or "вашу компанию"
    return (
        f"Здравствуйте!\n\n"
        f"Меня заинтересовала вакансия «{source.title}» в {company}. "
        "Готов быстро включиться в работу, учиться и брать на себя задачи. "
        "Буду рад обсудить детали и ответить на ваши вопросы.\n\n"
        "Спасибо за внимание!"
    )


async def _openai(session: aiohttp.ClientSession, api_key: str, prompt: str) -> object:
    payload = {
        "model": OPENAI_MODEL,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": prompt},
        ],
    }
    headers = {"Authorization": f"Bearer {api_key}"}
    async with session.post(OPENAI_URL, json=payload, headers=headers) as response:
        response.raise_for_status()
        data = await response.json()
    return data["choices"][0]["message"]["content"]


async def _yandex(session: aiohttp.ClientSession, api_key: str, folder_id: str, prompt: str) -> object:
    payload = {
        "modelUri": f"gpt://{folder_id}/{YANDEX_MODEL}",
        "completionOptions": {"temperature": 0.6, "maxTokens": "800"},
        "messages": [
            {"role": "system", "text": SYSTEM_PROMPT},
            {"role": "user", "text": prompt},
        ],
    }
    headers = {"Authorization": f"Api-Key {api_key}"}
    async with session.post(YANDEX_URL, json=payload, headers=headers) as response:
        if response.status >= 400:
            body = await response.text()
            log.warning("YandexGPT HTTP %s, ответ: %s", response.status, body[:500])
            raise ValueError(f"YandexGPT HTTP {response.status}: {body[:300]}")
        data = await response.json()
    return data["result"]["alternatives"][0]["message"]["text"]


async def ask_yandex(prompt: str) -> str:
    api_key = os.environ.get("YANDEX_GPT_KEY")
    folder_id = os.environ.get("YANDEX_FOLDER_ID")
    if not (api_key and folder_id):
        raise ValueError("не заданы YANDEX_GPT_KEY или YANDEX_FOLDER_ID")
    timeout = aiohttp.ClientTimeout(total=LLM_TIMEOUT_SECONDS)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        raw = await _yandex(session, api_key, folder_id, prompt)
    if not isinstance(raw, str) or not (text := raw.strip()):
        raise ValueError("YandexGPT вернула пустой ответ или не текст")
    return text


async def generate(source: LetterSource) -> str:
    """Письмо через LLM, если задан ключ; иначе шаблон. Сбой LLM тоже уходит в шаблон."""
    openai_key = os.environ.get("OPENAI_API_KEY")
    yandex_key = os.environ.get("YANDEX_GPT_KEY")
    yandex_folder = os.environ.get("YANDEX_FOLDER_ID")
    if not openai_key and not (yandex_key and yandex_folder):
        log.warning("AI FALLBACK USED: нет OPENAI_API_KEY и пары YANDEX_GPT_KEY/YANDEX_FOLDER_ID")
        return template_letter(source)

    prompt = build_prompt(source)
    provider = "openai" if openai_key else "yandex"
    started = time.perf_counter()
    timeout = aiohttp.ClientTimeout(total=LLM_TIMEOUT_SECONDS)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            if openai_key:
                raw = await _openai(session, openai_key, prompt)
            else:
                raw = await _yandex(session, yandex_key, yandex_folder, prompt)
        if not isinstance(raw, str) or not (letter := raw.strip()):
            raise ValueError("LLM вернула пустой ответ или не текст")
    except (aiohttp.ClientError, asyncio.TimeoutError, KeyError, IndexError, TypeError, ValueError) as error:
        log.warning(
            "AI FALLBACK USED: провайдер=%s, ошибка=%s, за %.1f с",
            provider, type(error).__name__, time.perf_counter() - started,
        )
        return template_letter(source)
    log.info("AI RESPONSE SUCCESS: провайдер=%s, за %.1f с", provider, time.perf_counter() - started)
    return letter
