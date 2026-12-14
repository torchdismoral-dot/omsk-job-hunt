from __future__ import annotations

import html
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from types import SimpleNamespace

BASE_URL = "https://t.me/s/"
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
_MESSAGE_RE = re.compile(
    r'<div class="tgme_widget_message_wrap[^\"]*"[^>]*>(.*?)(?=<div class="tgme_widget_message_wrap|$)',
    re.DOTALL,
)


class TelegramWebError(RuntimeError):
    """Ошибка получения/разбора публичной страницы канала."""


def _get_page(channel: str, timeout: float = 15) -> str:
    url = BASE_URL + urllib.parse.quote(channel, safe="")
    request = urllib.request.Request(
        url,
        headers={"User-Agent": DEFAULT_USER_AGENT, "Accept-Language": "ru-RU,ru;q=0.9"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.read().decode("utf-8", "replace")
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise TelegramWebError(f"HTTP-ошибка при чтении @{channel}: {error}") from error


def _parse_messages(channel: str, page: str, limit: int) -> list[SimpleNamespace]:
    messages = []
    for match in _MESSAGE_RE.finditer(page):
        block = match.group(1)
        post_match = re.search(r'data-post="([^"]+)"', block)
        if not post_match:
            continue
        post_id = post_match.group(1)
        post_channel, _, raw_id = post_id.partition("/")
        try:
            message_id = int(raw_id)
        except ValueError:
            continue
        text_match = re.search(
            r'<div class="tgme_widget_message_text[^\"]*"[^>]*>(.*?)</div>',
            block,
            re.DOTALL,
        )
        if not text_match:
            continue
        text = re.sub(r"<br\s*/?>", "\n", text_match.group(1), flags=re.IGNORECASE)
        text = html.unescape(re.sub(r"<[^>]+>", "", text)).strip()
        if not text:
            continue
        date_match = re.search(r'<time[^>]*datetime="([^"]+)"', block)
        try:
            date = datetime.fromisoformat(date_match.group(1).replace("Z", "+00:00")) if date_match else None
        except ValueError:
            date = None
        link_match = re.search(r'<a[^>]+class="tgme_widget_message_date"[^>]+href="([^"]+)"', block)
        url = html.unescape(link_match.group(1)) if link_match else f"https://t.me/{post_channel}/{message_id}"
        messages.append(SimpleNamespace(id=message_id, text=text, url=url, date=date))
    messages.sort(key=lambda message: message.id, reverse=True)
    return messages[:max(0, limit)]


def scrape(channel: str, limit: int = 30) -> list[SimpleNamespace]:
    """Получает последние посты публичного канала через t.me/s/ без API-ключа."""
    page = _get_page(channel)
    messages = _parse_messages(channel, page, limit)
    if not messages and "tgme_widget_message" not in page:
        raise TelegramWebError(f"Публичные посты @{channel} не найдены")
    return messages
