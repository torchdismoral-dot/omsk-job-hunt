import asyncio
from contextlib import closing
from datetime import datetime, timedelta, timezone
from html import escape
from html.parser import HTMLParser

import pytest
from aiogram.methods import EditMessageText
from aiogram.types import InlineKeyboardMarkup

from jobhunt.db import DB
from test_employer_flow import CATEGORY, GROUP, PRIVATE, USER, EmployerFlow
from test_onboarding_flow import RecordingBot

MORE = "Ещё"
BADGES = {"Без опыта", "Удалёнка", "Гибрид", "Агентство"}


class DirectBot(RecordingBot):
    async def __call__(self, method, request_timeout=None):
        if isinstance(method, EditMessageText):
            self.edits.append(method)
            return True
        return await super().__call__(method, request_timeout)


class Hrefs(HTMLParser):
    def __init__(self, text):
        super().__init__()
        self.links = []
        self.feed(text)

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.links.append(dict(attrs).get("href"))


@pytest.fixture
def flow(tmp_path):
    return EmployerFlow(tmp_path / "direct.db", bot=DirectBot())


def seed(
    flow, title, *, status="approved", age_days=1, expires_in_days=6,
    is_direct=True, needs_experience=True, work_format="office",
    company="Омская мастерская", salary="40 000 ₽", description="Работа с клиентами",
    contact="+7 (999) 123-45-67",
):
    # Set dates independently of insertion order, without sleeps or dependence on approval logic.
    now = datetime.fromtimestamp(flow.date, timezone.utc)
    created_at = now - timedelta(days=age_days)
    expires_at = now + timedelta(days=expires_in_days)
    with closing(DB(flow.db_path)) as db, db.conn:
        employer_id = db.upsert_employer(USER["id"], USER["username"], company)
        db.conn.execute(
            """INSERT INTO employer_vacancies
                 (employer_id, category_id, title, salary, description, contact_info, status,
                  created_at, expires_at, is_direct_employer, needs_experience, work_format, is_remote)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (employer_id, CATEGORY[0], title, salary, description, contact, status,
             created_at.isoformat(), expires_at.isoformat(), is_direct, needs_experience,
             work_format, work_format == "remote"),
        )


def more_buttons(markup):
    if not isinstance(markup, InlineKeyboardMarkup):
        return []
    return [button for row in markup.inline_keyboard for button in row if button.text == MORE]


async def open_direct(flow):
    sent = len(flow.bot.sent)
    await flow.say("/direct")
    (chat_id, text, markup), = flow.bot.sent[sent:]
    assert chat_id == PRIVATE["id"]
    return text, markup


async def press_more(flow, callback_data, message_id, text, chat=PRIVATE):
    update_id = next(flow.ids)
    await flow.feed(update_id, callback_query={
        "id": str(update_id), "from": USER, "chat_instance": str(chat["id"]), "data": callback_data,
        "message": {
            "message_id": message_id, "date": flow.date, "chat": chat,
            "from": {"id": flow.bot.id, "is_bot": True, "first_name": "OmWork"}, "text": text,
        },
    })


def test_direct_lists_only_unexpired_approved_vacancies_newest_first(flow):
    older = "Одобренная старая"
    newer = "Одобренная свежая"
    seed(flow, newer, age_days=1)
    seed(flow, older, age_days=2)
    hidden = {
        "На модерации": ("pending", 6),
        "Отклонённая вакансия": ("rejected", 6),
        "Архивная вакансия": ("archive", 6),
        "Активная без одобрения": ("active", 6),
        "Истёкшая вакансия": ("approved", -1),
    }
    for title, (status, expires_in_days) in hidden.items():
        seed(flow, title, status=status, expires_in_days=expires_in_days, age_days=0)

    async def run():
        text, markup = await open_direct(flow)
        assert text.index(newer) < text.index(older)
        assert all(title not in text for title in hidden)
        assert not more_buttons(markup)

    asyncio.run(run())


@pytest.mark.parametrize(
    ("contact", "href", "is_direct", "needs_experience", "work_format", "badges"),
    [
        pytest.param(
            "https://hh.ru/vacancy/123456?from=bot&source=direct",
            "https://hh.ru/vacancy/123456?from=bot&source=direct", True, False, "remote",
            {"Без опыта", "Удалёнка"}, id="hh-remote",
        ),
        pytest.param(
            "@Omsk_HR", "https://t.me/Omsk_HR", False, True, "hybrid",
            {"Гибрид", "Агентство"}, id="telegram-hybrid-agency",
        ),
        pytest.param("+7 (999) 123-45-67", None, True, True, "office", set(), id="phone-office"),
    ],
)
def test_direct_escapes_card_content_and_renders_contact_and_badges(
    flow, contact, href, is_direct, needs_experience, work_format, badges,
):
    title = "Специалист <b>поддержки</b>"
    company = "Мастерская <Омск> & партнёры"
    salary = "40 000 ₽ > 35 000 ₽"
    description = 'Отклик <a href="https://example.org">здесь</a> & по телефону'
    seed(flow, title, contact=contact, is_direct=is_direct, needs_experience=needs_experience,
         work_format=work_format, company=company, salary=salary, description=description)

    async def run():
        text, _ = await open_direct(flow)
        for field in (title, company, salary, description):
            assert escape(field, quote=False) in text or escape(field) in text
            assert field not in text
        assert {badge for badge in BADGES if badge in text} == badges
        links = Hrefs(text).links
        if href is None:
            assert contact in text
            assert links == []
        else:
            assert href in links
            if "&" in href:
                assert escape(href) in text

    asyncio.run(run())


def test_direct_more_edits_same_message_in_three_result_pages(flow):
    titles = [f"Вакансия №{i}" for i in range(1, 8)]
    for i, title in enumerate(titles):
        seed(flow, title, age_days=i)

    def assert_page(text, expected):
        assert [title for title in titles if title in text] == expected
        positions = [text.index(title) for title in expected]
        assert positions == sorted(positions)

    async def run():
        text, markup = await open_direct(flow)
        assert_page(text, titles[:3])
        sent = len(flow.bot.sent)
        message_id = 482
        for index, expected in enumerate((titles[3:6], titles[6:]), start=1):
            button, = more_buttons(markup)
            assert button.callback_data
            answers = len(flow.bot.answers)
            await press_more(flow, button.callback_data, message_id, text)
            assert len(flow.bot.sent) == sent
            assert len(flow.bot.answers) == answers + 1
            assert len(flow.bot.edits) == index
            edit = flow.bot.edits[-1]
            assert (edit.chat_id, edit.message_id) == (PRIVATE["id"], message_id)
            text, markup = edit.text, edit.reply_markup
            assert_page(text, expected)
        assert not more_buttons(markup)

    asyncio.run(run())


def test_direct_command_and_pagination_do_not_publish_in_group(flow):
    titles = [f"Приватная вакансия №{i}" for i in range(4)]
    for title in titles:
        seed(flow, title)

    async def run():
        _, markup = await open_direct(flow)
        button, = more_buttons(markup)
        assert button.callback_data
        sent = len(flow.bot.sent)
        await flow.say("/direct", GROUP)
        await press_more(flow, button.callback_data, 482, "Сообщение группы", GROUP)
        assert not flow.bot.edits
        for _, text, markup in flow.bot.sent[sent:]:
            assert all(title not in text for title in titles)
            assert not more_buttons(markup)

    asyncio.run(run())
