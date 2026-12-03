from __future__ import annotations

from jobhunt.bot.help import ADMIN_COMMANDS, USER_COMMANDS, commands_for, help_text
from jobhunt.bot.keyboards import main_menu_keyboard


def test_user_help_has_no_admin_commands():
    text = help_text(is_admin=False)
    for name, _ in USER_COMMANDS:
        assert f"/{name}" in text
    for name, _ in ADMIN_COMMANDS:
        assert f"/{name}" not in text


def test_admin_help_lists_admin_commands():
    text = help_text(is_admin=True)
    for name, _ in ADMIN_COMMANDS:
        assert f"/{name}" in text


def test_commands_for_user_scope_excludes_admin():
    names = {command.command for command in commands_for(is_admin=False)}
    assert "help" in names
    assert "refresh" not in names
    assert "stats" not in names


def test_commands_for_admin_scope_includes_admin():
    names = {command.command for command in commands_for(is_admin=True)}
    assert {"refresh", "stats"} <= names


def test_main_menu_has_help_button():
    callbacks = [
        button.callback_data
        for row in main_menu_keyboard().inline_keyboard
        for button in row
    ]
    assert "help" in callbacks
