from __future__ import annotations

import html
import logging
import os
import re

import aiohttp

from .cover_letter import DESCRIPTION_CHARS, LLM_TIMEOUT_SECONDS, YANDEX_URL

log = logging.getLogger(__name__)

PREFIX = "Что нужно знать: "
EMPTY_TEXT = "Описание скрыто работодателем. Откройте вакансию на hh.ru, чтобы узнать детали."
FALLBACK_CHARS = 400
SYSTEM_PROMPT = (
    "Ты помогаешь соискателю быстро понять вакансию. Ответь по-русски, 2-4 коротких предложения. "
    "Опиши главное: задачи, требования, график и условия. Не выдумывай того, чего нет в тексте."
)
TAG_RE = re.compile(r"<[^>]+>")
SPACE_RE = re.compile(r"\s+")
SENTENCE_RE = re.compile(r"(?<=[.!?])\s+")


def plain(raw: str) -> str:
    return SPACE_RE.sub(" ", html.unescape(TAG_RE.sub(" ", raw))).strip()


def fallback(text: str) -> str:
    head = " ".join(SENTENCE_RE.split(text)[:2])
    return PREFIX + head[:FALLBACK_CHARS].rstrip()


async def _yandex(session: aiohttp.ClientSession, api_key: str, folder_id: str, text: str) -> str:
    payload = {
        "modelUri": f"gpt://{folder_id}/yandexgpt-lite",
        "completionOptions": {"temperature": 0.3, "maxTokens": "300"},
        "messages": [
            {"role": "system", "text": SYSTEM_PROMPT},
            {"role": "user", "text": text},
        ],
    }
    headers = {"Authorization": f"Api-Key {api_key}"}
    async with session.post(YANDEX_URL, json=payload, headers=headers) as response:
        response.raise_for_status()
        data = await response.json()
    return data["result"]["alternatives"][0]["message"]["text"].strip()


async def generate(description: str | None) -> str:
    """Краткая сводка через YandexGPT; без ключа или при сбое — первые предложения описания."""
    text = plain(description or "")[:DESCRIPTION_CHARS]
    if not text:
        return EMPTY_TEXT
    api_key = os.environ.get("YANDEX_GPT_KEY")
    folder_id = os.environ.get("YANDEX_FOLDER_ID")
    if not (api_key and folder_id):
        return fallback(text)
    timeout = aiohttp.ClientTimeout(total=LLM_TIMEOUT_SECONDS)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            reply = await _yandex(session, api_key, folder_id, text)
    except (aiohttp.ClientError, KeyError, IndexError, TypeError, ValueError) as error:
        log.warning("YandexGPT недоступен, отдаём выдержку из описания: %s", error)
        return fallback(text)
    return PREFIX + reply
