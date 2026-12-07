import asyncio

from aiogram.types import Update

from jobhunt.bot.app import describe_update, publish_bot_menu, run_monitor
from jobhunt.bot.help import help_text
from jobhunt.config import Settings


def test_monitor_command_arguments_are_redacted():
    update = Update.model_validate({
        "update_id": 1,
        "message": {
            "message_id": 1,
            "date": 0,
            "chat": {"id": 5, "type": "private"},
            "text": "/monitor@OmWorkBot add https://t.me/example/123",
        },
    })
    description = describe_update(update)
    assert "redacted" in description
    assert "t.me" not in description


def test_monitor_appears_only_in_admin_menu_and_help():
    class MenuRecorder:
        async def set_my_commands(self, commands, *, scope=None):
            recorded.append((scope, {command.command for command in commands}))

        async def set_chat_menu_button(self, **kwargs):
            pass

    recorded = []
    asyncio.run(publish_bot_menu(MenuRecorder(), Settings(admin_id=5)))
    assert recorded[0][0] is None
    assert "monitor" not in recorded[0][1]
    assert recorded[1][0].chat_id == 5
    assert "monitor" in recorded[1][1]
    assert "/monitor" not in help_text(False)
    assert "/monitor" in help_text(True)


def test_monitor_runner_propagates_cancellation_to_service():
    async def scenario():
        started = asyncio.Event()
        cleaned_up = asyncio.Event()
        bot = object()

        class FakeMonitor:
            async def run(self, given_bot, admin_id):
                assert given_bot is bot
                assert admin_id == 5
                started.set()
                try:
                    await asyncio.Future()
                finally:
                    cleaned_up.set()

        task = asyncio.create_task(run_monitor(bot, FakeMonitor(), 5))
        await asyncio.wait_for(started.wait(), timeout=1)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        assert task.cancelled()
        assert cleaned_up.is_set()

    asyncio.run(scenario())
