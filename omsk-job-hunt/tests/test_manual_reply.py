from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import pytest
from aiogram import Bot, Dispatcher
from aiogram.methods import SendMessage
from aiogram.types import ForceReply, Update

from jobhunt.bot.app import describe_update
from jobhunt.bot.handlers import build_router
from jobhunt.bot.manual_reply import REPLY_PROMPT, normalize_public_message_link
from jobhunt.config import Settings
from jobhunt.db import DB


@pytest.mark.parametrize(("raw", "expected"), [
    (" t.me/JobsOmsk/0123/ ", "https://t.me/jobsomsk/123"),
    ("HTTP://T.ME/JobsOmsk/123?comment=0042", "https://t.me/jobsomsk/123?comment=42"),
    ("t.me/JobsOmsk/003/123", "https://t.me/jobsomsk/3/123"),
    ("t.me/JobsOmsk/123?thread=003", "https://t.me/jobsomsk/3/123"),
])
def test_normalize_public_message_link(raw, expected):
    assert normalize_public_message_link(raw) == expected


@pytest.mark.parametrize("raw", [
    "t.me/c/123/456", "t.me/+Invite", "t.me/joinchat/123", "t.me/s/jobsomsk/123",
    "https://t.me@evil.test/jobsomsk/123", "https://t.me.evil.test/jobsomsk/123",
    "https://evil.test@t.me/jobsomsk/123", "https://t.me:443/jobsomsk/123",
    "t.me/jobsomsk", "t.me/jobsomsk/0", "t.me/jobsomsk/2147483648", "t.me/jobsomsk/abc",
    "t.me/jobsomsk/123?foo=1", "t.me/jobsomsk/123?comment=0",
    "t.me/jobsomsk/123?comment=42&comment=43", "t.me/jobsomsk/123#fragment",
    "https://t.me/jobsomsk/1\n23", "https://t.me/jobsomsk/123 extra",
])
def test_reject_unsupported_or_malformed_links(raw):
    with pytest.raises(ValueError):
        normalize_public_message_link(raw)


class RecordingBot(Bot):
    def __init__(self):
        super().__init__(token="42:TEST", validate_token=False)
        self.sent = []

    async def __call__(self, method, request_timeout=None):
        assert isinstance(method, SendMessage), "The helper must not call any other Telegram methods"
        assert method.chat_id == 555, "The helper must not send outside the private admin chat"
        self.sent.append(method)


def make_update(bot, text, *, user=555, chat=None, chat_type="private", prompt=None, author=42):
    chat_data = {"id": user if chat is None else chat, "type": chat_type}
    data = {
        "message_id": 2,
        "date": 1,
        "chat": chat_data,
        "from": {"id": user, "first_name": "Test", "is_bot": False},
        "text": text,
    }
    if prompt is not None:
        data["reply_to_message"] = {
            "message_id": 1,
            "date": 1,
            "chat": chat_data,
            "from": {"id": author, "first_name": "Test", "is_bot": author in {42, 43}},
            "text": prompt,
        }
    return Update.model_validate({"update_id": 2, "message": data}, context={"bot": bot})


@pytest.fixture
def harness(tmp_path):
    bot = RecordingBot()
    dispatcher = Dispatcher()
    path = str(tmp_path / "manual-replies.db")
    dispatcher.include_router(build_router(Settings(admin_id=555), path))

    def send(text, **kwargs):
        asyncio.run(dispatcher.feed_update(bot, make_update(bot, text, **kwargs)))

    return bot, send, path


def test_private_admin_force_reply_copy_open_and_manual_mark(harness):
    bot, send, _ = harness
    send("/reply")
    assert bot.sent[-1].text == REPLY_PROMPT
    assert isinstance(bot.sent[-1].reply_markup, ForceReply)
    send("t.me/OmskJobs/2?comment=5\nПривет! <b>Текст</b>\nВторая строка", prompt=bot.sent[-1].text)
    result = bot.sent[-1]
    copy, opening = result.reply_markup.inline_keyboard[0]
    assert copy.copy_text.text == "Привет! <b>Текст</b>\nВторая строка"
    assert opening.url == "https://t.me/omskjobs/2?comment=5"
    assert "/reply sent <ссылка на отправленный ответ>" in result.text
    send("/reply count")
    assert "0 / 40" in bot.sent[-1].text
    send("/reply sent t.me/omskjobs/2?comment=6")
    assert "1 / 40" in bot.sent[-1].text
    send("/reply sent HTTP://T.ME/OmskJobs/02?comment=006")
    assert "уже был отмечен" in bot.sent[-1].text
    assert "1 / 40" in bot.sent[-1].text


def test_private_admin_only_and_must_reply_to_this_bots_prompt(harness):
    bot, send, _ = harness
    draft = "t.me/OmskJobs/2\nТекст"
    send("/reply", chat=-555, chat_type="supergroup")
    send("/reply sent t.me/OmskJobs/9", chat=-555, chat_type="supergroup")
    send(draft, chat=-555, chat_type="supergroup", prompt=REPLY_PROMPT)
    send(draft, user=777, prompt=REPLY_PROMPT)
    send(draft, prompt=REPLY_PROMPT, author=43)
    send(draft, prompt=REPLY_PROMPT, author=555)
    send(draft, prompt="Different prompt")
    send(draft)
    send("/reply sent t.me/OmskJobs/9", user=777)
    send("/reply", user=777)
    assert bot.sent == []
    send("/reply count")
    assert "0 / 40" in bot.sent[-1].text


def test_invalid_input_and_long_text_fallback(harness):
    bot, send, _ = harness
    send("https://example.com/Jobs/3\nТекст", prompt=REPLY_PROMPT)
    assert "Нужна публичная ссылка" in bot.sent[-1].text
    assert bot.sent[-1].reply_markup is None
    send("t.me/OmskJobs/2\n  ", prompt=REPLY_PROMPT)
    assert bot.sent[-1].reply_markup is None
    send("t.me/OmskJobs/2\n" + "а" * 257, prompt=REPLY_PROMPT)
    assert "Скопируй текст вручную" in bot.sent[-1].text
    (opening,) = bot.sent[-1].reply_markup.inline_keyboard[0]
    assert opening.url == "https://t.me/omskjobs/2"


def test_warning_does_not_block_marking_and_forum_aliases_deduplicate(harness):
    bot, send, path = harness
    db = DB(path)
    try:
        for number in range(1, 40):
            db.mark_manual_reply_sent(555, f"https://t.me/omskjobs/{number}")
    finally:
        db.close()
    send("/reply count")
    assert "39 / 40" in bot.sent[-1].text
    assert "Внимание" not in bot.sent[-1].text
    send("/reply sent t.me/OmskJobs/3/40")
    assert "40 / 40" in bot.sent[-1].text
    assert "Внимание" in bot.sent[-1].text
    send("/reply sent t.me/OmskJobs/40")
    assert "уже был отмечен" in bot.sent[-1].text
    assert "40 / 40" in bot.sent[-1].text
    send("/reply sent t.me/OmskJobs/41?thread=3")
    assert "41 / 40" in bot.sent[-1].text


def test_manual_replies_daily_boundary_and_persistent_uniqueness(tmp_path):
    path = tmp_path / "manual.db"
    before = datetime(2026, 12, 6, 17, 59, 59, tzinfo=timezone.utc)
    after = datetime(2026, 12, 6, 18, 0, tzinfo=timezone.utc)
    db = DB(path)
    try:
        assert db.mark_manual_reply_sent(555, "https://t.me/omskjobs/1", now=before) == (True, 1)
    finally:
        db.close()
    db = DB(path)
    try:
        assert db.count_manual_replies(555, now=before) == 1
        assert db.count_manual_replies(555, now=after) == 0
        assert db.mark_manual_reply_sent(555, "https://t.me/omskjobs/1", now=after) == (False, 0)
        assert db.mark_manual_reply_sent(555, "https://t.me/omskjobs/2", now=after) == (True, 1)
        assert db.count_manual_replies(777, now=after) == 0
    finally:
        db.close()


def test_manual_reply_updates_redact_draft_and_url():
    bot = RecordingBot()
    marked = make_update(bot, "/reply sent t.me/omskjobs/1")
    draft = make_update(bot, "t.me/omskjobs/1\nЛичный текст", prompt=REPLY_PROMPT)
    assert "redacted" in describe_update(marked)
    assert "redacted" in describe_update(draft)
    assert "t.me" not in describe_update(marked)
    assert "Личный текст" not in describe_update(draft)
