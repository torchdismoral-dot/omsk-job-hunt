import asyncio
import logging
import time
from contextlib import closing
from itertools import count

import pytest
from aiogram import Dispatcher
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import InlineKeyboardMarkup, Update

from jobhunt.bot.app import LogUpdates
from jobhunt.bot.employer import EmployerVacancy
from jobhunt.bot.handlers import build_router
from jobhunt.config import Settings
from jobhunt.db import DB
from test_onboarding_flow import RecordingBot

USER = {"id": 777, "is_bot": False, "first_name": "Анна", "username": "omsk_hr"}
PRIVATE = {"id": USER["id"], "type": "private"}
GROUP = {"id": -1001234567890, "type": "supergroup", "title": "Работа в Омске"}
COMPANY = "Омская мастерская"
CATEGORY = (100, "workshop", "Работа в мастерской")
TITLE = "Менеджер по продажам"
SALARY = "от 40 000 ₽"
SUCCESS = "Спасибо! Ваша вакансия отправлена на модерацию."


class EmployerFlow:
    def __init__(self, db_path, *, settings=None, bot=None):
        self.db_path = str(db_path)
        self.bot = bot if bot is not None else RecordingBot()
        self.dispatcher = Dispatcher(storage=MemoryStorage())
        self.dispatcher.include_router(build_router(settings or Settings(), self.db_path))
        self.ids = count(1)
        self.date = int(time.time())
        self.state = self.context(PRIVATE)
        with closing(DB(self.db_path)) as db, db.conn:
            db.conn.execute("INSERT INTO categories (id, slug, name) VALUES (?, ?, ?)", CATEGORY)

    def context(self, chat, *, user=USER):
        return self.dispatcher.fsm.get_context(
            bot=self.bot, chat_id=chat["id"], user_id=user["id"],
        )

    async def feed(self, update_id, **event):
        update = Update.model_validate({"update_id": update_id, **event}, context={"bot": self.bot})
        await self.dispatcher.feed_update(self.bot, update)

    async def say(self, text, chat=PRIVATE, *, user=USER):
        update_id = next(self.ids)
        await self.feed(update_id, message={
            "message_id": update_id, "date": self.date, "chat": chat, "from": user, "text": text,
        })

    async def press(self, data, chat=PRIVATE, *, user=USER):
        update_id = next(self.ids)
        await self.feed(update_id, callback_query={
            "id": str(update_id), "from": user, "chat_instance": str(chat["id"]), "data": data,
            "message": {
                "message_id": update_id, "date": self.date, "chat": chat,
                "from": {"id": self.bot.id, "is_bot": True, "first_name": "OmWork"},
                "text": "Сообщение с кнопками",
            },
        })

    def category_button(self):
        chat_id, _, keyboard = self.bot.sent[-1]
        assert chat_id == PRIVATE["id"]
        assert isinstance(keyboard, InlineKeyboardMarkup)
        button, = [
            button for row in keyboard.inline_keyboard for button in row if button.text == CATEGORY[2]
        ]
        assert button.callback_data
        return button.callback_data

    def rows(self, sql):
        with closing(DB(self.db_path)) as db:
            return [tuple(row) for row in db.conn.execute(sql)]

    def employers(self):
        return self.rows("SELECT telegram_id, username, company_name FROM employers")

    def assert_no_vacancy(self):
        assert self.rows("SELECT id FROM employer_vacancies") == []
        assert not any(text == SUCCESS for _, text, _ in self.bot.sent)

    async def reject(self, state, *inputs):
        data = await self.state.get_data()
        for text in inputs:
            sent = len(self.bot.sent)
            await self.say(text)
            assert len(self.bot.sent) > sent, f"No retry prompt for {text!r}"
            assert await self.state.get_state() == state.state, text
            assert await self.state.get_data() == data, text
            self.assert_no_vacancy()


@pytest.fixture
def flow(tmp_path):
    return EmployerFlow(tmp_path / "employer.db")


@pytest.mark.parametrize(
    ("contact", "separator"),
    [
        pytest.param("https://hh.ru/vacancy/123456", ", ", id="hh-url-comma"),
        pytest.param("http://omsk.hh.ru/vacancy/123456", "\n", id="hh-subdomain-two-lines"),
        pytest.param("@Omsk_HR", ", ", id="telegram-username"),
        pytest.param("+7 (999) 123-45-67", "\n", id="formatted-phone"),
    ],
)
def test_hire_submits_complete_vacancy_for_moderation(flow, contact, separator, caplog):
    flow.dispatcher.update.outer_middleware(LogUpdates())
    caplog.set_level(logging.INFO, logger="jobhunt.bot.app")
    description = "а" * 600

    async def run():
        await flow.say("/hire")
        assert await flow.state.get_state() == EmployerVacancy.company.state
        await flow.reject(EmployerVacancy.company, "   ")
        assert flow.employers() == []

        await flow.say(f"  {COMPANY}  ")
        assert await flow.state.get_state() == EmployerVacancy.category.state
        assert flow.employers() == [(USER["id"], USER["username"], COMPANY)]
        category = flow.category_button()
        await flow.reject(EmployerVacancy.category, CATEGORY[2])

        await flow.press(category)
        assert await flow.state.get_state() == EmployerVacancy.title_salary.state
        assert flow.bot.answers == [None]
        await flow.reject(EmployerVacancy.title_salary, TITLE, f"{TITLE},  ", f", {SALARY}")

        await flow.say(f"{TITLE}{separator}{SALARY}")
        assert await flow.state.get_state() == EmployerVacancy.description.state
        await flow.reject(EmployerVacancy.description, "   ", description + "б")

        await flow.say(description)
        assert await flow.state.get_state() == EmployerVacancy.contact.state
        await flow.reject(
            EmployerVacancy.contact,
            "отдел кадров", "@abc", "+7 999", "https://hh.ru.example.org/vacancy/123456",
        )

        await flow.say(contact)
        assert flow.bot.sent[-1][:2] == (PRIVATE["id"], SUCCESS)
        assert await flow.state.get_state() is None
        assert await flow.state.get_data() == {}

    asyncio.run(run())
    messages = caplog.messages
    assert any("employer input (redacted)" in message for message in messages)
    assert all(contact not in message for message in messages)
    assert flow.rows("""
        SELECT e.telegram_id, v.category_id, c.name, v.title, v.salary,
               v.description, v.contact_info, v.status
        FROM employer_vacancies v
        JOIN employers e ON e.id = v.employer_id
        JOIN categories c ON c.id = v.category_id
    """) == [(USER["id"], CATEGORY[0], CATEGORY[2], TITLE, SALARY, description, contact, "pending")]


def test_category_buttons_cannot_cross_drafts(flow):
    async def run():
        await flow.say("/hire")
        await flow.say(COMPANY)
        previous = flow.category_button()

        await flow.say("/hire")
        await flow.press(previous)
        assert flow.bot.answers[-1]
        assert await flow.state.get_state() == EmployerVacancy.company.state

        await flow.say(COMPANY)
        current = flow.category_button()
        assert current != previous
        draft = await flow.state.get_data()
        answers = len(flow.bot.answers)
        await flow.press(previous)
        assert len(flow.bot.answers) == answers + 1
        assert flow.bot.answers[-1]
        assert await flow.state.get_state() == EmployerVacancy.category.state
        assert await flow.state.get_data() == draft

        await flow.press(current)
        assert await flow.state.get_state() == EmployerVacancy.title_salary.state
        flow.assert_no_vacancy()

    asyncio.run(run())


def test_hire_updates_in_group_do_not_touch_private_draft(flow):
    async def run():
        await flow.say("/hire", GROUP)
        await flow.say("Не сохранять компанию из группы", GROUP)
        assert await flow.context(GROUP).get_state() is None
        assert await flow.state.get_state() is None
        assert flow.employers() == []
        assert flow.bot.sent == []

        await flow.say("/hire")
        await flow.say(COMPANY)
        category = flow.category_button()
        draft = await flow.state.get_data()
        sent, answers = len(flow.bot.sent), len(flow.bot.answers)

        await flow.say("/hire", GROUP)
        await flow.press(category, GROUP)
        await flow.say(f"{TITLE}, {SALARY}", GROUP)
        assert await flow.context(GROUP).get_state() is None
        assert await flow.context(GROUP).get_data() == {}
        assert await flow.state.get_state() == EmployerVacancy.category.state
        assert await flow.state.get_data() == draft
        assert (len(flow.bot.sent), len(flow.bot.answers)) == (sent, answers)
        assert flow.employers() == [(USER["id"], USER["username"], COMPANY)]
        flow.assert_no_vacancy()

        await flow.press(category)
        assert await flow.state.get_state() == EmployerVacancy.title_salary.state

    asyncio.run(run())
