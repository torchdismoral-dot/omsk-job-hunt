"""Payload шторки: валидация и маппинг в UserSettings без сети и aiogram-рантайма."""

from __future__ import annotations

import json

from jobhunt.bot.keyboards import SHUTTER_BUTTON_TEXT, main_menu_keyboard
from jobhunt.bot.prefs import STOP_GROUPS
from jobhunt.bot.webapp import apply_webapp_payload
from jobhunt.config import load_config
from jobhunt.db import UserSettings


def prefs(**overrides) -> UserSettings:
    base = dict(user_id=7, city="Омск", remote=False)
    base.update(overrides)
    return UserSettings(**base)


def test_valid_payload_updates_everything():
    raw = json.dumps(
        {
            "v": 1,
            "location": "remote",
            "spheres": ["it"],
            "stop_groups": ["sales"],
            "min_salary": 55000,
        }
    )
    updated, errors = apply_webapp_payload(prefs(), raw)
    assert errors == ()
    assert updated.city is None and updated.remote is True
    assert updated.job_types == ("it",)
    assert set(STOP_GROUPS["sales"][1]) <= set(updated.stop_words)
    assert updated.min_salary == 55000


def test_unknown_sphere_keys_are_ignored():
    raw = json.dumps({"location": "omsk", "spheres": ["it", "nope"]})
    updated, errors = apply_webapp_payload(prefs(), raw)
    assert errors == ()
    assert updated.job_types == ("it",)


def test_unknown_stop_group_is_error_and_prefs_untouched():
    current = prefs(stop_words=("своё слово",))
    updated, errors = apply_webapp_payload(current, json.dumps({"stop_groups": ["zzz"]}))
    assert any("zzz" in error for error in errors)
    assert updated.stop_words == current.stop_words


def test_custom_stop_words_survive():
    current = prefs(stop_words=("своё слово",) + STOP_GROUPS["sales"][1])
    raw = json.dumps({"stop_groups": ["callcenter"]})
    updated, errors = apply_webapp_payload(current, raw)
    assert errors == ()
    assert "своё слово" in updated.stop_words
    assert set(STOP_GROUPS["callcenter"][1]) <= set(updated.stop_words)
    assert not (set(STOP_GROUPS["sales"][1]) & set(updated.stop_words))


def test_salary_is_clamped():
    low, _ = apply_webapp_payload(prefs(), json.dumps({"min_salary": 10}))
    high, _ = apply_webapp_payload(prefs(), json.dumps({"min_salary": 999999}))
    assert low.min_salary == 30000
    assert high.min_salary == 150000


def test_broken_payload_leaves_prefs_untouched():
    current = prefs()
    for raw in ("не json", json.dumps([1, 2]), json.dumps({"min_salary": "много"})):
        updated, errors = apply_webapp_payload(current, raw)
        assert errors
        assert updated is current or updated == current


def test_digest_flag_is_preserved():
    updated, _ = apply_webapp_payload(prefs(digest_enabled=False), json.dumps({"location": "omsk"}))
    assert updated.digest_enabled is False


def test_main_menu_keyboard_webapp_button():
    without = main_menu_keyboard(True, None)
    with_url = main_menu_keyboard(True, "https://example.net/app/")
    assert all(btn.web_app is None for row in without.inline_keyboard for btn in row)
    webapp_buttons = [
        btn for row in with_url.inline_keyboard for btn in row if btn.web_app is not None
    ]
    assert len(webapp_buttons) == 1
    assert webapp_buttons[0].web_app.url == "https://example.net/app/"
    assert webapp_buttons[0].text == SHUTTER_BUTTON_TEXT


def test_webapp_button_is_hidden_when_url_is_empty():
    for url in (None, ""):
        keyboard = main_menu_keyboard(True, url)
        assert all(btn.web_app is None for row in keyboard.inline_keyboard for btn in row)


def test_webapp_url_is_read_from_env(tmp_path, monkeypatch):
    monkeypatch.setenv("WEBAPP_URL", "https://omwork-moralcode.msk1.amvera.tech/")
    settings = load_config(tmp_path / "missing.yaml")
    keyboard = main_menu_keyboard(True, settings.webapp.url)
    webapp_buttons = [
        btn for row in keyboard.inline_keyboard for btn in row if btn.web_app is not None
    ]
    assert [btn.web_app.url for btn in webapp_buttons] == [
        "https://omwork-moralcode.msk1.amvera.tech/"
    ]


def test_main_menu_has_bottom_webapp_keyboard_and_commands_menu_button():
    import asyncio

    from aiogram.types import KeyboardButton, MenuButtonCommands, ReplyKeyboardMarkup

    from jobhunt.bot.app import publish_bot_menu
    from jobhunt.bot.keyboards import webapp_reply_keyboard
    from jobhunt.config import Settings

    url = "https://example.net/app/"
    keyboard = webapp_reply_keyboard(url)
    assert isinstance(keyboard, ReplyKeyboardMarkup)
    assert keyboard.resize_keyboard is True
    (row,) = keyboard.keyboard
    (button,) = row
    assert isinstance(button, KeyboardButton)
    assert button.text == SHUTTER_BUTTON_TEXT == "📱 Лента вакансий"
    assert button.web_app.url == url

    class FakeBot:
        menu = None

        async def set_my_commands(self, commands, scope=None):
            pass

        async def set_chat_menu_button(self, menu_button):
            self.menu = menu_button

    settings = Settings()
    settings.admin_id = 0
    settings.webapp.url = url
    bot = FakeBot()
    asyncio.run(publish_bot_menu(bot, settings))
    assert isinstance(bot.menu, MenuButtonCommands)


def test_chat_menu_button_is_commands_list():
    import asyncio

    from aiogram.types import MenuButtonCommands

    from jobhunt.bot.app import publish_bot_menu
    from jobhunt.config import Settings

    class FakeBot:
        def __init__(self):
            self.menu = None
            self.command_sets = []

        async def set_my_commands(self, commands, scope=None):
            self.command_sets.append([c.command for c in commands])

        async def set_chat_menu_button(self, menu_button):
            self.menu = menu_button

    settings = Settings()
    settings.admin_id = 0
    settings.webapp.url = "https://example.net/app/"
    bot = FakeBot()
    asyncio.run(publish_bot_menu(bot, settings))
    assert isinstance(bot.menu, MenuButtonCommands)
    assert bot.menu.web_app is None
    assert "start" in bot.command_sets[0] and "settings" in bot.command_sets[0]
    assert "refresh" not in bot.command_sets[0]
