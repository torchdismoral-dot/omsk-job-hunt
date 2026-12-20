import asyncio
import hashlib
import hmac
import json
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import urlencode

import pytest
from aiohttp import ClientError, web
from aiohttp.test_utils import TestClient, TestServer
from telethon.errors import FloodWaitError

from jobhunt.bot.monitor import MonitorService
from jobhunt.config import Settings
from jobhunt.db import DB, UserSettings
from jobhunt.normalize import Vacancy
from jobhunt.web.api import (
    MAX_AUTH_AGE_SECONDS,
    VACANCIES_LIMIT,
    PREMIUM_USER_KEY,
    premium_only,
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
    db.conn.execute("UPDATE vacancies SET first_seen_at = '2000-01-01T00:00:00+00:00'")
    db.conn.commit()
    if prefs is not None:
        db.save_user_settings(prefs)
    db.close()
    return str(path)


def run_api(db_path, scenario, token=TOKEN, settings=None, monitor_service=None):
    async def go():
        app = create_app(api=ApiDeps(
            bot_token=token, settings=settings or Settings(), db_path=db_path,
            monitor_service=monitor_service,
        ))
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
    assert body["profile"] == {
        "user_id": USER_ID, "registered": False, "is_premium": False,
        "onboarded": False, "can_manage_monitor": False,
    }


MONITOR_PATH = "/api/admin/monitor"


def test_admin_monitor_auth_and_profile(tmp_path):
    db_path = make_db(tmp_path, prefs=UserSettings(user_id=7, is_premium=True))

    async def scenario(client):
        for user, allowed in ((USER_ID, True), (7, False)):
            raw = init_data(user_id=user)
            response = await client.post("/api/auth", json={"initData": raw})
            assert (await response.json())["profile"]["can_manage_monitor"] is allowed
        for headers, expected in (
            ({}, 401),
            ({"Authorization": f"tma {init_data(token='999:OTHER')}"}, 401),
            ({"Authorization": f"tma {init_data(auth_date=1)}"}, 401),
            ({"Authorization": f"tma {init_data(user_id=7)}"}, 403),
            ({"Authorization": f"tma {init_data()}"}, 503),
        ):
            for method in ("GET", "POST"):
                response = await client.request(method, MONITOR_PATH, headers=headers)
                assert response.status == expected
                assert set(await response.json()) == {"error"}

    run_api(db_path, scenario, settings=Settings(admin_id=USER_ID))


def test_admin_monitor_actions_share_chat_state(tmp_path):
    db_path = make_db(tmp_path)
    bot = SimpleNamespace(
        id=1,
        get_chat=AsyncMock(return_value=SimpleNamespace(id=-100123, type="supergroup")),
        get_chat_member=AsyncMock(return_value=SimpleNamespace(status="member")),
        get_me=AsyncMock(return_value=SimpleNamespace(can_read_all_group_messages=True)),
    )
    service = MonitorService(db_path, bot)
    service.reader = SimpleNamespace(
        search=AsyncMock(return_value=[("Работа Омск", "omsk_jobs")]),
        resolve=AsyncMock(return_value=SimpleNamespace(peer_id=123)),
        messages=AsyncMock(return_value=[
            SimpleNamespace(id=2, text="Не ищу работу", link="https://t.me/omsk_jobs/2"),
            SimpleNamespace(id=1, text="Ищу  работу", link="https://t.me/omsk_jobs/1"),
        ]),
    )

    async def scenario(client):
        headers = {"Authorization": f"tma {init_data()}"}

        async def post(payload, status=200):
            response = await client.post(MONITOR_PATH, headers=headers, json=payload)
            assert response.status == status
            return await response.json()

        for payload in ([], {"action": []}, {"action": "search", "query": "x"},
                        {"action": "add", "source": 123}, {"action": "recent", "source": "invalid"}):
            assert set(await post(payload, 400)) == {"error"}
        invalid_json = await client.post(MONITOR_PATH, headers=headers, data="{")
        assert invalid_json.status == 400
        service.reader.resolve.assert_not_awaited()
        service.reader.search.assert_not_awaited()

        assert await post({"action": "search", "query": " работа "}) == {
            "ok": True, "items": [{"title": "Работа Омск", "handle": "omsk_jobs"}],
        }
        service.reader.search.assert_awaited_once_with("работа", 10)
        assert set(await post({"action": "search", "query": "работа"}, 503)) == {"error"}
        assert await post({"action": "recent", "source": "@omsk_jobs"}) == {
            "ok": True, "items": [{"text": "Ищу работу", "link": "https://t.me/omsk_jobs/1"}],
        }
        source = "@OMSK_jobs"
        added = await post({"action": "add", "source": source})
        assert set(added) == {"ok", "outcome", "message"}
        assert added["ok"] is True and added["outcome"] == "added"
        assert await service.command("list") == "@omsk_jobs"
        assert (await post({"action": "add", "source": source}))["outcome"] == "exists"
        service.search_after = 0
        service.reader.search.side_effect = FloodWaitError(request=None, capture=120)
        assert "Пауза" in (await post({"action": "search", "query": "работа"}, 503))["error"]
        assert "Пауза" in await service.command("status")
        response = await client.get(MONITOR_PATH, headers=headers)
        status = await response.json()
        assert response.status == 200 and "Пауза" in status.pop("pause")
        assert status == {
            "ok": True, "state": service.state, "read_error": "",
            "delivery_state": service.delivery_state, "last_poll": None,
            "interval": 60, "source_limit": 10, "sources": ["@omsk_jobs"],
        }
        service.reader = None
        assert set(await post({"action": "recent", "source": source}, 503)) == {"error"}
        assert (await post({"action": "remove", "source": source}))["outcome"] == "removed"
        assert (await post({"action": "remove", "source": source}))["outcome"] == "not_found"
        assert (await (await client.get(MONITOR_PATH, headers=headers)).json())["sources"] == []

    run_api(db_path, scenario, settings=Settings(admin_id=USER_ID), monitor_service=service)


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


# ---- фильтры шторки: ?sphere=&remote=&min_salary= ----

import pytest
from multidict import MultiDict

from jobhunt.web.api import FeedFilters, FilterError, apply_filters, parse_filters


def fetch(db_path, query=""):
    async def scenario(client):
        response = await client.get(
            "/api/vacancies" + query, headers={"Authorization": f"tma {init_data()}"}
        )
        return response.status, await response.json()

    return run_api(db_path, scenario)


def titles(body):
    return [item["title"] for item in body["items"]]


def add_direct(db, title, *, contact="@omsk_jobs", created_at="2026-11-02T10:00:00+00:00", status="approved"):
    employer_id = db.upsert_employer(111, "test_employer", "Прямой работодатель")
    vacancy_id = db.submit_employer_vacancy(
        employer_id=employer_id, category_id=db.list_categories()[0]["id"],
        title=title, salary="60 000 ₽ за смену", description="Описание", contact_info=contact,
    )
    if status in {"approved", "expired"}:
        assert db.approve_employer_vacancy(
            vacancy_id, is_direct_employer=True, needs_experience=False, work_format="office",
        )
    elif status == "rejected":
        assert db.reject_employer_vacancy(vacancy_id, "Тест")
    with db.conn:
        db.conn.execute("UPDATE employer_vacancies SET created_at = ? WHERE id = ?", (created_at, vacancy_id))
        if status == "expired":
            db.conn.execute("UPDATE employer_vacancies SET expires_at = ? WHERE id = ?", (created_at, vacancy_id))
    return f"direct:{vacancy_id}"


def test_vacancy_sources_merge_only_visible_rows_and_keep_parsed_filters(tmp_path):
    db_path = make_db(tmp_path, vacancies=[
        V(1, title="Программист", salary_from=100000),
        V(3, title="Кассир", salary_from=10000),
        V(4, title="Свежий программист", salary_from=100000),
    ], prefs=UserSettings(user_id=USER_ID, city="Омск", job_types=("it",), min_salary=50000))
    db = DB(db_path)
    try:
        direct_key = add_direct(db, "Водитель")
        for status in ("pending", "rejected", "expired"):
            add_direct(db, status, status=status)
        with db.conn:
            db.conn.execute(
                "UPDATE vacancies SET first_seen_at = ? WHERE key = 'superjob:4'",
                (datetime.now(timezone.utc).isoformat(timespec="seconds"),),
            )
    finally:
        db.close()

    expected_direct = {
        "key": direct_key, "source": "direct", "title": "Водитель", "company": "Прямой работодатель",
        "salary_text": "60 000 ₽ за смену", "published_at": "2026-11-02T10:00:00+00:00",
        "contact": {"kind": "telegram", "url": "https://t.me/omsk_jobs"},
    }
    status, direct = fetch(db_path, "?source=direct&remote=true&min_salary=1000000")
    assert status == 200 and direct["items"] == [expected_direct]
    status, parsed = fetch(db_path, "?source=parsed")
    assert status == 200 and [item["source"] for item in parsed["items"]] == ["superjob"]
    assert titles(parsed) == ["Программист"]
    status, merged = fetch(db_path)
    assert status == 200 and merged["count"] == 2
    assert merged["premium"] is False
    assert merged["items"] == [expected_direct, *parsed["items"]]
    assert fetch(db_path, "?min_salary=1000000")[1]["items"] == [expected_direct]


@pytest.mark.parametrize(("contact", "expected"), [
    ("http://omsk.hh.ru:80/vacancy/1", {"kind": "hh", "url": "https://omsk.hh.ru/vacancy/1"}),
    ("+7 (999) 123-45-67", {"kind": "phone", "url": "tel:+79991234567"}),
    ("javascript:alert(1)", None),
    ("https://hh.ru.example.org/vacancy/1", None),
    ("https://someone@hh.ru/vacancy/1", None),
    ("https://hh.ru/vacancy/1\x7f", None),
    ("@short!", None),
    ("+7 (999)", None),
])
def test_direct_contact_only_returns_validated_link(tmp_path, contact, expected):
    db_path = make_db(tmp_path)
    db = DB(db_path)
    try:
        add_direct(db, "Водитель", contact=contact)
    finally:
        db.close()
    status, body = fetch(db_path, "?source=direct")
    assert status == 200
    assert body["items"][0]["contact"] == expected


def test_merged_feed_applies_one_limit_after_ordering(tmp_path):
    db_path = make_db(tmp_path, vacancies=[V(3, source="hh", key="hh:3")])
    db = DB(db_path)
    try:
        keys = [add_direct(db, f"Прямая {n}") for n in range(VACANCIES_LIMIT + 1)]
    finally:
        db.close()
    status, body = fetch(db_path)
    assert status == 200 and body["count"] == VACANCIES_LIMIT
    assert body["items"][0]["source"] == "hh"
    assert [item["key"] for item in body["items"]] == ["hh:3", *reversed(keys[2:])]


@pytest.mark.parametrize("query", ["", "?source=parsed"])
def test_feed_keeps_fresh_secondary_sources_without_bypassing_filters(tmp_path, query):
    now = datetime.now(timezone.utc).replace(microsecond=0)
    today = now.isoformat()
    yesterday = (now - timedelta(days=1)).date().isoformat()
    rows = [V(i, source="hh", key=f"hh:{i}", published_at=today)
            for i in range(1, VACANCIES_LIMIT + 2)]
    rows.extend([
        V(1, title="Оператор склада", published_at=yesterday),
        V(2, title="Младший оператор", published_at=today, salary_from=10000),
        V(3, title="Спам", published_at=today, red_flags=["спам"]),
        V(1, title="Механик", source="trudvsem", key="trudvsem:1", published_at=yesterday),
        V(2, title="Кладовщик", source="trudvsem", key="trudvsem:2", published_at=today),
        V(1, title="Архив", source="telegram_web", key="telegram_web:1", published_at="2000-01-01"),
    ])
    db_path = make_db(tmp_path, rows, prefs=UserSettings(user_id=USER_ID, city="Омск", min_salary=40000))
    db = DB(db_path)
    try:
        with db.conn:
            db.conn.execute("UPDATE vacancies SET first_seen_at = ? WHERE key = 'trudvsem:2'", (today,))
    finally:
        db.close()
    status, body = fetch(db_path, query)
    assert status == 200 and body["count"] == VACANCIES_LIMIT
    assert [item["source"] for item in body["items"][:4]] == ["hh", "superjob", "trudvsem", "hh"]
    keys = [item["key"] for item in body["items"]]
    assert len(set(keys)) == len(keys)
    assert not {"superjob:2", "superjob:3", "trudvsem:2", "telegram_web:1"}.intersection(keys)


def test_vacancies_rejects_bad_source_after_auth(tmp_path):
    db_path = make_db(tmp_path)

    async def scenario(client):
        for query in ("source=hh", "source="):
            path = f"/api/vacancies?{query}"
            assert (await client.get(path)).status == 401
            assert (await client.get(path, headers=auth_header())).status == 400

    run_api(db_path, scenario)


def feed_vacancies():
    return [
        V(1, title="Программист Python", salary_from=90000),
        V(2, title="Кассир", salary_from=45000),
        V(3, title="Оператор чата", salary_from=60000, city=None, is_remote=True),
        V(4, title="Кладовщик", salary_from=32000),
    ]


def test_parse_filters_empty_query_is_inactive():
    filters = parse_filters(MultiDict())
    assert filters == FeedFilters()
    assert not filters.active


def test_parse_filters_reads_all_params():
    query = MultiDict([("sphere", "it,support"), ("remote", "TRUE"), ("min_salary", "55000")])
    filters = parse_filters(query)
    assert filters.spheres == ("it", "support")
    assert filters.remote is True
    assert filters.min_salary == 55000


def test_parse_filters_accepts_repeated_sphere_and_dedups():
    filters = parse_filters(MultiDict([("sphere", "it"), ("sphere", "banking,it")]))
    assert filters.spheres == ("it", "banking")


@pytest.mark.parametrize(
    "query",
    [
        {"sphere": "nope"},
        {"remote": "maybe"},
        {"min_salary": "много"},
        {"min_salary": "-1"},
        {"min_salary": "99999999"},
    ],
)
def test_parse_filters_rejects_bad_values(query):
    with pytest.raises(FilterError):
        parse_filters(MultiDict(query))


def test_apply_filters_without_filters_keeps_profile():
    prefs = UserSettings(user_id=USER_ID, job_types=("it",))
    assert apply_filters(prefs, USER_ID, FeedFilters()) is prefs


def test_apply_filters_overrides_only_given_fields():
    prefs = UserSettings(user_id=USER_ID, city="Омск", remote=False, job_types=("it",), min_salary=40000)
    result = apply_filters(prefs, USER_ID, FeedFilters(min_salary=70000))
    assert result.min_salary == 70000
    assert result.job_types == ("it",)
    assert result.city == "Омск"
    assert prefs.min_salary == 40000


def test_apply_filters_remote_true_means_only_remote():
    prefs = UserSettings(user_id=USER_ID, city="Омск", remote=False)
    result = apply_filters(prefs, USER_ID, FeedFilters(remote=True))
    assert result.remote is True
    assert result.city is None


def test_apply_filters_remote_false_restores_city_for_remote_only_profile():
    prefs = UserSettings(user_id=USER_ID, city=None, remote=True)
    result = apply_filters(prefs, USER_ID, FeedFilters(remote=False))
    assert result.remote is False
    assert result.city == "Омск"


def test_vacancies_without_params_behave_as_before(tmp_path):
    prefs = UserSettings(user_id=USER_ID, city="Омск", remote=True, min_salary=40000)
    db_path = make_db(tmp_path, vacancies=feed_vacancies(), prefs=prefs)
    status, body = fetch(db_path)
    assert status == 200
    assert sorted(titles(body)) == ["Кассир", "Оператор чата", "Программист Python"]
    assert body["filters"] == {"spheres": [], "remote": None, "min_salary": None, "location": None, "stop_words": []}


def test_vacancies_filter_by_sphere(tmp_path):
    prefs = UserSettings(user_id=USER_ID, city="Омск", remote=True, min_salary=0)
    db_path = make_db(tmp_path, vacancies=feed_vacancies(), prefs=prefs)
    status, body = fetch(db_path, "?sphere=it")
    assert status == 200
    assert titles(body) == ["Программист Python"]
    assert body["filters"]["spheres"] == ["it"]


def test_vacancies_filter_by_multiple_spheres(tmp_path):
    prefs = UserSettings(user_id=USER_ID, city="Омск", remote=True, min_salary=0)
    db_path = make_db(tmp_path, vacancies=feed_vacancies(), prefs=prefs)
    _, body = fetch(db_path, "?sphere=it,banking")
    assert sorted(titles(body)) == ["Кассир", "Программист Python"]


def test_vacancies_filter_remote_true_returns_only_remote(tmp_path):
    prefs = UserSettings(user_id=USER_ID, city="Омск", remote=False, min_salary=0)
    db_path = make_db(tmp_path, vacancies=feed_vacancies(), prefs=prefs)
    _, body = fetch(db_path, "?remote=true")
    assert titles(body) == ["Оператор чата"]
    assert all(item["is_remote"] for item in body["items"])


def test_vacancies_filter_remote_false_returns_only_office(tmp_path):
    prefs = UserSettings(user_id=USER_ID, city="Омск", remote=True, min_salary=0)
    db_path = make_db(tmp_path, vacancies=feed_vacancies(), prefs=prefs)
    _, body = fetch(db_path, "?remote=false")
    assert "Оператор чата" not in titles(body)
    assert len(titles(body)) == 3


def test_vacancies_filter_by_min_salary_overrides_profile(tmp_path):
    prefs = UserSettings(user_id=USER_ID, city="Омск", remote=True, min_salary=30000)
    db_path = make_db(tmp_path, vacancies=feed_vacancies(), prefs=prefs)
    _, body = fetch(db_path, "?min_salary=55000")
    assert sorted(titles(body)) == ["Оператор чата", "Программист Python"]
    assert body["filters"]["min_salary"] == 55000


def test_vacancies_filters_combine(tmp_path):
    prefs = UserSettings(user_id=USER_ID, city="Омск", remote=False, min_salary=0)
    db_path = make_db(tmp_path, vacancies=feed_vacancies(), prefs=prefs)
    _, body = fetch(db_path, "?sphere=support&remote=true&min_salary=50000")
    assert titles(body) == ["Оператор чата"]


def test_vacancies_filter_does_not_bypass_stop_words_or_red_flags(tmp_path):
    prefs = UserSettings(user_id=USER_ID, city="Омск", remote=True, stop_words=("кассир",), min_salary=0)
    flagged = V(5, title="Программист-продавец")
    flagged.red_flags = ["продаж"]
    db_path = make_db(tmp_path, vacancies=feed_vacancies() + [flagged], prefs=prefs)
    _, body = fetch(db_path, "?sphere=it,banking")
    assert titles(body) == ["Программист Python"]


def test_vacancies_filters_work_for_unregistered_user(tmp_path):
    db_path = make_db(tmp_path, vacancies=feed_vacancies())
    status, body = fetch(db_path, "?sphere=it")
    assert status == 200
    assert titles(body) == ["Программист Python"]


def test_vacancies_response_lists_filter_options(tmp_path):
    db_path = make_db(tmp_path, vacancies=feed_vacancies())
    _, body = fetch(db_path)
    keys = [sphere["key"] for sphere in body["options"]["spheres"]]
    assert "it" in keys and "banking" in keys
    assert body["options"]["salary_choices"] == [30000, 40000, 55000, 80000]


@pytest.mark.parametrize(
    "query", ["?sphere=nope", "?remote=maybe", "?min_salary=abc", "?min_salary=-5"]
)
def test_vacancies_bad_filter_returns_400(tmp_path, query):
    db_path = make_db(tmp_path, vacancies=feed_vacancies())
    status, body = fetch(db_path, query)
    assert status == 400
    assert "error" in body


def test_vacancies_bad_filter_still_requires_auth(tmp_path):
    db_path = make_db(tmp_path)

    async def scenario(client):
        return (await client.get("/api/vacancies?sphere=nope")).status

    assert run_api(db_path, scenario) == 401


def auth_header(user_id: int = USER_ID) -> dict:
    return {"Authorization": "tma " + init_data(user_id)}


def test_favorite_add_list_remove_roundtrip(tmp_path):
    db_path = make_db(tmp_path, [V(1), V(2)], prefs=UserSettings(user_id=USER_ID))

    async def scenario(client):
        added = await client.post("/api/favorites/superjob:1", headers=auth_header())
        again = await client.post("/api/favorites/superjob:1", headers=auth_header())
        listed = await client.get("/api/favorites", headers=auth_header())
        removed = await client.delete("/api/favorites/superjob:1", headers=auth_header())
        after = await client.get("/api/favorites", headers=auth_header())
        return (
            added.status, await added.json(),
            again.status,
            listed.status, await listed.json(),
            removed.status,
            after.status, await after.json(),
        )

    a_status, a_body, again_status, l_status, l_body, r_status, af_status, af_body = run_api(
        db_path, scenario
    )
    assert a_status == again_status == l_status == r_status == af_status == 200
    assert a_body["favorite"] is True
    assert [item["key"] for item in l_body["items"]] == ["superjob:1"]
    assert l_body["items"][0]["is_favorite"] is True
    assert af_body["items"] == []


def test_favorite_is_per_user(tmp_path):
    db_path = make_db(tmp_path, [V(1)])

    async def scenario(client):
        await client.post("/api/favorites/superjob:1", headers=auth_header(USER_ID))
        other = await client.get("/api/favorites", headers=auth_header(7))
        return await other.json()

    assert run_api(db_path, scenario)["items"] == []


def test_favorite_unknown_vacancy_is_404(tmp_path):
    db_path = make_db(tmp_path, [V(1)])

    async def scenario(client):
        response = await client.post("/api/favorites/superjob:999", headers=auth_header())
        return response.status

    assert run_api(db_path, scenario) == 404


def test_favorite_requires_signed_init_data(tmp_path):
    db_path = make_db(tmp_path, [V(1)])

    async def scenario(client):
        post = await client.post("/api/favorites/superjob:1")
        get = await client.get("/api/favorites")
        delete = await client.delete("/api/favorites/superjob:1")
        return post.status, get.status, delete.status

    assert run_api(db_path, scenario) == (401, 401, 401)


def test_feed_marks_saved_vacancies(tmp_path):
    db_path = make_db(
        tmp_path, [V(1), V(2)], prefs=UserSettings(user_id=USER_ID, city="Омск", min_salary=0)
    )

    async def scenario(client):
        await client.post("/api/favorites/superjob:2", headers=auth_header())
        response = await client.get("/api/vacancies", headers=auth_header())
        return await response.json()

    flags = {item["key"]: item["is_favorite"] for item in run_api(db_path, scenario)["items"]}
    assert flags == {"superjob:1": False, "superjob:2": True}


def run_with_premium_probe(db_path, scenario):
    async def go():
        app = create_app(api=ApiDeps(bot_token=TOKEN, settings=Settings(), db_path=db_path))

        async def probe(request):
            return web.json_response({"user_id": request[PREMIUM_USER_KEY]})

        app.router.add_get("/api/_probe", premium_only(probe))
        async with TestClient(TestServer(app)) as client:
            return await scenario(client)

    return asyncio.run(go())


def test_premium_gate_blocks_free_user_with_403(tmp_path):
    db_path = make_db(tmp_path, prefs=UserSettings(user_id=USER_ID))

    async def scenario(client):
        response = await client.get("/api/_probe", headers=auth_header())
        return response.status, await response.json()

    status, body = run_with_premium_probe(db_path, scenario)
    assert status == 403
    assert body == {"error": "premium_required", "message": "Доступно только в Premium"}


def test_premium_gate_passes_premium_user(tmp_path):
    db_path = make_db(tmp_path, prefs=UserSettings(user_id=USER_ID))
    db = DB(db_path)
    db.set_premium(USER_ID, True)
    db.close()

    async def scenario(client):
        response = await client.get("/api/_probe", headers=auth_header())
        return response.status, await response.json()

    assert run_with_premium_probe(db_path, scenario) == (200, {"user_id": USER_ID})


def test_premium_gate_without_profile_is_403(tmp_path):
    db_path = make_db(tmp_path)

    async def scenario(client):
        response = await client.get("/api/_probe", headers=auth_header())
        return response.status

    assert run_with_premium_probe(db_path, scenario) == 403


def test_premium_gate_requires_signed_init_data(tmp_path):
    db_path = make_db(tmp_path, prefs=UserSettings(user_id=USER_ID))

    async def scenario(client):
        response = await client.get("/api/_probe")
        return response.status

    assert run_with_premium_probe(db_path, scenario) == 401


@pytest.mark.parametrize(
    ("access", "expected_status"),
    [("anonymous", 401), ("free", 403), ("expired", 403), ("active", 200), ("admin", 200)],
)
def test_registered_premium_routes_enforce_access(tmp_path, monkeypatch, access, expected_status):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("YANDEX_GPT_KEY", raising=False)
    prefs = None if access == "admin" else UserSettings(user_id=USER_ID)
    db_path = make_db(tmp_path, [V(1)], prefs=prefs)
    if access in ("expired", "active"):
        db = DB(db_path)
        db.register_contact(USER_ID)
        db.register_contact(USER_ID + 1, referred_by=USER_ID)
        now = datetime.now(timezone.utc) - timedelta(days=8 if access == "expired" else 0)
        assert db.reward_referrer(USER_ID + 1, 7, now=now) is not None
        db.close()

    async def scenario(client):
        headers = {} if access == "anonymous" else auth_header()
        json_body = {"vacancy_id": "superjob:1"}
        requests = [
            await client.post("/api/generate_cover_letter", headers=headers, json=json_body),
            await client.post("/api/vacancy_summary", headers=headers, json=json_body),
            await client.get("/api/analytics/salaries", headers=headers),
        ]
        return [(response.status, await response.json()) for response in requests]

    settings = Settings(admin_id=USER_ID if access == "admin" else None)
    results = run_api(db_path, scenario, settings=settings)
    for (status, body), field in zip(results, ("letter", "summary", "items")):
        assert status == expected_status
        if status == 403:
            assert body == {"error": "premium_required", "message": "Доступно только в Premium"}
        elif status == 200:
            assert field in body
            if field == "items":
                assert body == {"currency": "RUB", "total_count": 0, "items": []}


def test_free_user_does_not_see_fresh_vacancies(tmp_path):
    db_path = make_db(
        tmp_path, [V(1), V(2)], prefs=UserSettings(user_id=USER_ID, city="Омск", min_salary=0)
    )
    fresh_key = "superjob:2"

    async def scenario(client):
        import sqlite3
        conn = sqlite3.connect(db_path)
        conn.execute(
            "UPDATE vacancies SET first_seen_at = ? WHERE key = ?",
            (datetime.now(timezone.utc).isoformat(timespec="seconds"), fresh_key),
        )
        conn.commit()
        conn.close()
        response = await client.get("/api/vacancies", headers=auth_header())
        return await response.json()

    body = run_api(db_path, scenario)
    assert body["premium"] is False
    assert [item["key"] for item in body["items"]] == ["superjob:1"]


def test_premium_user_sees_fresh_vacancies(tmp_path):
    db_path = make_db(
        tmp_path, [V(1), V(2)], prefs=UserSettings(user_id=USER_ID, city="Омск", min_salary=0)
    )
    db = DB(db_path)
    db.set_premium(USER_ID, True)
    db.close()

    async def scenario(client):
        import sqlite3
        conn = sqlite3.connect(db_path)
        conn.execute(
            "UPDATE vacancies SET first_seen_at = ? WHERE key = 'superjob:2'",
            (datetime.now(timezone.utc).isoformat(timespec="seconds"),),
        )
        conn.commit()
        conn.close()
        response = await client.get("/api/vacancies", headers=auth_header())
        return await response.json()

    body = run_api(db_path, scenario)
    assert body["premium"] is True
    assert {item["key"] for item in body["items"]} == {"superjob:1", "superjob:2"}


def test_saving_settings_keeps_premium_flag(tmp_path):
    db_path = make_db(tmp_path, prefs=UserSettings(user_id=USER_ID))
    db = DB(db_path)
    db.set_premium(USER_ID, True)
    db.save_user_settings(UserSettings(user_id=USER_ID, city="Омск", min_salary=55000))
    prefs = db.get_user_settings(USER_ID)
    db.close()
    assert prefs.is_premium is True
    assert prefs.min_salary == 55000


def cover_request(body, headers=None):
    async def scenario(client):
        response = await client.post("/api/generate_cover_letter", json=body, headers=headers or {})
        return response.status, await response.json()

    return scenario


def test_cover_letter_blocked_for_free_user(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    db_path = make_db(tmp_path, [V(1)], prefs=UserSettings(user_id=USER_ID))
    status, body = run_api(db_path, cover_request({"vacancy_id": "superjob:1"}, auth_header()))
    assert status == 403 and body["error"] == "premium_required"


def test_cover_letter_template_without_keys(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("YANDEX_GPT_KEY", raising=False)
    db_path = make_db(tmp_path, [V(1)], prefs=UserSettings(user_id=USER_ID))
    db = DB(db_path)
    db.set_premium(USER_ID, True)
    db.close()
    status, body = run_api(db_path, cover_request({"vacancy_id": "superjob:1"}, auth_header()))
    assert status == 200 and body["ok"] is True
    assert "Вакансия 1" in body["letter"] and "ООО Тест" in body["letter"]


def test_cover_letter_unknown_vacancy_is_404(tmp_path, monkeypatch):
    db_path = make_db(tmp_path, prefs=UserSettings(user_id=USER_ID))
    db = DB(db_path)
    db.set_premium(USER_ID, True)
    db.close()
    status, _ = run_api(db_path, cover_request({"vacancy_id": "superjob:999"}, auth_header()))
    assert status == 404


def test_cover_letter_bad_body_is_400(tmp_path):
    db_path = make_db(tmp_path, prefs=UserSettings(user_id=USER_ID))
    db = DB(db_path)
    db.set_premium(USER_ID, True)
    db.close()
    status, _ = run_api(db_path, cover_request({}, auth_header()))
    assert status == 400


def test_cover_letter_calls_llm_when_key_set(monkeypatch):
    from jobhunt.web import cover_letter

    seen = {}

    async def fake_openai(session, api_key, prompt):
        seen["key"], seen["prompt"] = api_key, prompt
        return "Письмо от LLM"

    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setattr(cover_letter, "_openai", fake_openai)
    source = cover_letter.LetterSource(title="Кассир", company="Магнит", description="Работа с кассой")
    letter = asyncio.run(cover_letter.generate(source))
    assert letter == "Письмо от LLM"
    assert seen["key"] == "sk-test"
    assert "Кассир" in seen["prompt"] and "Магнит" in seen["prompt"] and "Работа с кассой" in seen["prompt"]


@pytest.mark.parametrize("provider", ["openai", "yandex"])
@pytest.mark.parametrize(
    "result",
    [
        ClientError("provider unavailable"),
        asyncio.TimeoutError(),
        json.JSONDecodeError("invalid JSON", "!", 0),
        {},
        None,
        ["text"],
        " \n\t ",
        "  Готовое письмо  ",
    ],
    ids=["http-error", "timeout", "invalid-json", "missing-fields", "null", "non-text", "blank", "valid"],
)
def test_cover_letter_returns_template_on_provider_failure(tmp_path, monkeypatch, provider, result):
    from jobhunt.web import cover_letter

    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("YANDEX_GPT_KEY", "test-key")
    monkeypatch.setenv("YANDEX_FOLDER_ID", "test-folder")
    if provider == "openai":
        monkeypatch.setenv("OPENAI_API_KEY", "sk-test")

    class ProviderResponse:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            pass

        status = 200

        def raise_for_status(self):
            pass

        async def text(self):
            return ""

        async def json(self):
            if isinstance(result, Exception):
                raise result
            if result == {}:
                return result
            if provider == "openai":
                return {"choices": [{"message": {"content": result}}]}
            return {"result": {"alternatives": [{"message": {"text": result}}]}}

    monkeypatch.setattr(cover_letter.aiohttp.ClientSession, "post", lambda *a, **k: ProviderResponse())
    vacancy = V(1)
    db_path = make_db(tmp_path, [vacancy], prefs=UserSettings(user_id=USER_ID))
    db = DB(db_path)
    db.set_premium(USER_ID, True)
    db.close()

    status, body = run_api(db_path, cover_request({"vacancy_id": vacancy.key}, auth_header()))
    source = cover_letter.LetterSource(vacancy.title, vacancy.company, vacancy.description)
    expected = "Готовое письмо" if result == "  Готовое письмо  " else cover_letter.template_letter(source)
    assert status == 200
    assert body == {"ok": True, "vacancy_id": vacancy.key, "letter": expected}


def test_salary_stats_averages_by_sphere_and_skips_unknowns():
    from jobhunt.web.api import salary_stats

    vacancies = [
        V(1, title="Кассир", salary_from=30000, salary_to=90000, experience="Без опыта"),
        V(2, title="Кассир смены", salary_from=40000, experience="Без опыта"),
        V(3, title="Программист", salary_from=100000, experience="Без опыта"),
        V(4, title="Кассир", salary_from=None, salary_to=55000, experience="Без опыта"),
        V(5, title="Грузчик", salary_from=0, experience="Без опыта"),
        V(6, title="Непонятная должность", salary_from=90000, experience="Без опыта"),
        V(7, title="Курьер", red_flags=["взыскан"], experience="Без опыта"),
        V(8, title="Кассир", salary_from=-1, experience="Без опыта"),
        V(9, title="Кассир", currency="USD", experience="Без опыта"),
        V(10, title="Кассир", city="Москва", is_remote=True, experience="Без опыта"),
        V(11, title="Кассир", city=None, experience="Без опыта"),
        V(12, title="Кассир", experience=None),
        V(13, title="Кассир", salary_from=35000, experience="Не имеет значения"),
        V(14, title="Кассир", experience="От 1 года"),
    ]
    rows = salary_stats(vacancies)
    assert rows == [
        {"sphere": "it", "label": "💻 IT и интернет", "average": 100000, "count": 1},
        {"sphere": "banking", "label": "💼 Банки и финансы", "average": 35000, "count": 3},
    ]


def test_salary_analytics_requires_premium(tmp_path):
    db_path = make_db(tmp_path, prefs=UserSettings(user_id=USER_ID))

    async def scenario(client):
        response = await client.get("/api/analytics/salaries", headers=auth_header())
        return response.status, await response.json()

    status, body = run_api(db_path, scenario)
    assert status == 403 and body["error"] == "premium_required"


def test_salary_analytics_returns_averages_for_premium(tmp_path):
    db_path = make_db(
        tmp_path,
        [
            V(1, title="Кассир", salary_from=30000, experience="Без опыта"),
            V(2, title="Кассир", salary_from=50000, experience="Без опыта"),
            V(3, title="Кассир", salary_from=90000, experience="Без опыта"),
            V(4, title="Программист", salary_from=100000, experience="Без опыта"),
        ],
        prefs=UserSettings(user_id=USER_ID),
    )
    db = DB(db_path)
    db.set_premium(USER_ID, True)
    db.deactivate(["superjob:3"])
    db.close()

    async def scenario(client):
        response = await client.get("/api/analytics/salaries", headers=auth_header())
        return response.status, await response.json()

    assert run_api(db_path, scenario) == (200, {
        "currency": "RUB",
        "total_count": 3,
        "items": [
            {"sphere": "it", "label": "💻 IT и интернет", "average": 100000, "count": 1},
            {"sphere": "banking", "label": "💼 Банки и финансы", "average": 40000, "count": 2},
        ],
    })


def run_referrals(db_path, scenario, bot_username="omwork_bot"):
    async def go():
        app = create_app(
            api=ApiDeps(
                bot_token=TOKEN,
                settings=Settings(),
                db_path=db_path,
                bot_username=bot_username,
            )
        )
        async with TestClient(TestServer(app)) as client:
            return await scenario(client)

    return asyncio.run(go())


def test_referrals_requires_signed_init_data(tmp_path):
    db_path = make_db(tmp_path)

    async def scenario(client):
        response = await client.get("/api/referrals")
        return response.status

    assert run_referrals(db_path, scenario) == 401


def test_referrals_returns_link_count_and_premium_date(tmp_path):
    db_path = make_db(tmp_path)
    db = DB(db_path)
    db.register_contact(USER_ID)
    db.register_contact(501, referred_by=USER_ID)
    db.reward_referrer(501, 7)
    db.close()

    async def scenario(client):
        response = await client.get(
            "/api/referrals", headers={"Authorization": f"tma {init_data()}"}
        )
        return response.status, await response.json()

    status, body = run_referrals(db_path, scenario)
    assert status == 200
    assert body["invited"] == 1
    assert body["link"] == f"https://t.me/omwork_bot?start=ref_{USER_ID}"
    assert body["reward_days"] == 7
    assert body["premium_until"] is not None


def test_referrals_without_bot_username_has_no_link(tmp_path):
    db_path = make_db(tmp_path)

    async def scenario(client):
        response = await client.get(
            "/api/referrals", headers={"Authorization": f"tma {init_data()}"}
        )
        return await response.json()

    body = run_referrals(db_path, scenario, bot_username=None)
    assert body["link"] is None
    assert body["invited"] == 0
    assert body["premium_until"] is None


class FakeBot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text):
        self.sent.append((chat_id, text))


def run_settings(db_path, body, headers=None, bot=None):
    async def go():
        app = create_app(
            api=ApiDeps(bot_token=TOKEN, settings=Settings(), db_path=db_path, bot=bot)
        )
        async with TestClient(TestServer(app)) as client:
            auth = {"Authorization": f"tma {init_data()}"} if headers is None else headers
            response = await client.post("/api/settings", json=body, headers=auth)
            return response.status, await response.json()

    return asyncio.run(go())


def test_settings_requires_signed_init_data(tmp_path):
    status, _ = run_settings(make_db(tmp_path), {"spheres": ["it"]}, headers={})
    assert status == 401


def test_settings_creates_profile_for_new_user(tmp_path):
    db_path = make_db(tmp_path)
    bot = FakeBot()
    status, body = run_settings(
        db_path,
        {"spheres": ["it", "banking"], "min_salary": 50000, "stop_groups": ["construction", "debt"]},
        bot=bot,
    )
    assert status == 200
    profile = body["profile"]
    assert profile["registered"] is True
    assert profile["onboarded"] is True
    assert profile["job_types"] == ["it", "banking"]
    assert profile["min_salary"] == 50000
    assert profile["stop_groups"] == ["construction", "debt"]
    # Новичок из шторки видит и Омск, и удалёнку: шага локации там нет.
    assert profile["city"] == "Омск" and profile["remote"] is True

    db = DB(db_path)
    saved = db.get_user_settings(USER_ID)
    db.close()
    assert "взыскан" in saved.stop_words
    assert bot.sent and bot.sent[0][0] == USER_ID
    assert "Настройки обновлены" in bot.sent[0][1]


def test_settings_keeps_location_and_digest_of_existing_user(tmp_path):
    db_path = make_db(
        tmp_path,
        prefs=UserSettings(user_id=USER_ID, city=None, remote=True, digest_enabled=False),
    )
    status, body = run_settings(db_path, {"spheres": [], "min_salary": 80000, "stop_groups": []})
    assert status == 200
    assert body["profile"]["city"] is None
    assert body["profile"]["remote"] is True
    assert body["profile"]["digest_enabled"] is False
    assert body["profile"]["job_types"] == []


def test_settings_rejects_bad_payload(tmp_path):
    db_path = make_db(tmp_path)
    status, body = run_settings(db_path, {"stop_groups": ["nope"]})
    assert status == 400
    assert "nope" in body["error"]
    db = DB(db_path)
    assert db.get_user_settings(USER_ID) is None
    db.close()


def test_settings_rewards_referrer_once(tmp_path):
    db_path = make_db(tmp_path)
    db = DB(db_path)
    db.register_contact(USER_ID, referred_by=501)
    db.close()
    bot = FakeBot()
    run_settings(db_path, {"spheres": ["it"]}, bot=bot)
    run_settings(db_path, {"spheres": ["sales"]}, bot=bot)
    db = DB(db_path)
    assert db.referral_count(501) == 1
    assert db.active_premium_until(501) is not None
    db.close()
    assert sum(1 for chat_id, _ in bot.sent if chat_id == 501) == 1


def test_auth_returns_onboarding_options(tmp_path):
    async def scenario(client):
        response = await client.post("/api/auth", json={"initData": init_data()})
        return await response.json()

    body = run_api(make_db(tmp_path), scenario)
    keys = {item["key"] for item in body["options"]["stop_groups"]}
    assert {"construction", "sales", "debt"} <= keys
    assert {item["key"] for item in body["options"]["spheres"]} >= {"it", "banking", "sales", "blue_collar"}


def test_application_roundtrip_and_status_in_feed(tmp_path):
    db_path = make_db(tmp_path, [V(1), V(2)], prefs=UserSettings(user_id=USER_ID))

    async def scenario(client):
        added = await client.post("/api/applications/superjob:1", headers=auth_header())
        again = await client.post("/api/applications/superjob:1", headers=auth_header())
        changed = await client.patch(
            "/api/applications/superjob:1", json={"status": "interview"}, headers=auth_header()
        )
        listed = await client.get("/api/applications", headers=auth_header())
        feed = await client.get("/api/vacancies", headers=auth_header())
        removed = await client.delete("/api/applications/superjob:1", headers=auth_header())
        after = await client.get("/api/applications", headers=auth_header())
        return (
            added.status, await added.json(), again.status, (await again.json())["created"],
            changed.status, listed.status, await listed.json(), await feed.json(),
            removed.status, await after.json(),
        )

    (a_st, a_body, again_st, again_created, c_st, l_st, l_body, feed_body,
     r_st, after_body) = run_api(db_path, scenario)
    assert a_st == 201 and a_body["created"] is True
    assert again_st == 200 and again_created is False
    assert c_st == 200 and l_st == 200 and r_st == 200
    assert l_body["items"][0]["status"] == "interview"
    assert l_body["items"][0]["remind_at"] is None
    assert l_body["items"][0]["vacancy"]["key"] == "superjob:1"
    statuses = {item["key"]: item["application"] for item in feed_body["items"]}
    assert statuses["superjob:1"] == "interview"
    assert statuses["superjob:2"] is None
    assert after_body["items"] == []


def test_application_sent_sets_reminder(tmp_path):
    db_path = make_db(tmp_path, [V(1)], prefs=UserSettings(user_id=USER_ID))

    async def scenario(client):
        await client.post("/api/applications/superjob:1", headers=auth_header())
        listed = await client.get("/api/applications", headers=auth_header())
        return (await listed.json())["items"][0]

    item = run_api(db_path, scenario)
    assert item["status"] == "sent"
    assert item["remind_at"] is not None


def test_application_is_per_user_and_validated(tmp_path):
    db_path = make_db(tmp_path, [V(1)])

    async def scenario(client):
        await client.post("/api/applications/superjob:1", headers=auth_header(USER_ID))
        other = await client.get("/api/applications", headers=auth_header(7))
        bad_status = await client.patch(
            "/api/applications/superjob:1", json={"status": "hired"}, headers=auth_header(USER_ID)
        )
        missing = await client.post("/api/applications/superjob:999", headers=auth_header(USER_ID))
        anon = await client.get("/api/applications")
        return (await other.json())["items"], bad_status.status, missing.status, anon.status

    items, bad, missing, anon = run_api(db_path, scenario)
    assert items == []
    assert bad == 400 and missing == 404 and anon == 401


def profile_request(method, body=None, headers=None):
    async def scenario(client):
        response = await client.request(method, "/api/profile", json=body, headers=headers or {})
        return response.status, await response.json()

    return scenario


def test_profile_roundtrip(tmp_path):
    db_path = make_db(tmp_path, prefs=UserSettings(user_id=USER_ID))
    payload = {"skills": "Excel, работа с 1С", "experience": "Кассир, 2 года", "education": "Колледж"}
    status, saved = run_api(db_path, profile_request("POST", payload, auth_header()))
    assert status == 200 and saved == {"ok": True, "profile": payload}
    status, loaded = run_api(db_path, profile_request("GET", headers=auth_header()))
    assert status == 200 and loaded["profile"] == payload


def test_profile_defaults_to_empty_fields(tmp_path):
    db_path = make_db(tmp_path, prefs=UserSettings(user_id=USER_ID))
    status, body = run_api(db_path, profile_request("GET", headers=auth_header()))
    assert status == 200
    assert body["profile"] == {"skills": "", "experience": "", "education": ""}


def test_profile_save_keeps_other_settings(tmp_path):
    db_path = make_db(tmp_path, prefs=UserSettings(user_id=USER_ID, min_salary=55000))
    run_api(db_path, profile_request("POST", {"skills": "Продажи"}, auth_header()))
    db = DB(db_path)
    prefs = db.get_user_settings(USER_ID)
    db.close()
    assert prefs.min_salary == 55000


def test_profile_requires_registration(tmp_path):
    db_path = make_db(tmp_path)
    status, _ = run_api(db_path, profile_request("POST", {"skills": "Продажи"}, auth_header()))
    assert status == 404


def test_profile_requires_auth(tmp_path):
    db_path = make_db(tmp_path, prefs=UserSettings(user_id=USER_ID))
    assert run_api(db_path, profile_request("GET"))[0] == 401
    assert run_api(db_path, profile_request("POST", {"skills": "x"}))[0] == 401


@pytest.mark.parametrize(
    "body",
    [
        {"skills": "x" * 1001},
        {"experience": "x" * 1501},
        {"education": "x" * 501},
        {"skills": ["Excel"]},
        ["skills"],
    ],
    ids=["skills-long", "experience-long", "education-long", "skills-not-text", "not-object"],
)
def test_profile_rejects_bad_input(tmp_path, body):
    db_path = make_db(tmp_path, prefs=UserSettings(user_id=USER_ID))
    status, _ = run_api(db_path, profile_request("POST", body, auth_header()))
    assert status == 400


def test_profile_is_per_user(tmp_path):
    db_path = make_db(tmp_path, prefs=UserSettings(user_id=USER_ID))
    db = DB(db_path)
    db.save_user_settings(UserSettings(user_id=7))
    db.close()
    run_api(db_path, profile_request("POST", {"skills": "Секрет"}, auth_header()))
    status, body = run_api(db_path, profile_request("GET", headers=auth_header(7)))
    assert status == 200 and body["profile"]["skills"] == ""


def test_cover_letter_prompt_uses_profile(tmp_path, monkeypatch):
    from jobhunt.web import cover_letter

    seen = {}

    async def fake_openai(session, api_key, prompt):
        seen["prompt"] = prompt
        return "Письмо"

    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setattr(cover_letter, "_openai", fake_openai)
    vacancy = V(1)
    db_path = make_db(tmp_path, [vacancy], prefs=UserSettings(user_id=USER_ID))
    db = DB(db_path)
    db.set_premium(USER_ID, True)
    db.save_profile(USER_ID, "Excel, 1С", "Кассир, 2 года", "")
    db.close()
    status, _ = run_api(db_path, cover_request({"vacancy_id": vacancy.key}, auth_header()))
    assert status == 200
    prompt = seen["prompt"]
    assert "Excel, 1С" in prompt and "Кассир, 2 года" in prompt
    assert "Обязательно используй следующие навыки кандидата: Excel, 1С" in prompt


def test_cover_letter_prompt_without_profile_is_unchanged():
    from jobhunt.web import cover_letter

    source = cover_letter.LetterSource(title="Кассир", company="Магнит", description="Работа с кассой")
    assert cover_letter.build_prompt(source) == cover_letter.PROMPT_TEMPLATE.format(
        title="Кассир", company="Магнит", description="Работа с кассой"
    )


SEARCH_FILTERS = {"location": "remote", "spheres": ["it"], "stop_words": ["продаж"], "min_salary": 60000}


def test_saved_search_create_list_delete_roundtrip(tmp_path):
    db_path = make_db(tmp_path, [V(1)], prefs=UserSettings(user_id=USER_ID))

    async def scenario(client):
        created = await client.post(
            "/api/saved_searches",
            headers=auth_header(),
            json={"name": "Python удалёнка", "filters_json": SEARCH_FILTERS},
        )
        body = await created.json()
        listed = await client.get("/api/saved_searches", headers=auth_header())
        removed = await client.delete(f"/api/saved_searches/{body['id']}", headers=auth_header())
        after = await client.get("/api/saved_searches", headers=auth_header())
        return created.status, body, listed.status, await listed.json(), removed.status, after.status, await after.json()

    c_status, c_body, l_status, l_body, r_status, a_status, a_body = run_api(db_path, scenario)
    assert c_status == 201
    assert c_body["filters"] == {"location": "remote", "spheres": ["it"], "stop_words": ["продаж"], "min_salary": 60000}
    assert l_status == 200
    assert [item["name"] for item in l_body["items"]] == ["Python удалёнка"]
    assert l_body["items"][0]["filters"] == c_body["filters"]
    assert r_status == 200
    assert a_status == 200 and a_body["items"] == []


def test_saved_search_is_per_user(tmp_path):
    db_path = make_db(tmp_path, [V(1)], prefs=UserSettings(user_id=USER_ID))

    async def scenario(client):
        created = await client.post(
            "/api/saved_searches",
            headers=auth_header(USER_ID),
            json={"name": "Моя", "filters_json": SEARCH_FILTERS},
        )
        search_id = (await created.json())["id"]
        other_list = await client.get("/api/saved_searches", headers=auth_header(7))
        other_delete = await client.delete(f"/api/saved_searches/{search_id}", headers=auth_header(7))
        owner_list = await client.get("/api/saved_searches", headers=auth_header(USER_ID))
        return (await other_list.json())["items"], other_delete.status, len((await owner_list.json())["items"])

    other_items, other_delete_status, owner_count = run_api(db_path, scenario)
    assert other_items == []
    assert other_delete_status == 404
    assert owner_count == 1


def test_saved_search_requires_signed_init_data(tmp_path):
    db_path = make_db(tmp_path, [V(1)], prefs=UserSettings(user_id=USER_ID))

    async def scenario(client):
        get = await client.get("/api/saved_searches")
        post = await client.post("/api/saved_searches", json={"name": "x", "filters_json": {}})
        delete = await client.delete("/api/saved_searches/1")
        return get.status, post.status, delete.status

    assert run_api(db_path, scenario) == (401, 401, 401)


@pytest.mark.parametrize(
    "body",
    [
        {"filters_json": SEARCH_FILTERS},
        {"name": "   ", "filters_json": SEARCH_FILTERS},
        {"name": "x" * 61, "filters_json": SEARCH_FILTERS},
        {"name": 5, "filters_json": SEARCH_FILTERS},
        {"name": "ok", "filters_json": "not-an-object"},
        {"name": "ok", "filters_json": {"spheres": ["nope"]}},
        {"name": "ok", "filters_json": {"spheres": "it"}},
        {"name": "ok", "filters_json": {"location": "mars"}},
        {"name": "ok", "filters_json": {"stop_words": "продаж"}},
        {"name": "ok", "filters_json": {"min_salary": "60000"}},
        {"name": "ok", "filters_json": {"min_salary": True}},
        {"name": "ok", "filters_json": {"min_salary": -1}},
    ],
)
def test_saved_search_rejects_bad_input(tmp_path, body):
    db_path = make_db(tmp_path, [V(1)], prefs=UserSettings(user_id=USER_ID))

    async def scenario(client):
        response = await client.post("/api/saved_searches", headers=auth_header(), json=body)
        listed = await client.get("/api/saved_searches", headers=auth_header())
        return response.status, (await listed.json())["items"]

    status, items = run_api(db_path, scenario)
    assert status == 400
    assert items == []


def test_saved_search_delete_unknown_id_is_404(tmp_path):
    db_path = make_db(tmp_path, [V(1)], prefs=UserSettings(user_id=USER_ID))

    async def scenario(client):
        response = await client.delete("/api/saved_searches/999", headers=auth_header())
        bad = await client.delete("/api/saved_searches/abc", headers=auth_header())
        return response.status, bad.status

    assert run_api(db_path, scenario) == (404, 400)


def test_saved_search_limit_per_user(tmp_path, monkeypatch):
    import jobhunt.web.api as api

    monkeypatch.setattr(api, "SAVED_LIMIT", 2)
    db_path = make_db(tmp_path, [V(1)], prefs=UserSettings(user_id=USER_ID))

    async def scenario(client):
        statuses = []
        for index in range(3):
            response = await client.post(
                "/api/saved_searches",
                headers=auth_header(),
                json={"name": f"п{index}", "filters_json": {}},
            )
            statuses.append(response.status)
        return statuses

    assert run_api(db_path, scenario) == [201, 201, 409]


def test_demo_vacancies_return_up_to_eight_without_auth(tmp_path):
    vacancies = [
        V(1, title="Старая", published_at="2026-11-01"),
        V(2, title="Средняя", published_at="2026-11-02", red_flags=("долги",)),
        V(3, title="Вторая", published_at="2026-11-03"),
        V(4, title="Третья", published_at="2026-11-04", description=None),
        V(5, title="Четвёртая", published_at="2026-11-05"),
    ]
    db_path = make_db(tmp_path, vacancies=vacancies)

    async def scenario(client):
        response = await client.get("/api/demo_vacancies")
        return response.status, await response.json()

    status, body = run_api(db_path, scenario)
    assert status == 200
    assert body["count"] == 4
    assert [item["title"] for item in body["items"]] == ["Четвёртая", "Третья", "Вторая", "Старая"]
    for item in body["items"]:
        assert set(item) == {"title", "company", "salary", "description"}
        assert "red_flags" not in item and "url" not in item


def test_demo_vacancies_empty_database_returns_fallback(tmp_path):
    db_path = make_db(tmp_path)

    async def scenario(client):
        response = await client.get("/api/demo_vacancies")
        return response.status, await response.json()

    status, body = run_api(db_path, scenario)
    assert status == 200
    assert body["count"] == 2
    assert all(item["title"] and item["salary"] for item in body["items"])


def test_demo_vacancies_db_error_returns_fallback(tmp_path):
    import sqlite3
    from unittest.mock import patch

    db_path = make_db(tmp_path, vacancies=[V(1, title="Есть")])

    async def scenario(client):
        with patch("jobhunt.web.api.DB.all", side_effect=sqlite3.OperationalError("boom")):
            response = await client.get("/api/demo_vacancies")
        return response.status, await response.json()

    status, body = run_api(db_path, scenario)
    assert status == 200
    assert body["count"] == 2


def test_salary_analytics_keyword_returns_median_and_average(tmp_path):
    db_path = make_db(
        tmp_path,
        [
            V(1, title="Менеджер по продажам", salary_from=40000, experience="Без опыта"),
            V(2, title="Старший менеджер", salary_from=60000, experience="Без опыта"),
            V(3, title="Менеджер склада", salary_from=100000, experience="Без опыта"),
            V(4, title="Менеджер по закупкам", salary_from=None, salary_to=90000, experience="Без опыта"),
            V(5, title="Программист", salary_from=150000, experience="Без опыта"),
        ],
        prefs=UserSettings(user_id=USER_ID),
    )
    db = DB(db_path)
    db.set_premium(USER_ID, True)
    db.close()

    async def scenario(client):
        response = await client.get("/api/analytics/salaries?keyword=МЕНЕДЖЕР", headers=auth_header())
        return response.status, await response.json()

    assert run_api(db_path, scenario) == (200, {
        "currency": "RUB",
        "keyword": "МЕНЕДЖЕР",
        "found": 4,
        "with_salary": 3,
        "sufficient": True,
        "median": 60000,
        "average": 66667,
    })


def test_salary_analytics_keyword_below_three_salaries_is_insufficient(tmp_path):
    db_path = make_db(
        tmp_path,
        [
            V(1, title="Поддержка клиентов", salary_from=40000, experience="Без опыта"),
            V(2, title="Поддержка клиентов", salary_from=None, experience="Без опыта"),
            V(3, title="Оператор call-центра", salary_from=50000, experience="Без опыта"),
        ],
        prefs=UserSettings(user_id=USER_ID),
    )
    db = DB(db_path)
    db.set_premium(USER_ID, True)
    db.close()

    async def scenario(client):
        response = await client.get("/api/analytics/salaries?keyword=поддержка", headers=auth_header())
        return response.status, await response.json()

    status, body = run_api(db_path, scenario)
    assert status == 200
    assert body["found"] == 2
    assert body["with_salary"] == 1
    assert body["sufficient"] is False
    assert body["median"] is None and body["average"] is None


def test_salary_analytics_keyword_no_match(tmp_path):
    db_path = make_db(
        tmp_path,
        [V(1, title="Кассир", salary_from=40000, experience="Без опыта")],
        prefs=UserSettings(user_id=USER_ID),
    )
    db = DB(db_path)
    db.set_premium(USER_ID, True)
    db.close()

    async def scenario(client):
        response = await client.get("/api/analytics/salaries?keyword=пилот", headers=auth_header())
        return response.status, await response.json()

    status, body = run_api(db_path, scenario)
    assert status == 200
    assert body["found"] == 0 and body["sufficient"] is False


def test_salary_analytics_keyword_ignores_out_of_scope_vacancies(tmp_path):
    db_path = make_db(
        tmp_path,
        [
            V(1, title="Бариста", salary_from=40000, experience="Без опыта"),
            V(2, title="Бариста", salary_from=41000, experience="Без опыта"),
            V(3, title="Бариста", salary_from=42000, experience="Без опыта"),
            V(4, title="Бариста", salary_from=900000, experience="Без опыта", red_flags=["взыскан"]),
            V(5, title="Бариста", salary_from=900000, experience="От 1 года"),
            V(6, title="Бариста", salary_from=900000, city="Москва", experience="Без опыта"),
        ],
        prefs=UserSettings(user_id=USER_ID),
    )
    db = DB(db_path)
    db.set_premium(USER_ID, True)
    db.deactivate(["superjob:1"])
    db.close()

    async def scenario(client):
        response = await client.get("/api/analytics/salaries?keyword=бариста", headers=auth_header())
        return response.status, await response.json()

    status, body = run_api(db_path, scenario)
    assert status == 200
    assert body["found"] == 2
    assert body["with_salary"] == 2
    assert body["sufficient"] is False


def test_salary_analytics_keyword_is_trimmed_and_capped(tmp_path):
    db_path = make_db(tmp_path, prefs=UserSettings(user_id=USER_ID))
    db = DB(db_path)
    db.set_premium(USER_ID, True)
    db.close()

    async def scenario(client):
        padded = await client.get("/api/analytics/salaries?keyword=%20%20it%20%20", headers=auth_header())
        too_long = await client.get(
            "/api/analytics/salaries?keyword=" + "а" * 61, headers=auth_header()
        )
        return (
            (padded.status, await padded.json()),
            (too_long.status, await too_long.json()),
        )

    (padded_status, padded), (long_status, long_body) = run_api(db_path, scenario)
    assert padded_status == 200 and padded["keyword"] == "it"
    assert long_status == 400 and "keyword" in long_body["error"]


def test_salary_analytics_blank_keyword_returns_sphere_stats(tmp_path):
    db_path = make_db(
        tmp_path,
        [V(1, title="Кассир", salary_from=40000, experience="Без опыта")],
        prefs=UserSettings(user_id=USER_ID),
    )
    db = DB(db_path)
    db.set_premium(USER_ID, True)
    db.close()

    async def scenario(client):
        response = await client.get("/api/analytics/salaries?keyword=%20%20", headers=auth_header())
        return response.status, await response.json()

    status, body = run_api(db_path, scenario)
    assert status == 200
    assert "items" in body and "found" not in body


def test_salary_analytics_keyword_requires_premium(tmp_path):
    db_path = make_db(tmp_path, prefs=UserSettings(user_id=USER_ID))

    async def scenario(client):
        response = await client.get("/api/analytics/salaries?keyword=it", headers=auth_header())
        return response.status, await response.json()

    status, body = run_api(db_path, scenario)
    assert status == 403 and body["error"] == "premium_required"


def profile_improve_request(headers=None, payload=None):
    async def scenario(client):
        response = await client.post("/api/profile/improve", headers=headers or {}, json=payload or {})
        return response.status, await response.json()

    return scenario


def test_profile_improve_returns_rewritten_fields(tmp_path, monkeypatch):
    from jobhunt.web import profile_ai

    seen = {}

    async def fake_ask(prompt):
        seen["prompt"] = prompt
        return '```json\n{"skills": "Excel, 1С", "experience": "Кассир, 2 года"}\n```'

    monkeypatch.setattr(profile_ai, "ask_yandex", fake_ask)
    db_path = make_db(tmp_path, prefs=UserSettings(user_id=USER_ID))
    db = DB(db_path)
    db.save_profile(USER_ID, "excel и 1с", "кассир 2 года", "")
    db.close()
    status, body = run_api(db_path, profile_improve_request(auth_header()))
    assert status == 200
    assert body == {"ok": True, "profile": {"skills": "Excel, 1С", "experience": "Кассир, 2 года"}}
    assert "excel и 1с" in seen["prompt"] and "кассир 2 года" in seen["prompt"]


def test_profile_improve_uses_unsaved_form_fields(tmp_path, monkeypatch):
    from jobhunt.web import profile_ai

    seen = {}

    async def fake_ask(prompt):
        seen["prompt"] = prompt
        return '{"skills": "Excel", "experience": "Стажёр"}'

    monkeypatch.setattr(profile_ai, "ask_yandex", fake_ask)
    db_path = make_db(tmp_path, prefs=UserSettings(user_id=USER_ID))
    db = DB(db_path)
    db.save_profile(USER_ID, "старые навыки", "старый опыт", "")
    db.close()
    status, body = run_api(db_path, profile_improve_request(
        auth_header(), {"skills": "новые навыки", "experience": "новый опыт", "education": "колледж"}
    ))
    assert status == 200
    assert body["profile"]["skills"] == "Excel"
    assert "новые навыки" in seen["prompt"]
    assert "новый опыт" in seen["prompt"]
    assert "старые навыки" not in seen["prompt"]


def test_profile_improve_requires_registration(tmp_path):
    db_path = make_db(tmp_path)
    status, _ = run_api(db_path, profile_improve_request(auth_header()))
    assert status == 404


def test_profile_improve_requires_auth(tmp_path):
    db_path = make_db(tmp_path, prefs=UserSettings(user_id=USER_ID))
    status, _ = run_api(db_path, profile_improve_request())
    assert status == 401


def test_profile_improve_needs_some_text(tmp_path):
    db_path = make_db(tmp_path, prefs=UserSettings(user_id=USER_ID))
    status, _ = run_api(db_path, profile_improve_request(auth_header()))
    assert status == 400


def test_profile_improve_returns_503_when_ai_fails(tmp_path, monkeypatch):
    from jobhunt.web import profile_ai

    async def failing_ask(prompt):
        raise ValueError("YandexGPT HTTP 500")

    monkeypatch.setattr(profile_ai, "ask_yandex", failing_ask)
    db_path = make_db(tmp_path, prefs=UserSettings(user_id=USER_ID))
    db = DB(db_path)
    db.save_profile(USER_ID, "Excel", "", "")
    db.close()
    status, _ = run_api(db_path, profile_improve_request(auth_header()))
    assert status == 503


def test_parse_improved_rejects_non_json_and_wrong_shape():
    from jobhunt.web.profile_ai import parse_improved

    assert parse_improved("просто текст") is None
    assert parse_improved('{"skills": 1, "experience": "x"}') is None
    assert parse_improved('["skills"]') is None
    assert parse_improved('{"skills": " a ", "experience": "b"}') == {"skills": "a", "experience": "b"}


def test_freelance_requires_authorization(tmp_path):
    db_path = make_db(tmp_path, vacancies=[V(1)])

    async def scenario(client):
        response = await client.get("/api/freelance")
        return response.status

    assert run_api(db_path, scenario) == 401


def test_freelance_returns_orders_and_onboarding_state(tmp_path):
    from jobhunt.normalize import Vacancy as Vc

    db_path = make_db(tmp_path, vacancies=[V(1)])
    db = DB(db_path)
    try:
        db.upsert(Vc(key="kwork:41/9", source="kwork", source_id="41/9", title="Сделать бота",
                     salary_from=5000, is_remote=True, url="https://kwork.ru/p/9",
                     published_at="2026-12-19 10:00:00", description="Нужен бот"))
        db.upsert(Vc(key="superjob:50", source="superjob", source_id="50", title="Офисная",
                     salary_from=50000, city="Омск", url="https://example.org/50"))
    finally:
        db.close()

    async def scenario(client):
        response = await client.get(
            "/api/freelance", headers={"Authorization": f"tma {init_data()}"}
        )
        return response.status, await response.json()

    status, body = run_api(db_path, scenario)
    assert status == 200
    assert body["onboarded"] is False
    assert body["categories"] == []
    assert body["count"] == 1  # только фриланс, вакансия superjob не попала
    item = body["items"][0]
    assert item["freelance_category"] == "dev"
    assert item["source"] == "kwork"
    assert set(body["category_labels"]) == {"texts", "design", "dev", "smm", "other"}


def test_freelance_save_categories_and_reread(tmp_path):
    db_path = make_db(tmp_path, vacancies=[])

    async def scenario(client):
        post = await client.post(
            "/api/freelance",
            headers={"Authorization": f"tma {init_data()}"},
            json={"categories": ["dev", "  design ", "bogus", "dev"]},
        )
        post_status, post_body = post.status, await post.json()
        get = await client.get("/api/freelance", headers={"Authorization": f"tma {init_data()}"})
        return post_status, post_body, await get.json()

    post_status, post_body, get_body = run_api(db_path, scenario)
    assert post_status == 200
    assert post_body["categories"] == ["dev", "design"]  # дубликат и мусор отброшены
    assert get_body["onboarded"] is True
    assert get_body["categories"] == ["dev", "design"]


def test_freelance_save_rejects_empty_categories(tmp_path):
    db_path = make_db(tmp_path, vacancies=[])

    async def scenario(client):
        response = await client.post(
            "/api/freelance",
            headers={"Authorization": f"tma {init_data()}"},
            json={"categories": []},
        )
        return response.status, await response.json()

    status, body = run_api(db_path, scenario)
    assert status == 400
    assert "категорию" in body["error"]


def test_freelance_save_requires_json_categories_list(tmp_path):
    db_path = make_db(tmp_path, vacancies=[])

    async def scenario(client):
        response = await client.post(
            "/api/freelance",
            headers={"Authorization": f"tma {init_data()}"},
            json={"categories": "dev"},
        )
        return response.status

    assert run_api(db_path, scenario) == 400
