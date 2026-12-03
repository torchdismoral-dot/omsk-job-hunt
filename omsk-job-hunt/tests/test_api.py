import asyncio
import hashlib
import hmac
import json
import time
from urllib.parse import urlencode

from aiohttp.test_utils import TestClient, TestServer

from jobhunt.config import Settings
from jobhunt.db import DB, UserSettings
from jobhunt.normalize import Vacancy
from jobhunt.web.api import (
    MAX_AUTH_AGE_SECONDS,
    VACANCIES_LIMIT,
    select_vacancies,
    verify_init_data,
)
from jobhunt.web.server import ApiDeps, create_app

TOKEN = "123456:TEST-TOKEN"
USER_ID = 42


def sign(params: dict, token: str = TOKEN) -> str:
    """initData с подписью по правилам Telegram: HMAC от отсортированной строки."""
    check = "\n".join(f"{k}={v}" for k, v in sorted(params.items()))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    digest = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode({**params, "hash": digest})


def init_data(user_id: int = USER_ID, auth_date: int | None = None, token: str = TOKEN) -> str:
    params = {
        "auth_date": str(int(time.time()) if auth_date is None else auth_date),
        "query_id": "AAH",
        "user": json.dumps({"id": user_id, "first_name": "Алексей"}, ensure_ascii=False),
    }
    return sign(params, token)


def V(n: int, **kw):
    base = dict(
        key=f"superjob:{n}",
        source="superjob",
        source_id=str(n),
        title=f"Вакансия {n}",
        company="ООО Тест",
        salary_from=50000,
        currency="RUB",
        city="Омск",
        url=f"https://example.org/{n}",
        published_at=f"2026-11-{n:02d}",
        description="Описание " * 5,
    )
    base.update(kw)
    return Vacancy(**base)


def make_db(tmp_path, vacancies=(), prefs=None):
    path = tmp_path / "jobhunt.db"
    db = DB(path)
    for vacancy in vacancies:
        db.upsert(vacancy)
    if prefs is not None:
        db.save_user_settings(prefs)
    db.close()
    return str(path)


def run_api(db_path, scenario, token=TOKEN):
    async def go():
        app = create_app(api=ApiDeps(bot_token=token, settings=Settings(), db_path=db_path))
        async with TestClient(TestServer(app)) as client:
            return await scenario(client)

    return asyncio.run(go())


def test_valid_signature_accepted():
    assert verify_init_data(TOKEN, init_data()) == USER_ID


def test_wrong_token_rejected():
    assert verify_init_data(TOKEN, init_data(token="999:OTHER")) is None


def test_tampered_user_rejected():
    raw = init_data()
    tampered = raw.replace(f"%22id%22%3A+{USER_ID}", "%22id%22%3A+7")
    assert tampered != raw
    assert verify_init_data(TOKEN, tampered) is None


def test_missing_hash_rejected():
    assert verify_init_data(TOKEN, "auth_date=1&user=%7B%22id%22%3A1%7D") is None


def test_stale_init_data_rejected():
    old = int(time.time()) - MAX_AUTH_AGE_SECONDS - 60
    assert verify_init_data(TOKEN, init_data(auth_date=old)) is None


def test_fresh_init_data_within_window_accepted():
    recent = int(time.time()) - 60
    assert verify_init_data(TOKEN, init_data(auth_date=recent)) == USER_ID


def test_garbage_rejected():
    assert verify_init_data(TOKEN, "") is None
    assert verify_init_data(TOKEN, "not a query %%%") is None


def test_auth_returns_profile_for_valid_init_data(tmp_path):
    prefs = UserSettings(
        user_id=USER_ID,
        city="Омск",
        remote=True,
        stop_words=("взыскан",),
        job_types=("it",),
        min_salary=55000,
    )
    db_path = make_db(tmp_path, prefs=prefs)

    async def scenario(client):
        response = await client.post("/api/auth", json={"initData": init_data()})
        return response.status, await response.json()

    status, body = run_api(db_path, scenario)
    assert status == 200
    assert body["ok"] is True
    profile = body["profile"]
    assert profile["registered"] is True
    assert profile["user_id"] == USER_ID
    assert profile["job_types"] == ["it"]
    assert profile["stop_words"] == ["взыскан"]
    assert profile["min_salary"] == 55000
    assert profile["remote"] is True


def test_auth_for_new_user_is_unregistered(tmp_path):
    db_path = make_db(tmp_path)

    async def scenario(client):
        response = await client.post("/api/auth", json={"initData": init_data()})
        return response.status, await response.json()

    status, body = run_api(db_path, scenario)
    assert status == 200
    assert body["profile"] == {"user_id": USER_ID, "registered": False}


def test_auth_rejects_invalid_signature(tmp_path):
    db_path = make_db(tmp_path)

    async def scenario(client):
        response = await client.post("/api/auth", json={"initData": init_data(token="999:OTHER")})
        return response.status, await response.json()

    status, body = run_api(db_path, scenario)
    assert status == 401
    assert "error" in body


def test_auth_rejects_missing_init_data(tmp_path):
    db_path = make_db(tmp_path)

    async def scenario(client):
        response = await client.post("/api/auth", json={})
        return response.status

    assert run_api(db_path, scenario) == 400


def test_auth_rejects_non_json_body(tmp_path):
    db_path = make_db(tmp_path)

    async def scenario(client):
        response = await client.post("/api/auth", data="не json")
        return response.status

    assert run_api(db_path, scenario) == 400


def test_vacancies_requires_authorization(tmp_path):
    db_path = make_db(tmp_path, vacancies=[V(1)])

    async def scenario(client):
        response = await client.get("/api/vacancies")
        return response.status

    assert run_api(db_path, scenario) == 401


def test_vacancies_rejects_invalid_init_data(tmp_path):
    db_path = make_db(tmp_path, vacancies=[V(1)])

    async def scenario(client):
        response = await client.get(
            "/api/vacancies", headers={"Authorization": f"tma {init_data(token='999:OTHER')}"}
        )
        return response.status

    assert run_api(db_path, scenario) == 401


def test_vacancies_returns_fields_for_valid_init_data(tmp_path):
    prefs = UserSettings(user_id=USER_ID, city="Омск", remote=False, min_salary=40000)
    db_path = make_db(tmp_path, vacancies=[V(1), V(2, title="Дешёвая", salary_from=10000)], prefs=prefs)

    async def scenario(client):
        response = await client.get(
            "/api/vacancies", headers={"Authorization": f"tma {init_data()}"}
        )
        return response.status, await response.json()

    status, body = run_api(db_path, scenario)
    assert status == 200
    assert body["user_id"] == USER_ID
    assert body["count"] == 1
    item = body["items"][0]
    assert item["title"] == "Вакансия 1"
    assert item["company"] == "ООО Тест"
    assert item["salary"] == {"from": 50000, "to": None, "currency": "RUB"}
    assert item["url"] == "https://example.org/1"
    assert item["description"].startswith("Описание")


def test_vacancies_excludes_user_stop_words_and_sphere(tmp_path):
    prefs = UserSettings(
        user_id=USER_ID,
        city="Омск",
        remote=False,
        stop_words=("взыскан",),
        job_types=("it",),
        min_salary=40000,
    )
    db_path = make_db(
        tmp_path,
        vacancies=[
            V(1, title="Программист Python"),
            V(2, title="Взыскание долгов программист"),
            V(3, title="Кладовщик"),
        ],
        prefs=prefs,
    )

    async def scenario(client):
        response = await client.get(
            "/api/vacancies", headers={"Authorization": f"tma {init_data()}"}
        )
        return await response.json()

    body = run_api(db_path, scenario)
    assert [item["title"] for item in body["items"]] == ["Программист Python"]


def test_vacancies_hides_flagged_vacancies(tmp_path):
    flagged = V(1, title="Менеджер")
    flagged.red_flags = ["продаж"]
    db_path = make_db(tmp_path, vacancies=[flagged, V(2, title="Курьер")])

    async def scenario(client):
        response = await client.get(
            "/api/vacancies", headers={"Authorization": f"tma {init_data()}"}
        )
        return await response.json()

    body = run_api(db_path, scenario)
    assert [item["title"] for item in body["items"]] == ["Курьер"]


def test_select_vacancies_caps_to_limit_and_sorts_by_date():
    vacancies = [V(n) for n in range(1, VACANCIES_LIMIT + 11)]
    chosen = select_vacancies(vacancies, None, None)
    assert len(chosen) == VACANCIES_LIMIT
    dates = [v.published_at for v in chosen]
    assert dates == sorted(dates, reverse=True)


def test_cors_header_on_api_responses(tmp_path):
    db_path = make_db(tmp_path)

    async def scenario(client):
        response = await client.post("/api/auth", json={})
        return response.headers.get("Access-Control-Allow-Origin")

    assert run_api(db_path, scenario) == "*"


def test_preflight_answers_without_auth(tmp_path):
    db_path = make_db(tmp_path)

    async def scenario(client):
        response = await client.options("/api/vacancies")
        return response.status, response.headers.get("Access-Control-Allow-Headers")

    status, allowed = run_api(db_path, scenario)
    assert status == 204
    assert "Authorization" in allowed


def test_api_absent_without_deps():
    async def scenario():
        app = create_app()
        async with TestClient(TestServer(app)) as client:
            response = await client.get("/api/vacancies")
            return response.status

    assert asyncio.run(scenario()) == 404
