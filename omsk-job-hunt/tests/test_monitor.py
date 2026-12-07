import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from telethon.errors import FloodWaitError

from jobhunt.bot import monitor


def group_bot(chat_id=-100123):
    return SimpleNamespace(
        id=1,
        get_chat=AsyncMock(return_value=SimpleNamespace(id=chat_id, type="supergroup")),
        get_chat_member=AsyncMock(return_value=SimpleNamespace(status="member")),
        get_me=AsyncMock(return_value=SimpleNamespace(can_read_all_group_messages=True)),
        send_message=AsyncMock(),
    )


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


def group_message(chat_id, message_id, text):
    return SimpleNamespace(chat=SimpleNamespace(id=chat_id), message_id=message_id, text=text)


def test_group_add_notifies_once_and_survives_restart(tmp_path):
    async def scenario():
        path = str(tmp_path / "monitor.db")
        bot = group_bot()
        bot.send_message = AsyncMock()
        service = monitor.MonitorService(path, bot)
        assert "Мониторинг включён" in await service.command("add @omsk_jobs")
        assert "уже включён" in await service.command("add @omsk_jobs")
        await service.group_message(group_message(-100123, 5, "Не ищу работу"), 42)
        bot.send_message.assert_not_awaited()
        await service.group_message(group_message(-100123, 6, "Нужна удалёнка"), 42)
        bot.send_message.assert_awaited_once()
        assert bot.send_message.await_args.args[0] == 42
        assert "Нужна удалёнка" in bot.send_message.await_args.args[1]
        await service.group_message(group_message(-100123, 6, "Нужна удалёнка"), 42)
        assert bot.send_message.await_count == 1

        restarted = monitor.MonitorService(path, bot)
        await restarted.group_message(group_message(-100123, 7, "ищу подработку"), 42)
        assert bot.send_message.await_count == 2
        assert "отключён" in await restarted.command("remove @omsk_jobs")
        await restarted.group_message(group_message(-100123, 8, "ищу работу"), 42)
        assert bot.send_message.await_count == 2

    asyncio.run(scenario())


def test_group_delivery_failure_is_not_retried(tmp_path):
    async def scenario():
        bot = group_bot()
        bot.send_message = AsyncMock(side_effect=TimeoutError)
        service = monitor.MonitorService(str(tmp_path / "monitor.db"), bot)
        await service.command("add @omsk_jobs")
        await service.group_message(group_message(-100123, 1, "ищу работу"), 42)
        await service.group_message(group_message(-100123, 1, "ищу работу"), 42)
        bot.send_message.assert_awaited_once()
        assert "ошибка доставки" in await service.command("status")

    asyncio.run(scenario())


def test_group_add_rejects_missing_membership_and_privacy(tmp_path):
    async def scenario():
        bot = group_bot()
        bot.get_chat_member.return_value = SimpleNamespace(status="left")
        service = monitor.MonitorService(str(tmp_path / "monitor.db"), bot)
        assert "не состоит" in await service.command("add @omsk_jobs")
        bot.get_chat_member.return_value = SimpleNamespace(status="member")
        bot.get_me.return_value = SimpleNamespace(can_read_all_group_messages=False)
        assert "Privacy Mode" in await service.command("add @omsk_jobs")
        assert "Нет включённых" in await service.command("list")

    asyncio.run(scenario())


def test_comment_source_requires_user_session(tmp_path):
    async def scenario():
        service = monitor.MonitorService(str(tmp_path / "monitor.db"), group_bot())
        with pytest.raises(monitor.MonitorUnavailable):
            await service.add("https://t.me/omsk_jobs/12")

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
