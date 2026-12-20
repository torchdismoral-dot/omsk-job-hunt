from __future__ import annotations

import logging
from dataclasses import dataclass, field

from .collectors.kwork import iter_ids as kwork_iter_ids
from .collectors.kwork import collect_category as kwork_collect_category
from .collectors.tg_freelance import collect as tg_freelance_collect
from .collectors.telegram_channels import collect as collect_telegram
from .collectors.telegram_web import scrape as scrape_telegram
from .config import Settings
from .db import DB, FREELANCE_SOURCES, _now
from .filters import find_flags, is_relevant
from .hh import HHClient, HHError
from .normalize import Vacancy, from_hh, from_superjob, from_trudvsem
from .superjob import SuperJobClient, SuperJobError
from .trudvsem import TrudvsemClient, TrudvsemError

REMOTE_MAX_PAGES = 5
log = logging.getLogger(__name__)


@dataclass
class RawBundle:
    """Сырые ответы площадок и ошибки тех, что не пустили.

    Каждый источник собирается независимо: отказ SuperJob или trudvsem не
    должен обнулять уже полученные данные и остальной сбор.
    """

    superjob: list[dict] = field(default_factory=list)
    trudvsem: list[dict] = field(default_factory=list)
    hh: list[dict] = field(default_factory=list)
    telegram_web: list[Vacancy] = field(default_factory=list)
    freelance: list[Vacancy] = field(default_factory=list)
    hh_error: str | None = None
    errors: dict[str, str] = field(default_factory=dict)

    def all_errors(self) -> dict[str, str]:
        """Ошибки по источникам, включая hh_error (поле осталось для совместимости)."""
        errors = dict(self.errors)
        if self.hh_error:
            errors.setdefault("hh", self.hh_error)
        return errors


def evaluate(
    raw_superjob, raw_trudvsem, settings: Settings, raw_hh=(), raw_telegram=(),
    raw_freelance=(),
) -> tuple[list[Vacancy], set[str]]:
    # None вместо списка — «источник не собирался», удобно в partial-прогонах.
    raw_superjob = raw_superjob if raw_superjob is not None else ()
    raw_trudvsem = raw_trudvsem if raw_trudvsem is not None else ()
    raw_hh = raw_hh if raw_hh is not None else ()
    raw_telegram = raw_telegram if raw_telegram is not None else ()
    raw_freelance = raw_freelance if raw_freelance is not None else ()
    """Подходящие вакансии и ключи полученных, но отброшенных фильтрами.

    Фриланс (kwork/tg_freelance) идёт мимо job-фильтров: это заказы без
    города и опыта, у них своя вкладка. Стоп-слова применяются — мусор
    («1xbet», «без оплаты») выбрасывать тоже нужно.
    """
    seen: set[str] = set()
    result: list[Vacancy] = []
    rejected: set[str] = set()

    def add(normalizer, raw: dict) -> None:
        try:
            vacancy = normalizer(raw)
        except (KeyError, TypeError, ValueError, AttributeError):
            return
        add_vacancy(vacancy)

    def add_freelance(vacancy: Vacancy) -> None:
        if vacancy.key in seen:
            return
        seen.add(vacancy.key)
        # Только стоп-слова; город/опыт/порог ЗП к заказам фриланса не применяются.
        vacancy.red_flags = find_flags(vacancy, settings.filters.stop_words)
        if not vacancy.red_flags:
            result.append(vacancy)
        else:
            rejected.add(vacancy.key)

    def add_vacancy(vacancy: Vacancy) -> None:
        if vacancy.key in seen:
            return
        seen.add(vacancy.key)
        vacancy.red_flags = find_flags(vacancy, settings.filters.stop_words)
        if not vacancy.red_flags and is_relevant(vacancy, settings.filters, settings.home):
            result.append(vacancy)
        else:
            rejected.add(vacancy.key)

    for obj in raw_superjob:
        add(from_superjob, obj)
    for vac in raw_trudvsem:
        add(from_trudvsem, vac)
    for obj in raw_hh:
        add(from_hh, obj)
    for vacancy in raw_telegram:
        add_vacancy(vacancy)
    for order in raw_freelance:
        add_freelance(order)
    return result, rejected


def build(
    raw_superjob, raw_trudvsem, settings: Settings, raw_hh=(), raw_telegram=(),
    raw_freelance=(),
) -> list[Vacancy]:
    """Нормализует и фильтрует сырые ответы площадок."""
    return evaluate(raw_superjob, raw_trudvsem, settings, raw_hh, raw_telegram, raw_freelance)[0]


def _hh_clients(settings: Settings) -> list[HHClient]:
    """Два прогона: офис по Омску и удалёнка по всей России."""
    cfg = settings.sources
    common = {
        "base_url": cfg.hh_base_url,
        "experience": cfg.hh_experience,
        "search_period_days": cfg.hh_search_period_days,
        "delay_ms": cfg.hh_delay_ms,
        "proxy": settings.hh_proxy,
    }
    clients = [HHClient(area=cfg.hh_area_omsk, max_pages=cfg.hh_max_pages_omsk, **common)]
    if cfg.hh_area_remote:
        clients.append(
            HHClient(
                area=cfg.hh_area_remote,
                remote=True,
                max_pages=cfg.hh_max_pages_remote,
                **common,
            )
        )
    return clients


def _fetch_hh(settings: Settings) -> tuple[list[dict], str | None]:
    """hh — источник необязательный: отказ не должен ронять сбор SuperJob."""
    if not settings.sources.hh_enabled:
        return [], None
    collected: list[dict] = []
    errors: list[str] = []
    for client in _hh_clients(settings):
        try:
            collected.extend(client.fetch_all())
        except HHError as error:
            log.warning("hh пропущен: %s", error)
            errors.append(str(error))
        except Exception as error:  # площадка меняет разметку — пишем и живём дальше
            log.exception("hh: неожиданный сбой сбора")
            errors.append(f"hh: {error}")
    return collected, "; ".join(errors) or None


def _fetch_superjob(settings: Settings) -> tuple[list[dict], str | None]:
    """Офис по Омску плюс удалёнка. Источник основной, но не единственный."""
    cfg = settings.sources
    try:
        client = SuperJobClient(
            key=settings.superjob_key or "",
            base_url=cfg.superjob_base_url,
            page_size=cfg.page_size,
            delay_ms=cfg.delay_ms,
        )
        office = client.fetch_all(
            max_pages=cfg.max_pages,
            town=settings.town_omsk,
            period=2,
            order_field="date",
            order_direction="desc",
        )
        remote = client.fetch_all(
            max_pages=REMOTE_MAX_PAGES,
            place_of_work=2,
            period=2,
            order_field="date",
            order_direction="desc",
        )
        return office + remote, None
    except SuperJobError as error:
        log.warning("SuperJob пропущен: %s", error)
        return [], str(error)
    except Exception as error:  # сеть/разметка — пишем и живём дальше
        log.exception("SuperJob: неожиданный сбой сбора")
        return [], f"superjob: {error}"


def _fetch_trudvsem(settings: Settings) -> tuple[list[dict], str | None]:
    """Финляндский источник тоже необязательный: таймаут не роняет прогон."""
    cfg = settings.sources
    try:
        client = TrudvsemClient(
            base_url=cfg.trudvsem_base_url,
            region=cfg.trudvsem_region,
            limit=cfg.trudvsem_limit,
        )
        return client.fetch_all(), None
    except TrudvsemError as error:
        log.warning("trudvsem пропущен: %s", error)
        return [], str(error)
    except Exception as error:
        log.exception("trudvsem: неожиданный сбой сбора")
        return [], f"trudvsem: {error}"


def _fetch_telegram(settings: Settings) -> tuple[list[Vacancy], str | None]:
    cfg = settings.sources
    if not cfg.telegram_web_enabled or not cfg.telegram_channels:
        return [], None
    errors: list[str] = []

    def scrape(channel: str, limit: int):
        try:
            return scrape_telegram(channel, limit)
        except Exception as error:
            errors.append(f"@{channel}: {error}")
            raise

    collected = collect_telegram(cfg.telegram_channels, scrape, cfg.telegram_limit)
    return collected, "; ".join(errors) or None


def _fetch_freelance(settings: Settings) -> tuple[list[Vacancy], str | None]:
    """Фриланс: заказы Kwork + посты из Telegram-каналов заказов.

    Источник необязательный: отказ Kwork не должен мешать сбору вакансий.
    """
    cfg = settings.sources
    if not cfg.kwork_enabled and not cfg.freelance_channels:
        return [], None
    errors: list[str] = []
    orders: list[Vacancy] = []
    seen: set[str] = set()

    if cfg.kwork_enabled:
        for category_id in kwork_iter_ids(cfg.kwork_categories):
            try:
                found = kwork_collect_category(category_id)
            except Exception as error:  # сеть/разметка — живём дальше без источника
                log.warning("kwork c=%s пропущен: %s", category_id, error)
                errors.append(f"kwork c={category_id}: {error}")
                continue
            for vacancy in found:
                if vacancy.key not in seen:
                    seen.add(vacancy.key)
                    orders.append(vacancy)

    if cfg.freelance_channels:
        def scrape(channel: str, limit: int):
            try:
                return scrape_telegram(channel, limit)
            except Exception as error:
                errors.append(f"freelance @{channel}: {error}")
                raise

        for order in tg_freelance_collect(cfg.freelance_channels, scrape, cfg.telegram_limit):
            if order.key not in seen:
                seen.add(order.key)
                orders.append(order)

    return orders, "; ".join(errors) or None


def fetch_raw(settings: Settings, freelance_only: bool = False) -> RawBundle:
    """Сбор источников. freelance_only — быстрый прогон только фриланса."""
    if freelance_only:
        freelance, freelance_error = _fetch_freelance(settings)
        errors = {"freelance": freelance_error} if freelance_error else {}
        return RawBundle(freelance=freelance, errors=errors)
    superjob, superjob_error = _fetch_superjob(settings)
    trudvsem, trudvsem_error = _fetch_trudvsem(settings)
    hh, hh_error = _fetch_hh(settings)
    telegram_web, telegram_error = _fetch_telegram(settings)
    freelance, freelance_error = _fetch_freelance(settings)
    errors: dict[str, str] = {}
    if superjob_error:
        errors["superjob"] = superjob_error
    if trudvsem_error:
        errors["trudvsem"] = trudvsem_error
    if hh_error:
        errors["hh"] = hh_error
    if telegram_error:
        errors["telegram_web"] = telegram_error
    if freelance_error:
        errors["freelance"] = freelance_error
    return RawBundle(
        superjob=superjob,
        trudvsem=trudvsem,
        hh=hh,
        telegram_web=telegram_web,
        freelance=freelance,
        hh_error=hh_error,
        errors=errors,
    )


def refresh(settings: Settings, db: DB, freelance_only: bool = False) -> dict:
    started_at = _now()
    raw = fetch_raw(settings, freelance_only=freelance_only)
    vacancies, rejected = evaluate(
        raw.superjob, raw.trudvsem, settings, raw.hh, raw.telegram_web
    )
    freelance_vacancies, freelance_rejected = evaluate(
        None, None, settings, (), (), raw.freelance
    )
    fresh = 0
    broken = 0
    for vacancy in vacancies:
        try:
            if db.upsert(vacancy):
                fresh += 1
        except Exception as error:  # одна битая строка не роняет весь прогон
            broken += 1
            log.warning("не сохранилась %s: %s", vacancy.key, error)
    for order in freelance_vacancies:
        try:
            if db.upsert(order):
                fresh += 1
        except Exception as error:
            broken += 1
            log.warning("не сохранился заказ фриланса %s: %s", order.key, error)
    deactivated = db.deactivate(rejected | freelance_rejected)
    stats = {
        "fetched": (
            len(raw.superjob) + len(raw.trudvsem) + len(raw.hh)
            + len(raw.telegram_web) + len(raw.freelance)
        ),
        "relevant": len(vacancies) + len(freelance_vacancies),
        "fresh": fresh,
        "deactivated": deactivated,
        "total": db.count(),
        "superjob_fetched": len(raw.superjob),
        "trudvsem_fetched": len(raw.trudvsem),
        "hh_fetched": len(raw.hh),
        "telegram_web_fetched": len(raw.telegram_web),
        "freelance_fetched": len(raw.freelance),
    }
    errors = raw.all_errors()
    if raw.hh_error:
        stats["hh_error"] = raw.hh_error
    if broken:
        stats["broken"] = broken
        errors["db"] = f"не сохранилось строк: {broken}"
    if errors:
        stats["errors"] = errors
    try:
        db.record_run(stats, started_at)
    except Exception as error:
        log.warning("история прогонов не записана: %s", error)
    return stats
