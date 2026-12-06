import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from aiohttp.test_utils import TestClient, TestServer

from jobhunt.config import Settings
from jobhunt.db import DB, UserSettings
from jobhunt.web import premium as platega
from jobhunt.web.server import ApiDeps, create_app
from test_api import TOKEN, auth_header, make_db

CREDS = {"PLATEGA_MERCHANT_ID": "merchant-1", "PLATEGA_SECRET": "secret-1"}
CALLBACK_HEADERS = {"X-MerchantId": "merchant-1", "X-Secret": "secret-1"}


class FakeBot:
    def __init__(self, fail=False):
        self.sent = []
        self.fail = fail

    async def send_message(self, chat_id, text):
        if self.fail:
            raise RuntimeError("chat unavailable")
        self.sent.append((chat_id, text))


def run(db_path, scenario, bot=None, username="omwork_bot"):
    async def go():
        api = ApiDeps(
            bot_token=TOKEN,
            settings=Settings(),
            db_path=db_path,
            bot_username=username,
            bot=bot,
        )
        app = create_app(api=api)
        async with TestClient(TestServer(app)) as client:
            return await scenario(client)

    return asyncio.run(go())


@pytest.fixture
def creds(monkeypatch):
    for key, value in CREDS.items():
        monkeypatch.setenv(key, value)


def fake_platega(monkeypatch, *, status="CONFIRMED", created=("tx-1", "https://pay.platega.io?id=tx-1")):
    calls = {"create": [], "status": []}

    async def create(creds, return_url):
        calls["create"].append(return_url)
        return created

    async def status_of(creds, transaction_id):
        calls["status"].append(transaction_id)
        return status

    monkeypatch.setattr(platega, "create_transaction", create)
    monkeypatch.setattr(platega, "transaction_status", status_of)
    return calls


def test_checkout_requires_init_data(tmp_path, creds):
    db_path = make_db(tmp_path)

    async def scenario(client):
        return (await client.post("/api/premium/checkout", json={})).status

    assert run(db_path, scenario) == 401


def test_checkout_without_credentials_is_503(tmp_path, monkeypatch):
    monkeypatch.delenv("PLATEGA_MERCHANT_ID", raising=False)
    monkeypatch.delenv("PLATEGA_SECRET", raising=False)
    db_path = make_db(tmp_path)

    async def scenario(client):
        response = await client.post("/api/premium/checkout", headers=auth_header(), json={})
        return response.status

    assert run(db_path, scenario) == 503


def test_checkout_returns_payment_link_and_records_pending(tmp_path, creds, monkeypatch):
    calls = fake_platega(monkeypatch)
    db_path = make_db(tmp_path)

    async def scenario(client):
        response = await client.post("/api/premium/checkout", headers=auth_header(), json={})
        return response.status, await response.json()

    status, body = run(db_path, scenario)
    assert status == 200
    assert body == {"ok": True, "url": "https://pay.platega.io?id=tx-1"}
    assert calls["create"] == ["https://t.me/omwork_bot"]
    db = DB(db_path)
    row = db.conn.execute(
        "SELECT user_id, amount, granted_at FROM premium_payments WHERE transaction_id = 'tx-1'"
    ).fetchone()
    db.close()
    assert tuple(row) == (42, platega.PREMIUM_PRICE_RUB, None)


def test_checkout_maps_platega_failure_to_502(tmp_path, creds, monkeypatch):
    async def broken(creds, return_url):
        raise platega.PlategaError("ClientError")

    monkeypatch.setattr(platega, "create_transaction", broken)
    db_path = make_db(tmp_path)

    async def scenario(client):
        return (await client.post("/api/premium/checkout", headers=auth_header(), json={})).status

    assert run(db_path, scenario) == 502


def test_callback_with_wrong_secret_is_forbidden(tmp_path, creds, monkeypatch):
    calls = fake_platega(monkeypatch)
    db_path = make_db(tmp_path)

    async def scenario(client):
        response = await client.post(
            "/api/platega/callback",
            headers={"X-MerchantId": "merchant-1", "X-Secret": "wrong"},
            json={"id": "tx-1"},
        )
        return response.status

    assert run(db_path, scenario) == 403
    assert calls["status"] == []


def test_callback_grants_thirty_days_once_and_notifies(tmp_path, creds, monkeypatch):
    fake_platega(monkeypatch)
    db_path = make_db(tmp_path)
    db = DB(db_path)
    db.create_premium_payment("tx-1", 42, platega.PREMIUM_PRICE_RUB)
    db.close()
    bot = FakeBot()

    async def scenario(client):
        first = await client.post("/api/platega/callback", headers=CALLBACK_HEADERS, json={"id": "tx-1"})
        second = await client.post("/api/platega/callback", headers=CALLBACK_HEADERS, json={"id": "tx-1"})
        return await first.json(), await second.json()

    first, second = run(db_path, scenario, bot=bot)
    assert first == {"ok": True, "granted": True}
    assert second == {"ok": True, "granted": False}
    assert len(bot.sent) == 1
    db = DB(db_path)
    until = db.active_premium_until(42)
    db.close()
    expected = datetime.now(timezone.utc) + timedelta(days=platega.PREMIUM_DAYS)
    assert abs((until - expected).total_seconds()) < 60


def test_callback_ignores_unconfirmed_status(tmp_path, creds, monkeypatch):
    fake_platega(monkeypatch, status="CANCELED")
    db_path = make_db(tmp_path)
    db = DB(db_path)
    db.create_premium_payment("tx-1", 42, platega.PREMIUM_PRICE_RUB)
    db.close()

    async def scenario(client):
        response = await client.post("/api/platega/callback", headers=CALLBACK_HEADERS, json={"id": "tx-1"})
        return await response.json()

    assert run(db_path, scenario) == {"ok": True, "granted": False}
    db = DB(db_path)
    assert db.active_premium_until(42) is None
    db.close()


def test_callback_for_unknown_transaction_grants_nothing(tmp_path, creds, monkeypatch):
    fake_platega(monkeypatch)
    db_path = make_db(tmp_path)

    async def scenario(client):
        response = await client.post("/api/platega/callback", headers=CALLBACK_HEADERS, json={"id": "ghost"})
        return await response.json()

    assert run(db_path, scenario) == {"ok": True, "granted": False}


def test_delivery_failure_does_not_block_grant(tmp_path, creds, monkeypatch):
    fake_platega(monkeypatch)
    db_path = make_db(tmp_path)
    db = DB(db_path)
    db.create_premium_payment("tx-1", 42, platega.PREMIUM_PRICE_RUB)
    db.close()

    async def scenario(client):
        response = await client.post("/api/platega/callback", headers=CALLBACK_HEADERS, json={"id": "tx-1"})
        return response.status

    assert run(db_path, scenario, bot=FakeBot(fail=True)) == 200
    db = DB(db_path)
    assert db.active_premium_until(42) is not None
    db.close()


def test_grant_extends_from_current_expiry(tmp_path):
    db_path = make_db(tmp_path)
    db = DB(db_path)
    now = datetime(2026, 12, 1, tzinfo=timezone.utc)
    db.create_premium_payment("tx-a", 7, 100)
    db.conn.execute(
        "INSERT INTO users (user_id, premium_until, created_at) VALUES (7, ?, ?)",
        ((now + timedelta(days=10)).isoformat(timespec="seconds"), "2026-01-01T00:00:00+00:00"),
    )
    db.conn.commit()
    user_id, until = db.grant_premium_payment("tx-a", 30, now=now)
    db.close()
    assert user_id == 7
    assert until == now + timedelta(days=40)


def test_callback_authorization_is_exact():
    creds = platega.PlategaCredentials("merchant-1", "secret-1")
    assert platega.callback_authorized(creds, CALLBACK_HEADERS)
    assert not platega.callback_authorized(creds, {"X-MerchantId": "merchant-1"})
    assert not platega.callback_authorized(creds, {"X-MerchantId": "x", "X-Secret": "secret-1"})
