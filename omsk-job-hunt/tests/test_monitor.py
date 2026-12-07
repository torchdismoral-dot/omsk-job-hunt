import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from telethon.errors import FloodWaitError

from jobhunt.bot import monitor


class Reader:
    def __init__(self, *texts):
        self.entries = []
        for text in texts:
            self.append(text)
        self.search = AsyncMock(return_value=[("Работа Омск", "omsk_jobs")])

    def append(self, text):
        msg_id = len(self.entries) + 1
        self.entries.append(SimpleNamespace(id=msg_id, text=text, link=f"https://t.me/omsk_jobs/{msg_id}"))

    async def resolve(self, source):
        return SimpleNamespace(peer_id=123)

    async def messages(self, target, *, limit, after=None):
        if after is None:
            return self.entries[::-1][:limit]
        return [entry for entry in self.entries if entry.id > after][:limit]


@pytest.mark.parametrize("text, expected", [
    ("Ищу подработку", True),
    ("кто знает, где найти работу?", True),
    ("нужна удаленка", True),
    ("Подскажите, где можно найти работу?", True),
    ("ИЩУ вечернюю подработку", True),
    ("В поиске удалённой работы", True),
    ("Не ищу работу. Нужна удалёнка.", True),
    ("Работаю днём, но ищу подработку вечером.", True),
    ("не ищу работу", False),
    ("больше не нужна удалёнка", False),
    ("ищу работников", False),
    ("подскажите, как работает бот", False),
    ("Ищешь работу? Откликайся", False),
    ("Он написал: «ищу работу»", False),
    ("Ищу работу для друга", False),
    ("Ищу. Работу уже нашёл.", False),
    ("Поищу работу", False),
])
def test_job_seeking_filter(text, expected):
    assert monitor._matches(text) is expected


def test_monitor_history_and_paginated_restart(tmp_path, monkeypatch):
    async def scenario():
        monkeypatch.setattr(monitor, "PAGE_SIZE", 2)
        path = str(tmp_path / "monitor.db")
        service = monitor.MonitorService(path)
        reader = Reader("Кто знает, где найти работу? Старое совпадение", "Больше не ищу работу")
        service.reader = reader
        bot = SimpleNamespace(send_message=AsyncMock())
        assert "omsk_jobs" in await service.command("search работа Омск")
        assert "Нет включённых" in await service.command("list")
        assert "Мониторинг включён" in await service.command("add @omsk_jobs")
        recent = await service.command("recent @omsk_jobs")
        assert "Старое совпадение" in recent
        assert "Больше не ищу работу" not in recent
        await service.poll_once(bot, 42)
        bot.send_message.assert_not_awaited()
        reader.append("Не ищу работу, просто читаю")
        reader.append("Нужна удаленка, первое совпадение")
        reader.append("Ищу подработку, второе совпадение")
        await service.poll_once(bot, 42)
        bot.send_message.assert_awaited_once()
        assert "первое совпадение" in bot.send_message.await_args.args[1]
        assert bot.send_message.await_args.args[0] == 42

        service = monitor.MonitorService(path)
        service.reader = reader
        assert "уже включён" in await service.command("add @omsk_jobs")
        await service.poll_once(bot, 42)
        await service.poll_once(bot, 42)
        assert bot.send_message.await_count == 2
        assert "второе совпадение" in bot.send_message.await_args.args[1]
        assert "отключён" in await service.command("remove @omsk_jobs")
        reader.append("ищу работу, после отключения")
        await service.poll_once(bot, 42)
        assert bot.send_message.await_count == 2

    asyncio.run(scenario())


def test_monitor_send_failure_and_flood_pause(tmp_path):
    async def scenario():
        service = monitor.MonitorService(str(tmp_path / "monitor.db"))
        reader = Reader()
        service.reader = reader
        await service.command("add @omsk_jobs")
        reader.append("ищу работу")
        bot = SimpleNamespace(send_message=AsyncMock(side_effect=TimeoutError))
        await service.poll_once(bot, 42)
        await service.poll_once(bot, 42)
        bot.send_message.assert_awaited_once()
        assert "ошибка доставки" in await service.command("status")
        reader.search.side_effect = FloodWaitError(request=None, capture=120)
        with pytest.raises(monitor.MonitorUnavailable, match="Пауза"):
            await service.command("search работа Омск")
        with pytest.raises(monitor.MonitorUnavailable, match="Пауза"):
            await service.command("recent @omsk_jobs")
        assert "Пауза" in await service.command("status")
        assert "@omsk_jobs" in await service.command("list")

    asyncio.run(scenario())


def test_monitor_handles_missing_credentials(tmp_path, monkeypatch):
    async def scenario():
        monkeypatch.delenv("TELEGRAM_API_ID", raising=False)
        service = monitor.MonitorService(str(tmp_path / "monitor.db"))
        await service.run(SimpleNamespace(), 42)
        assert "Не настроены TELEGRAM_API_ID" in await service.command("status")
        with pytest.raises(monitor.MonitorUnavailable, match="Не настроены"):
            await service.command("search работа Омск")

    asyncio.run(scenario())
