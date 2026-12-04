import asyncio

import pytest

from jobhunt.config import Settings
from jobhunt.db import DB, UserSettings, has_premium
from jobhunt.web import summary
from jobhunt.web.server import ApiDeps, create_app
from jobhunt.web.api import profile_json
from aiohttp.test_utils import TestClient, TestServer

from test_api import TOKEN, USER_ID, V, auth_header, init_data, make_db, run_api

ADMIN_ID = 777


def run_with_admin(db_path, scenario, admin_id=ADMIN_ID):
    async def go():
        settings = Settings(admin_id=admin_id)
        app = create_app(api=ApiDeps(bot_token=TOKEN, settings=settings, db_path=db_path))
        async with TestClient(TestServer(app)) as client:
            return await scenario(client)

    return asyncio.run(go())


def test_has_premium_admin_is_always_premium():
    assert has_premium(None, ADMIN_ID, ADMIN_ID) is True
    assert has_premium(UserSettings(user_id=ADMIN_ID, is_premium=False), ADMIN_ID, ADMIN_ID) is True


def test_has_premium_regular_user_depends_on_flag():
    assert has_premium(None, USER_ID, ADMIN_ID) is False
    assert has_premium(UserSettings(user_id=USER_ID, is_premium=True), USER_ID, ADMIN_ID) is True
    assert has_premium(UserSettings(user_id=USER_ID, is_premium=False), USER_ID, ADMIN_ID) is False


def test_has_premium_without_configured_admin_grants_nothing():
    assert has_premium(None, ADMIN_ID, None) is False


def test_profile_marks_admin_premium_without_purchase(tmp_path):
    db_path = make_db(tmp_path, prefs=UserSettings(user_id=ADMIN_ID, is_premium=False))

    async def scenario(client):
        response = await client.post(
            "/api/auth", json={"initData": init_data(user_id=ADMIN_ID)}
        )
        return await response.json()

    body = run_with_admin(db_path, scenario)
    assert body["profile"]["is_premium"] is True


def test_admin_passes_premium_gate(tmp_path):
    db_path = make_db(tmp_path, [V(1)], prefs=UserSettings(user_id=ADMIN_ID, is_premium=False))

    async def scenario(client):
        response = await client.get(
            "/api/analytics/salaries", headers={"Authorization": f"tma {init_data(user_id=ADMIN_ID)}"}
        )
        return response.status

    assert run_with_admin(db_path, scenario) == 200


def test_admin_feed_is_premium_and_sees_fresh_vacancies(tmp_path):
    db_path = make_db(tmp_path, [V(1)], prefs=UserSettings(user_id=ADMIN_ID, city="Омск", min_salary=0))

    async def scenario(client):
        response = await client.get(
            "/api/vacancies", headers={"Authorization": f"tma {init_data(user_id=ADMIN_ID)}"}
        )
        return await response.json()

    body = run_with_admin(db_path, scenario)
    assert body["premium"] is True
    assert [item["key"] for item in body["items"]] == ["superjob:1"]


def test_regular_user_is_not_premium_when_admin_configured(tmp_path):
    db_path = make_db(tmp_path, prefs=UserSettings(user_id=USER_ID, is_premium=False))

    async def scenario(client):
        response = await client.post("/api/auth", json={"initData": init_data(user_id=USER_ID)})
        return await response.json()

    body = run_with_admin(db_path, scenario)
    assert body["profile"]["is_premium"] is False


def test_profile_json_for_unregistered_admin_is_premium():
    assert profile_json(None, ADMIN_ID, ADMIN_ID)["is_premium"] is True
    assert profile_json(None, USER_ID, ADMIN_ID)["is_premium"] is False


def test_empty_description_is_sent_as_empty_string(tmp_path):
    db_path = make_db(tmp_path, [V(1, description=None)], prefs=UserSettings(user_id=USER_ID, min_salary=0))

    async def scenario(client):
        response = await client.get("/api/vacancies", headers=auth_header())
        return await response.json()

    body = run_api(db_path, scenario)
    assert body["items"][0]["description"] == ""


def test_whitespace_description_is_sent_as_empty_string(tmp_path):
    db_path = make_db(tmp_path, [V(1, description="   \n  ")], prefs=UserSettings(user_id=USER_ID, min_salary=0))

    async def scenario(client):
        response = await client.get("/api/vacancies", headers=auth_header())
        return await response.json()

    body = run_api(db_path, scenario)
    assert body["items"][0]["description"] == ""


def test_summary_without_description_returns_hidden_notice():
    assert asyncio.run(summary.generate(None)) == summary.EMPTY_TEXT
    assert asyncio.run(summary.generate("  <p> </p> ")) == summary.EMPTY_TEXT


def test_summary_without_key_uses_description_excerpt(monkeypatch):
    monkeypatch.delenv("YANDEX_GPT_KEY", raising=False)
    monkeypatch.delenv("YANDEX_FOLDER_ID", raising=False)
    text = "<p>Работа с кассой. Смены по графику. Официальное оформление.</p>"
    result = asyncio.run(summary.generate(text))
    assert result.startswith(summary.PREFIX)
    assert "Работа с кассой. Смены по графику." in result
    assert "<p>" not in result


def test_summary_calls_yandex_when_keys_set(monkeypatch):
    seen = {}

    async def fake_yandex(session, api_key, folder_id, text):
        seen.update(api_key=api_key, folder_id=folder_id, text=text)
        return "Кассир на смены, оформление официальное."

    monkeypatch.setenv("YANDEX_GPT_KEY", "key")
    monkeypatch.setenv("YANDEX_FOLDER_ID", "folder")
    monkeypatch.setattr(summary, "_yandex", fake_yandex)
    result = asyncio.run(summary.generate("Работа с кассой"))
    assert result == summary.PREFIX + "Кассир на смены, оформление официальное."
    assert seen == {"api_key": "key", "folder_id": "folder", "text": "Работа с кассой"}


def test_summary_falls_back_when_yandex_fails(monkeypatch):
    import aiohttp

    async def broken(session, api_key, folder_id, text):
        raise aiohttp.ClientError("boom")

    monkeypatch.setenv("YANDEX_GPT_KEY", "key")
    monkeypatch.setenv("YANDEX_FOLDER_ID", "folder")
    monkeypatch.setattr(summary, "_yandex", broken)
    result = asyncio.run(summary.generate("Работа с кассой. Смены."))
    assert result.startswith(summary.PREFIX) and "Работа с кассой" in result


def test_summary_is_premium_only(tmp_path):
    db_path = make_db(tmp_path, [V(1)], prefs=UserSettings(user_id=USER_ID))

    async def scenario(client):
        response = await client.post(
            "/api/vacancy_summary", json={"vacancy_id": "superjob:1"}, headers=auth_header()
        )
        return response.status, await response.json()

    status, body = run_api(db_path, scenario)
    assert status == 403 and body["error"] == "premium_required"


def test_summary_returns_text_for_premium(tmp_path, monkeypatch):
    monkeypatch.delenv("YANDEX_GPT_KEY", raising=False)
    monkeypatch.delenv("YANDEX_FOLDER_ID", raising=False)
    db_path = make_db(tmp_path, [V(1, description="Работа с кассой. Смены.")], prefs=UserSettings(user_id=USER_ID))
    db = DB(db_path)
    db.set_premium(USER_ID, True)
    db.close()

    async def scenario(client):
        response = await client.post(
            "/api/vacancy_summary", json={"vacancy_id": "superjob:1"}, headers=auth_header()
        )
        return response.status, await response.json()

    status, body = run_api(db_path, scenario)
    assert status == 200
    assert body["summary"].startswith(summary.PREFIX)
