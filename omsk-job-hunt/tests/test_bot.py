import asyncio
import time

import pytest
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.exceptions import TelegramNetworkError
from aiogram.methods import GetMe, GetUpdates

from jobhunt.bot.app import (
    ThrottledSession,
    build_bot,
    build_session,
    describe_update,
    poll_forever,
)
from jobhunt.bot.keyboards import main_menu_keyboard, more_keyboard
from jobhunt.bot.messages import render_pages, vacancy_html
from jobhunt.config import DEFAULT_TELEGRAM_API, Settings
from jobhunt.normalize import Vacancy


def V(**kw):
    base = dict(
        key="superjob:1",
        source="superjob",
        source_id="1",
        title="Оператор",
        company="ООО Тест",
        salary_from=50000,
        currency="RUB",
        city="Омск",
        url="https://example.org/1",
        published_at="2026-11-25",
    )
    base.update(kw)
    return Vacancy(**base)


def test_title_is_escaped():
    out = vacancy_html(1, V(title="Оператор <b>смены</b>"))
    assert out.startswith("<b>1. ")
    assert "&lt;b&gt;" in out
    assert "<b>смены</b>" not in out


def test_company_italic_and_salary_bold_on_own_line():
    out = vacancy_html(3, V())
    assert "<i>ООО Тест</i>" in out
    assert out.splitlines()[1] == "<i>ООО Тест</i>"
    assert out.splitlines()[2] == "<b>от 50 000 ₽</b>"
    assert "25.11" in out
    assert "https://example.org/1" not in out


def test_published_today_shown_as_today():
    from datetime import date

    from jobhunt.render import date_text

    assert date_text(V(published_at=date.today().isoformat())) == "сегодня"
    assert date_text(V(published_at="2020-01-02")) == "02.01"


def test_company_is_escaped_inside_italic():
    out = vacancy_html(1, V(company="<script>"))
    assert "<i>&lt;script&gt;</i>" in out


def test_each_vacancy_gets_open_button():
    page = render_pages([V(key="hh:1", source="hh"), V(key="superjob:2", source="superjob", url="https://example.org/2")])[0]
    buttons = [row[0] for row in page.keyboard.inline_keyboard]
    assert [b.text for b in buttons] == ["1. Открыть на hh.ru", "2. Открыть на SuperJob"]
    assert [b.url for b in buttons] == ["https://example.org/1", "https://example.org/2"]


def test_pages_split_by_eight():
    vacancies = [V(key=str(i)) for i in range(20)]
    pages = render_pages(vacancies)
    assert len(pages) == 3
    assert pages[0].text.startswith("<b>1. ")
    assert "<b>9. " in pages[1].text
    assert "<b>17. " in pages[2].text


def test_numbering_continues_from_offset():
    pages = render_pages([V(key=str(i)) for i in range(4)], start_index=11)
    assert pages[0].text.startswith("<b>11. ")


def test_page_fits_telegram_limit():
    vacancies = [V(title="Очень длинное название вакансии " * 5) for _ in range(20)]
    for page in render_pages(vacancies):
        assert len(page.text) < 4096


def test_modes_keyboard_callbacks():
    keyboard = main_menu_keyboard()
    first_row = [button.callback_data for button in keyboard.inline_keyboard[0]]
    assert first_row == ["top:date", "top:salary", "top:distance"]


def test_digest_toggle_button_reflects_state():
    on = [button.text for row in main_menu_keyboard(True).inline_keyboard for button in row]
    off = [button.text for row in main_menu_keyboard(False).inline_keyboard for button in row]
    assert "🔔 Рассылка: вкл" in on
    assert "🔕 Рассылка: выкл" in off
    callbacks = [
        button.callback_data
        for row in main_menu_keyboard(False).inline_keyboard
        for button in row
    ]
    assert "digest:toggle" in callbacks


def test_digest_grid_does_not_shift_on_restart():
    from datetime import datetime, timedelta, timezone

    from jobhunt.bot.app import BOT_TZ, next_digest_at

    omsk = BOT_TZ
    slot = next_digest_at(9, 5, 48, datetime(2026, 11, 26, 8, 0, tzinfo=omsk))
    assert slot.hour == 9 and slot.minute == 5
    assert slot.tzinfo is not None
    assert next_digest_at(9, 5, 48, slot - timedelta(hours=1)) == slot
    assert next_digest_at(9, 5, 48, slot + timedelta(hours=1)) == slot + timedelta(hours=48)
    utc_now = datetime(2026, 11, 26, 2, 30, tzinfo=timezone.utc)
    assert next_digest_at(9, 5, 48, utc_now) == slot


def test_more_keyboard_callback():
    keyboard = more_keyboard("salary", 10)
    assert keyboard.inline_keyboard[0][0].callback_data == "more:salary:10"


def test_poll_forever_survives_network_errors():
    class FlakyDispatcher:
        def __init__(self):
            self.calls = 0

        async def start_polling(self, bot, **kwargs):
            self.calls += 1
            if self.calls < 3:
                raise TelegramNetworkError(None, "Cannot connect to host api.telegram.org:443")

    dispatcher = FlakyDispatcher()
    asyncio.run(poll_forever(object(), dispatcher, delay=0))
    assert dispatcher.calls == 3


def test_poll_forever_passes_polling_timeout():
    """polling_timeout=0 обязателен для reverse-proxy: long poll воркер дублирует."""

    class Recorder:
        def __init__(self):
            self.kwargs = None

        async def start_polling(self, bot, **kwargs):
            self.kwargs = kwargs

    dispatcher = Recorder()
    asyncio.run(poll_forever(object(), dispatcher, polling_timeout=0))
    assert dispatcher.kwargs == {"polling_timeout": 0}


def test_poll_forever_does_not_hide_token_errors():
    class BrokenDispatcher:
        async def start_polling(self, bot, **kwargs):
            raise RuntimeError("Unauthorized")

    with pytest.raises(RuntimeError, match="Unauthorized"):
        asyncio.run(poll_forever(object(), BrokenDispatcher(), delay=0))


def test_describe_update_logs_message_text():
    from aiogram.types import Update

    update = Update.model_validate(
        {
            "update_id": 1,
            "message": {
                "message_id": 1,
                "date": 0,
                "chat": {"id": 5, "type": "private"},
                "from": {"id": 5, "is_bot": False, "first_name": "A"},
                "text": "/start",
            },
        }
    )
    assert describe_update(update) == "message chat=5 text='/start'"


def test_describe_update_logs_callback_data():
    from aiogram.types import Update

    update = Update.model_validate(
        {
            "update_id": 2,
            "callback_query": {
                "id": "2",
                "from": {"id": 5, "is_bot": False, "first_name": "A"},
                "chat_instance": "x",
                "data": "settings",
                "message": {
                    "message_id": 2,
                    "date": 0,
                    "chat": {"id": 5, "type": "private"},
                    "from": {"id": 42, "is_bot": True, "first_name": "Bot"},
                    "text": "menu",
                },
            },
        }
    )
    assert describe_update(update) == "callback chat=5 data='settings'"


# --- TELEGRAM_PROXY (M13): база Bot API через reverse-proxy -------------------
# Провайдер режет api.telegram.org, поэтому методы Bot API уходят на Cloudflare
# Worker по пути {base}/bot{token}/{method}. Воркер — не CONNECT-прокси, так что
# подменяется база API, а не `proxy=` у aiohttp: сети в тестах нет вовсе.

TEST_TOKEN = "123456:TEST-TOKEN"
WORKER_BASE = "https://omwork-proxy.torchdismoral.workers.dev"


def close_bot(bot):
    """AiohttpSession держит коннектор: закрываем, чтобы не ловить ResourceWarning."""
    asyncio.run(bot.session.close())


def test_bot_uses_default_api_without_proxy(monkeypatch):
    monkeypatch.delenv("TELEGRAM_PROXY", raising=False)
    bot = build_bot(TEST_TOKEN, Settings())
    assert bot.session.api.base == f"{DEFAULT_TELEGRAM_API}/bot{{token}}/{{method}}"
    close_bot(bot)


def test_bot_uses_worker_base_with_proxy(monkeypatch):
    monkeypatch.setenv("TELEGRAM_PROXY", WORKER_BASE)
    bot = build_bot(TEST_TOKEN, Settings())
    assert bot.session.api.base == f"{WORKER_BASE}/bot{{token}}/{{method}}"
    close_bot(bot)


def test_bot_proxy_strips_trailing_slash_and_spaces(monkeypatch):
    monkeypatch.setenv("TELEGRAM_PROXY", f"  {WORKER_BASE}/  ")
    bot = build_bot(TEST_TOKEN, Settings())
    assert bot.session.api.base == f"{WORKER_BASE}/bot{{token}}/{{method}}"
    close_bot(bot)


def test_bot_junk_proxy_falls_back_to_default_api(monkeypatch):
    monkeypatch.setenv("TELEGRAM_PROXY", "ftp://worker.example")
    bot = build_bot(TEST_TOKEN, Settings())
    assert bot.session.api.base == f"{DEFAULT_TELEGRAM_API}/bot{{token}}/{{method}}"
    close_bot(bot)


def test_session_takes_poll_delay_from_settings(monkeypatch):
    monkeypatch.delenv("TELEGRAM_PROXY", raising=False)
    assert build_session(Settings()).poll_delay == 0.0
    assert build_session(Settings(poll_delay=2.5)).poll_delay == 2.5


def test_throttle_delays_only_get_updates(monkeypatch):
    """Пауза держит частоту опросов (лимит Worker 100k/сутки), прочие методы не трогает."""
    stamps = []

    async def fake_make_request(self, bot, method, *args, **kwargs):
        stamps.append((type(method).__name__, time.monotonic()))

    monkeypatch.setattr(AiohttpSession, "make_request", fake_make_request)

    async def poll_three_times(session):
        await session.make_request(object(), GetUpdates())
        await session.make_request(object(), GetMe())
        await session.make_request(object(), GetUpdates())

    delay = 0.4
    asyncio.run(poll_three_times(ThrottledSession(poll_delay=delay)))
    assert [name for name, _ in stamps] == ["GetUpdates", "GetMe", "GetUpdates"]
    assert stamps[1][1] - stamps[0][1] < delay / 2   # GetMe без паузы
    assert stamps[2][1] - stamps[1][1] >= delay      # второй опрос выждал паузу


def test_throttle_disabled_by_default(monkeypatch):
    stamps = []

    async def fake_make_request(self, bot, method, *args, **kwargs):
        stamps.append(time.monotonic())

    monkeypatch.setattr(AiohttpSession, "make_request", fake_make_request)

    async def poll_twice(session):
        await session.make_request(object(), GetUpdates())
        await session.make_request(object(), GetUpdates())

    asyncio.run(poll_twice(ThrottledSession()))
    assert stamps[1] - stamps[0] < 0.2
