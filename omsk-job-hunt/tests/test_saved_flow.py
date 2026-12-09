import asyncio
import json
import time

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import Update

from jobhunt.bot.handlers import build_router
from jobhunt.bot.saved import EMPTY_TEXT, NAME_LIMIT, STALE_TEXT
from jobhunt.bot.saved_searches import SAVED_LIMIT
from jobhunt.config import Settings
from jobhunt.db import DB, UserSettings

USER = {"id": 777, "is_bot": False, "first_name": "Алексей"}
CHAT = {"id": 777, "type": "private"}


class RecordingBot(Bot):
    def __init__(self):
        super().__init__(
            token="42:TEST",
            validate_token=False,
            default=DefaultBotProperties(parse_mode="HTML"),
        )
        self.sent = []
        self.answers = []

    async def __call__(self, method, request_timeout=None):
        name = type(method).__name__
        if name == "SendMessage":
            self.sent.append((method.chat_id, method.text, method.reply_markup))
            return None
        if name == "AnswerCallbackQuery":
            self.answers.append((method.text, method.show_alert))
            return True
        return True

    async def send_message(self, chat_id, text, **kwargs):
        self.sent.append((chat_id, text, kwargs.get("reply_markup")))

    async def answer_callback_query(self, callback_query_id, text=None, show_alert=None, **kwargs):
        self.answers.append((text, show_alert))

    async def edit_message_text(self, text, **kwargs):
        self.sent.append(("edit", text, kwargs.get("reply_markup")))
        return True


def make_dispatcher(tmp_path):
    db_path = str(tmp_path / "t.db")
    dispatcher = Dispatcher(storage=MemoryStorage())
    dispatcher.include_router(build_router(Settings(), db_path))
    return dispatcher, db_path


def message_update(bot, update_id, text):
    payload = {
        "update_id": update_id,
        "message": {
            "message_id": update_id,
            "date": int(time.time()),
            "chat": CHAT,
            "from": USER,
            "text": text,
        },
    }
    return Update.model_validate(payload, context={"bot": bot})


def callback_update(bot, update_id, data):
    payload = {
        "update_id": update_id,
        "callback_query": {
            "id": str(update_id),
            "from": USER,
            "chat_instance": "test",
            "data": data,
            "message": {
                "message_id": update_id,
                "date": int(time.time()),
                "chat": CHAT,
                "from": {"id": 42, "is_bot": True, "first_name": "OmWork"},
                "text": "menu",
            },
        },
    }
    return Update.model_validate(payload, context={"bot": bot})


def seed_settings(db_path):
    db = DB(db_path)
    db.save_user_settings(
        UserSettings(user_id=USER["id"], city="Омск", remote=False, job_types=("it",), stop_words=(), min_salary=40000)
    )
    db.close()


def saved_rows(db_path):
    db = DB(db_path)
    rows = db.saved_searches(USER["id"])
    db.close()
    return rows


def run_updates(bot, dispatcher, updates):
    async def run():
        for update in updates:
            await dispatcher.feed_update(bot, update)

    asyncio.run(run())


def test_save_name_flow_stores_current_filters(tmp_path):
    bot = RecordingBot()
    dispatcher, db_path = make_dispatcher(tmp_path)
    seed_settings(db_path)

    run_updates(
        bot,
        dispatcher,
        [
            callback_update(bot, 1, "sv:new"),
            message_update(bot, 2, "Удалёнка IT"),
        ],
    )

    rows = saved_rows(db_path)
    assert [row["name"] for row in rows] == ["Удалёнка IT"]
    assert json.loads(rows[0]["filters_json"]) == {
        "location": "omsk",
        "spheres": ["it"],
        "stop_words": [],
        "min_salary": 40000,
    }
    assert any("Сохранил подборку «Удалёнка IT»" in text for _, text, _ in bot.sent)


def test_save_name_rejects_too_long_name_and_keeps_waiting(tmp_path):
    bot = RecordingBot()
    dispatcher, db_path = make_dispatcher(tmp_path)
    seed_settings(db_path)

    run_updates(
        bot,
        dispatcher,
        [
            callback_update(bot, 1, "sv:new"),
            message_update(bot, 2, "я" * (NAME_LIMIT + 1)),
        ],
    )

    assert saved_rows(db_path) == []
    assert any(f"от 1 до {NAME_LIMIT}" in text for _, text, _ in bot.sent)


def test_save_name_without_settings_is_refused(tmp_path):
    bot = RecordingBot()
    dispatcher, db_path = make_dispatcher(tmp_path)

    run_updates(bot, dispatcher, [callback_update(bot, 1, "sv:new")])

    assert saved_rows(db_path) == []
    assert bot.answers and bot.answers[0][1] is True


def test_save_name_refuses_past_limit(tmp_path):
    bot = RecordingBot()
    dispatcher, db_path = make_dispatcher(tmp_path)
    seed_settings(db_path)
    db = DB(db_path)
    for i in range(SAVED_LIMIT):
        db.add_saved_search(USER["id"], f"п{i}", "{}")
    db.close()

    run_updates(
        bot,
        dispatcher,
        [
            callback_update(bot, 1, "sv:new"),
            message_update(bot, 2, "Лишняя"),
        ],
    )

    assert len(saved_rows(db_path)) == SAVED_LIMIT
    assert all(row["name"] != "Лишняя" for row in saved_rows(db_path))
    assert any(f"Лимит {SAVED_LIMIT}" in text for _, text, _ in bot.sent)


def test_list_shows_saved_searches_with_buttons(tmp_path):
    bot = RecordingBot()
    dispatcher, db_path = make_dispatcher(tmp_path)
    db = DB(db_path)
    search_id = db.add_saved_search(USER["id"], "Логистика", "{}")
    db.close()

    run_updates(bot, dispatcher, [message_update(bot, 1, "/saved")])

    text, markup = bot.sent[-1][1], bot.sent[-1][2]
    assert text == "📌 Мои подборки:"
    callbacks = [button.callback_data for row in markup.inline_keyboard for button in row]
    assert f"sv:show:{search_id}" in callbacks
    assert f"sv:del:{search_id}" in callbacks


def test_list_is_empty_message_without_searches(tmp_path):
    bot = RecordingBot()
    dispatcher, _ = make_dispatcher(tmp_path)

    run_updates(bot, dispatcher, [message_update(bot, 1, "/saved")])

    assert bot.sent[-1][1] == EMPTY_TEXT


def test_show_with_valid_id_opens_feed_with_search_prefs(tmp_path, monkeypatch):
    calls = []

    async def fake_send_slice(message, settings, db_path, mode, offset, prefs):
        calls.append((mode, offset, prefs))
        return True

    monkeypatch.setattr("jobhunt.bot.saved.send_slice", fake_send_slice)

    bot = RecordingBot()
    dispatcher, db_path = make_dispatcher(tmp_path)
    db = DB(db_path)
    search_id = db.add_saved_search(
        USER["id"],
        "Удалёнка IT",
        json.dumps({"location": "remote", "spheres": ["it"], "stop_words": ["продаж"], "min_salary": 60000}),
    )
    db.close()

    run_updates(bot, dispatcher, [callback_update(bot, 1, f"sv:show:{search_id}")])

    assert len(calls) == 1
    mode, offset, prefs = calls[0]
    assert (mode, offset) == ("date", 0)
    assert prefs.user_id == USER["id"]
    assert prefs.city is None and prefs.remote is True
    assert prefs.job_types == ("it",)
    assert prefs.stop_words == ("продаж",)
    assert prefs.min_salary == 60000
    assert bot.answers and bot.answers[-1][1] in (None, False)


def test_show_with_stale_id_answers_alert(tmp_path):
    bot = RecordingBot()
    dispatcher, _ = make_dispatcher(tmp_path)

    run_updates(bot, dispatcher, [callback_update(bot, 1, "sv:show:abc")])

    assert bot.answers[-1] == (STALE_TEXT, True)


def test_delete_with_stale_id_answers_alert(tmp_path):
    bot = RecordingBot()
    dispatcher, _ = make_dispatcher(tmp_path)

    run_updates(bot, dispatcher, [callback_update(bot, 1, "sv:del:xyz")])

    assert bot.answers[-1] == (STALE_TEXT, True)


def test_delete_removes_only_own_search(tmp_path):
    bot = RecordingBot()
    dispatcher, db_path = make_dispatcher(tmp_path)
    db = DB(db_path)
    own = db.add_saved_search(USER["id"], "Своя", "{}")
    other = db.add_saved_search(999, "Чужая", "{}")
    db.close()

    run_updates(bot, dispatcher, [callback_update(bot, 1, f"sv:del:{other}")])
    assert [row["name"] for row in saved_rows(db_path)] == ["Своя"]
    assert bot.answers[-1][0] == "Подборка не найдена"

    run_updates(bot, dispatcher, [callback_update(bot, 2, f"sv:del:{own}")])
    assert saved_rows(db_path) == []
