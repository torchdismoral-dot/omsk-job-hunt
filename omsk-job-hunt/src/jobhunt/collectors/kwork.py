"""Коллектор фриланс-заказов Kwork.

Данные берутся из публичной страницы kwork.ru/projects без логина: разметка
содержит script с `window.stateData = {...}`, внутри которого
wantsListData.pagination.data — список свежих заказов. Это открытые данные,
никакого обхода защиты: обычная загрузка страницы, которую видит браузер.

Не отправляем никаких данных, не авторизуемся; при ошибке источник просто
пропускается — отказ Kwork не должен ронять ночной сбор вакансий.
"""

from __future__ import annotations

import html as html_module
import json
import logging
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable

from ..normalize import Vacancy

log = logging.getLogger(__name__)

SOURCE = "kwork"
BASE_URL = "https://kwork.ru/projects"
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
TIMEOUT = 20
MAX_RESPONSE_BYTES = 3_000_000

# Подкатегории, которые показываем пользователям (id Kwork -> наш ключ).
# Названия наших категорий меняются редко; соответствие id проверяется в тестах.
CATEGORY_KEYS: dict[str, str] = {
    "texts": (35, 74, 75, 235, 303),          # Тексты и переводы (все подкатегории)
    "design": (28, 24, 306),                  # Дизайн: арт, веб/мобильный, ИИ-картинки
    "dev": (41, 38, 39, 79, 80, 255),         # Разработка и IT: сайты, боты, приложения
    "smm": (112, 46, 113),                    # Соцсети, маркетплейсы, базы контактов
    "other": (),                              # Всё остальное без своего раздела
}

FREELANCE_CATEGORIES: tuple[str, ...] = ("texts", "design", "dev", "smm", "other")

CATEGORY_LABELS: dict[str, str] = {
    "texts": "✍️ Тексты и переводы",
    "design": "🎨 Дизайн",
    "dev": "💻 Сайты, боты и код",
    "smm": "📱 Соцсети и реклама",
    "other": "📦 Другое",
}


class KworkError(RuntimeError):
    """Ошибка получения или разбора ленты заказов."""


def _state_data(page: str) -> dict:
    """Достаёт window.stateData = {...} из первого подходящего script-блока."""
    marker = page.find("wantsListData")
    if marker < 0:
        raise KworkError("На странице kwork нет данных о заказах")
    start = page.rfind("<script", 0, marker)
    end = page.find("</script>", marker)
    if start < 0 or end < 0:
        raise KworkError("Не найден script с данными kwork")
    blob = page[page.find(">", start) + 1 : end]
    for chunk in re.split(r";(?=window\.)", blob):
        if "wantsListData" not in chunk:
            continue
        match = re.match(r"window\.(\w+)\s*=\s*(.*)", chunk, re.S)
        if not match:
            continue
        try:
            data = json.loads(match.group(2).rstrip(";"))
        except ValueError as error:
            raise KworkError(f"kwork: битый JSON ({error})") from error
        if isinstance(data, dict) and data.get("wantsListData"):
            return data
    raise KworkError("В script-блоке kwork нет wantsListData")


def _clean_text(raw: object, limit: int = 400) -> str | None:
    text = html_module.unescape(str(raw or "")).strip()
    return " ".join(text.split())[:limit] or None


def _category_key(category_id: object) -> str:
    try:
        numeric = int(category_id)
    except (TypeError, ValueError):
        return "other"
    for key, ids in CATEGORY_KEYS.items():
        if key != "other" and numeric in ids:
            return key
    return "other"


def to_vacancy(obj: dict) -> Vacancy | None:
    """Заказ -> Vacancy; None для мусора без id или неактивных."""
    try:
        item_id = int(obj["id"])
    except (KeyError, TypeError, ValueError):
        return None
    if str(obj.get("status") or "").lower() not in ("", "active"):
        return None
    title = _clean_text(obj.get("name"), limit=140)
    if not title:
        return None
    price = obj.get("priceLimit")
    salary_from = None
    try:
        number = int(float(price))
        if number > 0:
            salary_from = number
    except (TypeError, ValueError):
        pass
    user = obj.get("user") or {}
    username = _clean_text(user.get("username"), limit=40)
    date_created = _clean_text(obj.get("date_create"), limit=32)
    category_id = obj.get("category_id")
    try:
        source_id = f"{int(category_id)}/{item_id}" if category_id is not None else str(item_id)
    except (TypeError, ValueError):
        source_id = str(item_id)
    return Vacancy(
        key=f"{SOURCE}:{source_id}",
        source=SOURCE,
        source_id=source_id,
        title=title,
        company=f"@{username}" if username else "Kwork",
        salary_from=salary_from,
        salary_to=None,
        city="Омск",
        is_remote=True,
        url=f"https://kwork.ru/projects/view/{item_id}",
        published_at=date_created,
        description=_clean_text(obj.get("description"), limit=1200),
    )


def parse_state(data: dict) -> list[Vacancy]:
    """Все валидные заказы из уже разобранного stateData."""
    pagination = (data.get("wantsListData") or {}).get("pagination") or {}
    items = pagination.get("data") or []
    result = []
    for obj in items:
        vacancy = to_vacancy(obj)
        if vacancy is None:
            continue
        # Категория хранится как метка в описании — отдельное поле БД не нужно:
        # ключ категории восстанавливается из source_id при выдаче.
        result.append(vacancy)
    return result


def fetch_page(
    category_id: int, page: int = 1, opener: Callable[[str], str] | None = None
) -> dict:
    """Загружает страницу категории и возвращает разобранный stateData.

    opener подменяется в тестах; по умолчанию — urllib со своим User-Agent.
    """
    if opener is None:
        def default_opener(url: str) -> str:
            request = urllib.request.Request(
                url,
                headers={"User-Agent": DEFAULT_USER_AGENT, "Accept-Language": "ru-RU,ru;q=0.9"},
            )
            with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
                payload = response.read(MAX_RESPONSE_BYTES + 1)
            if len(payload) > MAX_RESPONSE_BYTES:
                raise KworkError(f"kwork: страница больше {MAX_RESPONSE_BYTES} байт")
            return payload.decode("utf-8", "replace")

        opener = default_opener
    query = urllib.parse.urlencode({"c": category_id, "page": max(1, page)})
    return _state_data(opener(f"{BASE_URL}?{query}"))


def collect_category(
    category_id: int,
    pages: int = 1,
    opener: Callable[[str], str] | None = None,
) -> list[Vacancy]:
    """Свежие заказы одной подкатегории Kwork (до `pages` страниц)."""
    found: list[Vacancy] = []
    seen: set[str] = set()
    for number in range(1, max(1, pages) + 1):
        try:
            data = fetch_page(category_id, number, opener)
        except KworkError as error:
            log.warning("kwork c=%s страница %s: %s", category_id, number, error)
            break
        vacancies = parse_state(data)
        fresh = [v for v in vacancies if v.key not in seen]
        if not fresh:
            break
        seen.update(v.key for v in fresh)
        found.extend(fresh)
    return found


def collect(settings, opener: Callable[[str], str] | None = None) -> list[Vacancy]:
    """Заказы всех включённых подкатегорий (settings.sources.kwork_categories)."""
    collected: list[Vacancy] = []
    seen: set[str] = set()
    for raw_id in settings:
        try:
            category_id = int(raw_id)
        except (TypeError, ValueError):
            continue
        for vacancy in collect_category(category_id, opener=opener):
            if vacancy.key in seen:
                continue
            seen.add(vacancy.key)
            collected.append(vacancy)
    return collected


def iter_ids(keys: Iterable[str]) -> tuple[int, ...]:
    """Ключи наших категорий -> кортеж id подкатегорий Kwork."""
    ids: list[int] = []
    for key in keys:
        for numeric in CATEGORY_KEYS.get(key, ()):
            if numeric not in ids:
                ids.append(numeric)
    return tuple(ids)


def category_for_source(source_id: str) -> str:
    """Восстанавливает категорию по ID раздела Kwork или каналу Telegram."""
    raw = source_id.partition("/")[0]
    if raw == "zakaz_design":
        return "design"
    try:
        numeric = int(raw)
    except ValueError:
        return "other"
    return _category_key(numeric)
