from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml

log = logging.getLogger(__name__)

DEFAULT_STOP_WORDS = (
    "продаж",
    "холодные звонки",
    "колл-центр",
    "call-центр",
    "взыскан",
    "телемаркетинг",
    "без оплаты",
    "оплата по результату",
)
DEFAULT_ALLOWED_EXPERIENCE = ("Без опыта", "Не имеет значения", "От 1 года")

DEFAULT_DROP_WORDS = ("военнослужащ", "по контракту", "беспилотн", "вахт")

# Отсев по названию вакансии: медицина, образование, торговый зал, заграничные стройки.
# Рабочие специальности и курьеры сюда больше не входят: их отбирают сферы пользователя.
DEFAULT_TITLE_DROP_WORDS = (
    "уборщик",
    "повар",
    "пекар",
    "продавец",
    "охранник",
    "дворник",
    "учител",
    "преподавател",
    "педагог",
    "воспитател",
    "репетитор",
    "врач",
    "медицин",
    "фельдшер",
    "медсестр",
    "поликлиник",
    "стоматолог",
    "фармацевт",
    "санитар",
    "египет",
    "сирия",
    "африка",
    "китай",
)

# Хост Bot API по умолчанию. TELEGRAM_PROXY подменяет его reverse-proxy-эндпоинтом
# (Cloudflare Worker), когда провайдер режет api.telegram.org: см. Settings.telegram_proxy.
DEFAULT_TELEGRAM_API = "https://api.telegram.org"
TELEGRAM_PROXY_ENV = "TELEGRAM_PROXY"
# Сколько секунд Telegram держит getUpdates (long poll). 0 — отвечать сразу.
DEFAULT_POLLING_TIMEOUT = 30


def load_dotenv(path: str | Path = ".env") -> None:
    """Мини-замена python-dotenv: только KEY=VALUE, окружение не перезаписывает."""
    file = Path(path)
    if not file.exists():
        return
    for line in file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


@dataclass
class FilterConfig:
    salary_min: int = 40000
    keep_unknown_salary: bool = True
    allowed_experience: tuple[str, ...] = DEFAULT_ALLOWED_EXPERIENCE
    stop_words: tuple[str, ...] = DEFAULT_STOP_WORDS
    drop_words: tuple[str, ...] = DEFAULT_DROP_WORDS
    title_drop_words: tuple[str, ...] = DEFAULT_TITLE_DROP_WORDS
    exclude_companies: tuple[str, ...] = ()
    max_distance_km: float = 150.0


# Валидные ключи наших фриланс-категорий (см. collectors/kwork.py CATEGORY_KEYS).
KWORK_CATEGORY_KEYS = frozenset({"texts", "design", "dev", "smm", "other"})


@dataclass
class SourcesConfig:
    superjob_base_url: str = "https://api.superjob.ru/2.0"
    superjob_key_env: str = "SUPERJOB_KEY"
    page_size: int = 40
    delay_ms: int = 300
    max_pages: int = 20
    trudvsem_base_url: str = "https://opendata.trudvsem.ru/api/v1"
    trudvsem_region: str = "5500000000000"
    trudvsem_limit: int = 150
    # hh.ru: берём выдачу из JSON-состояния страницы, API площадки закрыт (403).
    hh_enabled: bool = True
    hh_base_url: str = "https://hh.ru"
    hh_area_omsk: int = 68
    hh_area_remote: int = 113
    hh_experience: str = "noExperience"
    hh_search_period_days: int = 2
    hh_max_pages_omsk: int = 15
    hh_max_pages_remote: int = 12
    hh_delay_ms: int = 1500
    hh_proxy_env: str = "HH_PROXY"
    # Public t.me/s pages; disabled until channels are configured and verified.
    telegram_web_enabled: bool = False
    telegram_channels: tuple[str, ...] = ()
    telegram_limit: int = 30
    # Фриланс: заказы Kwork + посты из Telegram-каналов заказов.
    kwork_enabled: bool = True
    kwork_categories: tuple[str, ...] = ("texts", "design", "dev", "smm", "other")
    freelance_channels: tuple[str, ...] = ()


@dataclass
class WebAppConfig:
    """Telegram Mini App: шторка раздаётся тем же процессом, что и polling.

    `url` — публичный HTTPS-адрес из панели Amvera. Пока он не задан, кнопка
    шторки в чате не показывается, но сервер поднимается: адрес можно вписать
    позже, не пересобирая образ.
    """

    enabled: bool = True
    port: int = 80
    path: str = "/miniapp/"
    url: str | None = None


@dataclass
class Settings:
    town_omsk: int = 17
    remote_keywords: tuple[str, ...] = ()
    top_n: int = 10
    digest_hours: int = 48
    refresh_hour: int = 9
    # Фриланс: сбор каждые N часов и один утренний пуш новых заказов.
    freelance_refresh_hours: int = 3
    freelance_push_hour: int = 9
    polling_timeout: int = DEFAULT_POLLING_TIMEOUT
    poll_delay: float = 0.0
    admin_id: int | None = None
    home_lat: float | None = None
    home_lng: float | None = None
    sources: SourcesConfig = field(default_factory=SourcesConfig)
    filters: FilterConfig = field(default_factory=FilterConfig)
    webapp: WebAppConfig = field(default_factory=WebAppConfig)

    @property
    def home(self) -> tuple[float, float] | None:
        if self.home_lat is None or self.home_lng is None:
            return None
        return (self.home_lat, self.home_lng)

    @property
    def superjob_key(self) -> str | None:
        return os.environ.get(self.sources.superjob_key_env)

    @property
    def hh_proxy(self) -> str | None:
        """Резидентный прокси для hh.ru: с датацентрового IP площадка даёт 403."""
        return os.environ.get(self.sources.hh_proxy_env) or None

    @property
    def telegram_proxy(self) -> str | None:
        """База Bot API через reverse-proxy (Cloudflare Worker) или None.

        Провайдер может резать api.telegram.org — тогда все методы уходят на
        `{TELEGRAM_PROXY}/bot<token>/<method>`. Это НЕ CONNECT-прокси для aiohttp:
        воркер TLS не туннелирует (на CONNECT отвечает 400), поэтому подменяется
        именно база API. Пустое значение или мусор — работаем напрямую.
        """
        return normalize_api_base(os.environ.get(TELEGRAM_PROXY_ENV))


def parse_port(raw, default: int) -> int:
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return default
    return value if 1 <= value <= 65535 else default


def normalize_path(path: str, default: str = "/miniapp/") -> str:
    """Путь шторки со слэшами по краям: иначе относительные ссылки статики ломаются."""
    value = (path or "").strip()
    if not value:
        return default
    if not value.startswith("/"):
        value = "/" + value
    if not value.endswith("/"):
        value += "/"
    return value


def parse_enabled(raw, default: bool) -> bool:
    """`WEBAPP_ENABLED` из окружения: 0/false/no/off выключают, 1/true/yes/on включают."""
    value = (raw or "").strip().lower()
    if value in {"0", "false", "no", "off"}:
        return False
    if value in {"1", "true", "yes", "on"}:
        return True
    return default


def parse_seconds(raw, default: float) -> float:
    """Секунды из окружения/конфига: число >= 0, мусор и отрицательные — default."""
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return default
    return value if value >= 0 else default


def normalize_api_base(raw) -> str | None:
    """База Bot API из окружения: только http(s)://, с обрезанным хвостовым слэшем.

    Пустое значение и мусор дают None — бот идёт в api.telegram.org напрямую, как
    раньше. Слэш режем, потому что aiogram склеивает `{base}/bot{token}/{method}`:
    с хвостовым слэшем путь к reverse-proxy получился бы с двойным.
    """
    value = str(raw or "").strip()
    if not value:
        return None
    scheme, _, rest = value.partition("://")
    if scheme not in ("http", "https") or not rest.strip("/ "):
        log.warning(
            "%s=%r не похож на http(s)-адрес — работаю с Telegram напрямую",
            TELEGRAM_PROXY_ENV,
            value,
        )
        return None
    return value.rstrip("/")


def parse_webapp(raw, current: WebAppConfig) -> WebAppConfig:
    """Блок `webapp:` из config.yaml; `WEBAPP_URL`/`WEBAPP_ENABLED` из окружения важнее файла.

    Публичный домен известен только на хостинге, поэтому задаётся переменной в
    панели Amvera — пересобирать образ ради смены адреса не нужно.
    `WEBAPP_ENABLED=0` отключает шторку там, где наружу её выставить нельзя
    (например, сервер на телефоне без публичного адреса).
    """
    data = raw or {}
    config = WebAppConfig(
        enabled=bool(data.get("enabled", current.enabled)),
        port=parse_port(data.get("port"), current.port),
        path=normalize_path(str(data.get("path", current.path))),
        url=(str(data.get("url") or "").strip() or None),
    )
    env_url = (os.environ.get("WEBAPP_URL") or "").strip()
    if env_url:
        config.url = env_url
    config.enabled = parse_enabled(os.environ.get("WEBAPP_ENABLED"), config.enabled)
    return config


def load_config(path: str | Path = "config.yaml") -> Settings:
    file = Path(path)
    data = yaml.safe_load(file.read_text(encoding="utf-8")) if file.exists() else None
    data = data or {}
    settings = Settings()

    sources = data.get("superjob") or {}
    settings.sources.superjob_base_url = sources.get("base_url", settings.sources.superjob_base_url)
    settings.sources.superjob_key_env = sources.get("key_env", settings.sources.superjob_key_env)
    settings.sources.page_size = int(sources.get("page_size", settings.sources.page_size))
    settings.sources.delay_ms = int(sources.get("delay_ms", settings.sources.delay_ms))

    trud = data.get("trudvsem") or {}
    settings.sources.trudvsem_base_url = trud.get("base_url", settings.sources.trudvsem_base_url)
    settings.sources.trudvsem_region = str(trud.get("region", settings.sources.trudvsem_region))
    settings.sources.trudvsem_limit = int(trud.get("max_records", settings.sources.trudvsem_limit))

    hh = data.get("hh") or {}
    sources = settings.sources
    sources.hh_enabled = bool(hh.get("enabled", sources.hh_enabled))
    sources.hh_base_url = hh.get("base_url", sources.hh_base_url)
    sources.hh_area_omsk = int(hh.get("area_omsk", sources.hh_area_omsk))
    sources.hh_area_remote = int(hh.get("area_remote", sources.hh_area_remote))
    sources.hh_experience = str(hh.get("experience", sources.hh_experience))
    sources.hh_search_period_days = int(
        hh.get("search_period_days", sources.hh_search_period_days)
    )
    sources.hh_max_pages_omsk = int(hh.get("max_pages_omsk", sources.hh_max_pages_omsk))
    sources.hh_max_pages_remote = int(hh.get("max_pages_remote", sources.hh_max_pages_remote))
    sources.hh_delay_ms = int(hh.get("delay_ms", sources.hh_delay_ms))
    sources.hh_proxy_env = str(hh.get("proxy_env", sources.hh_proxy_env))

    telegram = data.get("telegram_web") or {}
    sources.telegram_web_enabled = bool(telegram.get("enabled", sources.telegram_web_enabled))
    sources.telegram_channels = tuple(
        str(channel).strip().lstrip("@")
        for channel in (telegram.get("channels") or ())
        if str(channel).strip().lstrip("@")
    )
    sources.telegram_limit = max(1, int(telegram.get("limit", sources.telegram_limit)))

    freelance = data.get("freelance") or {}
    sources.kwork_enabled = bool(freelance.get("kwork_enabled", sources.kwork_enabled))
    sources.kwork_categories = tuple(
        str(key).strip().lower()
        for key in (freelance.get("categories") or sources.kwork_categories)
        if str(key).strip().lower() in KWORK_CATEGORY_KEYS
    ) or sources.kwork_categories
    sources.freelance_channels = tuple(
        str(channel).strip().lstrip("@").lower()
        for channel in (freelance.get("channels") or ())
        if str(channel).strip().lstrip("@")
    )

    search = data.get("search") or {}
    settings.town_omsk = int(search.get("town_omsk", settings.town_omsk))
    settings.remote_keywords = tuple(search.get("remote_keywords") or ())

    filt = data.get("filter") or {}
    settings.filters.salary_min = int(filt.get("salary_min", settings.filters.salary_min))
    settings.filters.keep_unknown_salary = bool(
        filt.get("keep_unknown_salary", settings.filters.keep_unknown_salary)
    )
    if filt.get("allowed_experience"):
        settings.filters.allowed_experience = tuple(filt["allowed_experience"])
    if filt.get("stop_words"):
        settings.filters.stop_words = tuple(filt["stop_words"])
    if "drop_words" in filt:
        settings.filters.drop_words = tuple(filt["drop_words"] or ())
    if "title_drop_words" in filt:
        settings.filters.title_drop_words = tuple(filt["title_drop_words"] or ())
    settings.filters.max_distance_km = float(
        filt.get("max_distance_km", settings.filters.max_distance_km)
    )
    settings.filters.exclude_companies = tuple(filt.get("exclude_companies") or ())

    home = data.get("home") or {}
    if home.get("lat") is not None and home.get("lng") is not None:
        settings.home_lat = float(home["lat"])
        settings.home_lng = float(home["lng"])

    settings.top_n = int((data.get("rank") or {}).get("top_n", settings.top_n))
    bot = data.get("bot") or {}
    settings.digest_hours = int(bot.get("digest_hours", settings.digest_hours))
    settings.refresh_hour = int(bot.get("refresh_hour", settings.refresh_hour))
    freelance_bot = data.get("freelance") or {}
    settings.freelance_refresh_hours = max(
        1, int(freelance_bot.get("refresh_hours", settings.freelance_refresh_hours))
    )
    settings.freelance_push_hour = int(
        freelance_bot.get("push_hour", settings.freelance_push_hour)
    )
    settings.polling_timeout = int(
        parse_seconds(bot.get("polling_timeout"), settings.polling_timeout)
    )
    settings.poll_delay = parse_seconds(bot.get("poll_delay"), settings.poll_delay)
    # Тюнинг транспорта живёт в .env хоста: на телефоне long poll ломает
    # reverse-proxy (см. ThrottledSession), на Amvera он не нужен вовсе.
    settings.polling_timeout = int(
        parse_seconds(os.environ.get("TELEGRAM_POLLING_TIMEOUT"), settings.polling_timeout)
    )
    settings.poll_delay = parse_seconds(
        os.environ.get("TELEGRAM_POLL_DELAY"), settings.poll_delay
    )

    settings.webapp = parse_webapp(data.get("webapp"), settings.webapp)

    # Переменная окружения важнее файла: на хостинге секреты задаются в панели.
    admin_id = os.environ.get("ADMIN_ID") or data.get("admin_id")
    if admin_id:
        try:
            settings.admin_id = int(admin_id)
        except (TypeError, ValueError):
            settings.admin_id = None
    return settings
