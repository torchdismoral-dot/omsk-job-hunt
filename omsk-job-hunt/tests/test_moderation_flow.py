import asyncio
from contextlib import closing
from datetime import datetime, timedelta, timezone

import pytest
from aiogram.exceptions import TelegramForbiddenError
from aiogram.methods import SendMessage
from aiogram.types import InlineKeyboardMarkup

from jobhunt.bot.feed import load
from jobhunt.config import Settings
from jobhunt.db import DB
from test_employer_flow import CATEGORY, COMPANY, GROUP, PRIVATE, SALARY, SUCCESS, USER, EmployerFlow
from test_onboarding_flow import RecordingBot

ADMIN_ID = 987654
ADMIN = {"id": ADMIN_ID, "is_bot": False, "first_name": "Модератор"}
ADMIN_CHAT = {"id": ADMIN_ID, "type": "private"}
START = "🛠 Начать модерацию"
DIRECT = "🏢 Прямой"
AGENCY = "🤝 Агентство"
NO_EXPERIENCE = "✅ Без опыта"
EXPERIENCED = "❌ С опытом"
REMOTE = "🏠 Удаленка"
OFFICE = "🏢 Офис"
HYBRID = "🔄 Гибрид"
APPROVE = "✅ Одобрить"
REJECT = "❌ Отклонить"
APPROVED_NOTICE = "Ваша вакансия одобрена и опубликована в /direct на 7 дней."
DESCRIPTION = "Консультировать клиентов мастерской"
CONTACT = "@Omsk_HR"
TITLE = "Вакансия работодателя: консультант"
READER = {"id": 778, "is_bot": False, "first_name": "Соискатель"}
READER_CHAT = {"id": READER["id"], "type": "private"}


class ModerationBot(RecordingBot):
    def __init__(self):
        super().__init__()
        self.blocked = set()
        self.failed_sends = []

    def check_delivery(self, method):
        if method.chat_id in self.blocked:
            self.failed_sends.append((method.chat_id, method.text))
            raise TelegramForbiddenError(method=method, message="Forbidden: bot was blocked")

    async def __call__(self, method, request_timeout=None):
        if isinstance(method, SendMessage):
            self.check_delivery(method)
        return await super().__call__(method, request_timeout)

    async def send_message(self, chat_id, text, **kwargs):
        self.check_delivery(SendMessage(chat_id=chat_id, text=text, **kwargs))
        return await super().send_message(chat_id, text, **kwargs)


@pytest.fixture
def flow(tmp_path):
    return EmployerFlow(tmp_path / "moderation.db", settings=Settings(admin_id=ADMIN_ID), bot=ModerationBot())


def buttons(message):
    _, _, markup = message
    assert isinstance(markup, InlineKeyboardMarkup)
    choices = {button.text: button.callback_data for row in markup.inline_keyboard for button in row}
    assert choices and all(choices.values())
    return choices


def messages_to(flow, chat_id):
    return [message for message in flow.bot.sent if message[0] == chat_id]


def admin_state(flow):
    return flow.context(ADMIN_CHAT, user=ADMIN)


async def press(flow, data):
    await flow.press(data, ADMIN_CHAT, user=ADMIN)


async def say(flow, text):
    await flow.say(text, ADMIN_CHAT, user=ADMIN)


async def submit(flow, title=TITLE):
    previous = flow.rows("SELECT id FROM employer_vacancies")
    sent = len(flow.bot.sent)
    await flow.say("/hire")
    await flow.say(COMPANY)
    await flow.press(flow.category_button())
    await flow.say(f"{title}, {SALARY}")
    await flow.say(DESCRIPTION)
    await flow.say(CONTACT)
    assert any(chat_id == USER["id"] and text == SUCCESS for chat_id, text, _ in flow.bot.sent[sent:])
    assert await flow.state.get_state() is None
    (vacancy_id, status), = [
        row for row in flow.rows("SELECT id, status FROM employer_vacancies") if (row[0],) not in previous
    ]
    assert status == "pending"
    return vacancy_id


def alert(flow, title=TITLE):
    message, = [message for message in messages_to(flow, ADMIN_ID) if title in message[1]]
    _, text, _ = message
    assert all(value in text for value in (COMPANY, CATEGORY[2], SALARY, DESCRIPTION, CONTACT))
    return buttons(message)[START]


def admin_buttons(flow, *expected):
    choices = buttons(messages_to(flow, ADMIN_ID)[-1])
    assert choices.keys() == set(expected)
    return choices


async def checklist(flow, start, *, employer=DIRECT, experience=NO_EXPERIENCE, work_format=HYBRID):
    await press(flow, start)
    await press(flow, admin_buttons(flow, DIRECT, AGENCY)[employer])
    await press(flow, admin_buttons(flow, NO_EXPERIENCE, EXPERIENCED)[experience])
    await press(flow, admin_buttons(flow, REMOTE, OFFICE, HYBRID)[work_format])
    return admin_buttons(flow, APPROVE, REJECT)


def status(flow, vacancy_id):
    return dict(flow.rows("SELECT id, status FROM employer_vacancies"))[vacancy_id]


def assert_not_in_feed(flow, title=TITLE):
    with closing(DB(flow.db_path)) as db:
        # DB.all() is also the vacancy pool used by the Mini App API.
        assert title not in {vacancy.title for vacancy in db.all()}
        assert title not in {vacancy.title for vacancy in load(db, Settings(), None, "date")}


def test_hire_alert_and_approve_hybrid_publishes_only_in_direct(flow):
    async def run():
        vacancy_id = await submit(flow)
        assert_not_in_feed(flow)
        start = alert(flow)
        assert set(chat_id for chat_id, _, _ in flow.bot.sent) == {USER["id"], ADMIN_ID}
        assert all(
            START not in buttons(message)
            for message in messages_to(flow, USER["id"])
            if isinstance(message[2], InlineKeyboardMarkup)
        )
        decision = await checklist(flow, start)
        assert status(flow, vacancy_id) == "pending"
        await flow.say("/direct", READER_CHAT, user=READER)
        (_, pending_text, _), = messages_to(flow, READER["id"])
        assert pending_text and TITLE not in pending_text

        employer_count = len(messages_to(flow, USER["id"]))
        await press(flow, decision[APPROVE])
        assert flow.rows("""
            SELECT id, status, is_direct_employer, needs_experience, work_format, is_remote, rejection_reason
            FROM employer_vacancies
        """) == [(vacancy_id, "approved", 1, 0, "hybrid", 0, None)]
        assert messages_to(flow, USER["id"])[employer_count:] == [(USER["id"], APPROVED_NOTICE, None)]
        assert await admin_state(flow).get_state() is None
        assert await admin_state(flow).get_data() == {}
        assert_not_in_feed(flow)
        assert messages_to(flow, READER["id"]) == [(READER["id"], pending_text, messages_to(flow, READER["id"])[0][2])]
        await flow.say("/direct", READER_CHAT, user=READER)
        (_, published_text, _), = messages_to(flow, READER["id"])[1:]
        assert TITLE in published_text

        # Neither the completed decision nor its original alert can reopen it.
        for old in (decision[APPROVE], decision[REJECT], start):
            answers = len(flow.bot.answers)
            await press(flow, old)
            assert len(flow.bot.answers) == answers + 1
            assert flow.bot.answers[-1]
            assert await admin_state(flow).get_state() is None
        assert status(flow, vacancy_id) == "approved"
        assert len(messages_to(flow, USER["id"])) == employer_count + 1

    asyncio.run(run())


def test_rejection_requires_valid_reason_and_notifies_employer(flow):
    async def run():
        vacancy_id = await submit(flow)
        decision = await checklist(flow, alert(flow), employer=AGENCY, experience=EXPERIENCED, work_format=OFFICE)
        employer_count = len(messages_to(flow, USER["id"]))
        await press(flow, decision[REJECT])
        state = await admin_state(flow).get_state()
        assert state is not None and status(flow, vacancy_id) == "pending"
        reason = ("Уточните условия <график и оплату>. " * 30)[:600]
        for invalid in ("   ", reason + "!"):
            admin_count = len(messages_to(flow, ADMIN_ID))
            await say(flow, invalid)
            assert len(messages_to(flow, ADMIN_ID)) > admin_count
            assert await admin_state(flow).get_state() == state
            assert status(flow, vacancy_id) == "pending"
            assert len(messages_to(flow, USER["id"])) == employer_count

        await say(flow, reason)
        assert flow.rows("SELECT id, status, rejection_reason FROM employer_vacancies") == [
            (vacancy_id, "rejected", reason),
        ]
        (_, notice, _), = messages_to(flow, USER["id"])[employer_count:]
        assert reason in notice
        assert await admin_state(flow).get_state() is None
        assert_not_in_feed(flow)

    asyncio.run(run())


@pytest.mark.parametrize(
    ("sender", "chat"),
    [pytest.param(USER, PRIVATE, id="non-admin"), pytest.param(ADMIN, GROUP, id="admin-in-group")],
)
def test_moderation_denies_unauthorized_sender_or_chat(flow, sender, chat):
    async def run():
        vacancy_id = await submit(flow)
        start = alert(flow)
        outsider = flow.context(chat, user=sender)
        sent = len(flow.bot.sent)
        await flow.say("/hire_pending", chat, user=sender)
        await flow.press(start, chat, user=sender)
        assert flow.bot.sent[sent:] == []
        assert await outsider.get_state() is None
        assert status(flow, vacancy_id) == "pending"

        decision = await checklist(flow, start)
        draft = await admin_state(flow).get_data()
        sent = len(flow.bot.sent)
        await flow.press(decision[APPROVE], chat, user=sender)
        assert flow.bot.sent[sent:] == []
        assert await outsider.get_state() is None
        assert await admin_state(flow).get_data() == draft
        assert status(flow, vacancy_id) == "pending"

        await press(flow, decision[REJECT])
        admin_count = len(messages_to(flow, ADMIN_ID))
        await flow.say("/cancel", chat, user=sender)
        await flow.say("Поддельная причина", chat, user=sender)
        # The bot's generic /cancel handler may respond in the outsider's chat.
        assert len(messages_to(flow, ADMIN_ID)) == admin_count
        assert await outsider.get_state() is None
        assert status(flow, vacancy_id) == "pending"
        await say(flow, "Настоящая причина")
        assert status(flow, vacancy_id) == "rejected"

    asyncio.run(run())


def test_cancel_leaves_queue_entry_and_invalidates_old_checklist(flow):
    async def run():
        vacancy_id = await submit(flow)
        start = alert(flow)
        old_decision = await checklist(flow, start)
        employer_count = len(messages_to(flow, USER["id"]))
        await press(flow, old_decision[REJECT])
        await say(flow, "/cancel")
        assert await admin_state(flow).get_state() is None
        assert await admin_state(flow).get_data() == {}
        await say(flow, "Опоздавшая причина")
        await press(flow, old_decision[APPROVE])
        assert flow.bot.answers[-1]
        assert status(flow, vacancy_id) == "pending"
        assert len(messages_to(flow, USER["id"])) == employer_count

        await say(flow, "/hire_pending")
        (queue_label, queued), = buttons(messages_to(flow, ADMIN_ID)[-1]).items()
        assert TITLE in queue_label
        new_decision = await checklist(flow, queued)
        await press(flow, old_decision[APPROVE])
        assert flow.bot.answers[-1]
        assert status(flow, vacancy_id) == "pending"
        await press(flow, new_decision[APPROVE])
        assert status(flow, vacancy_id) == "approved"

    asyncio.run(run())


def test_failed_admin_alert_is_recoverable_from_pending_queue(flow):
    async def run():
        flow.bot.blocked.add(ADMIN_ID)
        first = await submit(flow, "Первая вакансия")
        second = await submit(flow, "Вторая вакансия")
        assert messages_to(flow, ADMIN_ID) == []
        assert [chat_id for chat_id, _ in flow.bot.failed_sends] == [ADMIN_ID, ADMIN_ID]
        flow.bot.blocked.clear()

        await say(flow, "/hire_pending")
        entries = buttons(messages_to(flow, ADMIN_ID)[-1])
        assert len(entries) == 2
        first_label, = (label for label in entries if "Первая вакансия" in label)
        second_label, = (label for label in entries if "Вторая вакансия" in label)
        decision = await checklist(flow, entries[first_label])
        await press(flow, decision[APPROVE])
        assert status(flow, first) == "approved"
        assert status(flow, second) == "pending"

        await say(flow, "/hire_pending")
        remaining = buttons(messages_to(flow, ADMIN_ID)[-1])
        assert remaining.keys() == {second_label}
        decision = await checklist(flow, remaining[second_label])
        await press(flow, decision[REJECT])
        await say(flow, "Уточните требования")
        assert status(flow, second) == "rejected"
        await say(flow, "/hire_pending")
        _, text, markup = messages_to(flow, ADMIN_ID)[-1]
        assert text and markup is None

    asyncio.run(run())


@pytest.mark.parametrize("choice", [APPROVE, REJECT], ids=["approve", "reject"])
def test_failed_employer_notification_does_not_undo_moderation(flow, choice):
    async def run():
        vacancy_id = await submit(flow)
        decision = await checklist(flow, alert(flow))
        flow.bot.blocked.add(USER["id"])
        employer_count = len(messages_to(flow, USER["id"]))
        await press(flow, decision[choice])
        if choice == REJECT:
            await say(flow, "Уточните обязанности")
        expected = "approved" if choice == APPROVE else "rejected"
        assert status(flow, vacancy_id) == expected
        (chat_id, notice), = flow.bot.failed_sends
        assert chat_id == USER["id"]
        if choice == APPROVE:
            assert notice == APPROVED_NOTICE
        else:
            assert "Уточните обязанности" in notice
        assert len(messages_to(flow, USER["id"])) == employer_count
        assert await admin_state(flow).get_state() is None
        assert_not_in_feed(flow)
        await say(flow, "/hire_pending")
        assert messages_to(flow, ADMIN_ID)[-1][2] is None

    asyncio.run(run())
