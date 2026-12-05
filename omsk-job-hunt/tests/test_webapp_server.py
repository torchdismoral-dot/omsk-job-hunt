import asyncio
import json
import pathlib
import socket

import pytest
from aiohttp import ClientSession
from aiohttp.test_utils import TestClient, TestServer

from jobhunt.bot.keyboards import SALARY_CHOICES
from jobhunt.bot.prefs import LOCATIONS, STOP_GROUPS
from jobhunt.config import Settings, WebAppConfig
from jobhunt.filters import SPHERES
from jobhunt.web.server import (
    create_app,
    resolve_port,
    start,
    start_webapp,
    stop_webapp,
)

STATIC = pathlib.Path(__file__).resolve().parents[1] / "src" / "jobhunt" / "web" / "static"


def run(scenario):
    """pytest-asyncio в проекте нет: сценарии гоняем через asyncio.run, как в test_bot.py."""
    return asyncio.run(scenario())


def fetch(path, static_dir=None, allow_redirects=False):
    """(status, headers, bytes) по одному запросу к тестовому серверу."""

    async def scenario():
        app = create_app(static_dir=static_dir)
        async with TestClient(TestServer(app)) as client:
            response = await client.get(path, allow_redirects=allow_redirects)
            return response.status, dict(response.headers), await response.read()

    return run(scenario)


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@pytest.fixture(autouse=True)
def clean_port_env(monkeypatch):
    """resolve_port читает окружение: тесты не должны зависеть от PORT хоста."""
    monkeypatch.delenv("WEBAPP_PORT", raising=False)
    monkeypatch.delenv("PORT", raising=False)


def test_healthz_answers_without_database():
    status, _, body = fetch("/healthz")
    assert status == 200
    assert json.loads(body) == {"ok": True}


def test_index_serves_page_with_telegram_sdk():
    status, headers, body = fetch("/miniapp/")
    text = body.decode("utf-8")
    assert status == 200
    assert "text/html" in headers["Content-Type"]
    assert "telegram-web-app.js" in text
    assert "app.js" in text
    assert "styles.css" in text


def test_path_without_slash_redirects_to_index():
    status, headers, _ = fetch("/miniapp")
    assert status == 301
    assert headers["Location"] == "/miniapp/"


@pytest.mark.parametrize(
    "name, content_type",
    (("app.js", "javascript"), ("styles.css", "css")),
)
def test_static_assets_served(name, content_type):
    status, headers, body = fetch(f"/miniapp/{name}")
    assert status == 200
    assert content_type in headers["Content-Type"]
    assert body


def test_unknown_asset_is_not_found():
    assert fetch("/miniapp/secret.txt")[0] == 404


def test_file_outside_whitelist_is_not_served(tmp_path):
    """Белый список важнее содержимого каталога: рядом со статикой может лечь что угодно."""
    (tmp_path / "index.html").write_text("<html>ok</html>", encoding="utf-8")
    (tmp_path / "secrets.env").write_text("BOT_TOKEN=123", encoding="utf-8")
    status, _, body = fetch("/miniapp/secrets.env", static_dir=tmp_path)
    assert status == 404
    assert b"BOT_TOKEN" not in body


def test_traversal_is_rejected():
    status, _, body = fetch("/miniapp/..%2Fconfig.yaml")
    assert status in (400, 404)
    assert b"superjob" not in body


def test_meta_lists_every_sphere_and_stop_group():
    status, _, body = fetch("/miniapp/meta.json")
    assert status == 200
    meta = json.loads(body)
    assert {item["key"] for item in meta["spheres"]} == set(SPHERES)
    assert {item["key"] for item in meta["stop_groups"]} == set(STOP_GROUPS)
    assert {item["key"] for item in meta["locations"]} == set(LOCATIONS)
    assert meta["spheres"][0]["label"] == SPHERES[meta["spheres"][0]["key"]][0]


def test_meta_does_not_leak_regex_patterns():
    _, _, body = fetch("/miniapp/meta.json")
    text = body.decode("utf-8")
    for _, pattern in SPHERES.values():
        assert pattern.pattern not in text


def test_meta_labels_are_readable_utf8():
    """Подписи отдаются кириллицей, а не \\u041e\\u043c: их видно в отладке шторки."""
    _, _, body = fetch("/miniapp/meta.json")
    text = body.decode("utf-8")
    assert "Омск" in text
    assert "\\u041e" not in text


def test_meta_salary_bounds_are_usable():
    _, _, body = fetch("/miniapp/meta.json")
    salary = json.loads(body)["salary"]
    assert salary["min"] < salary["default"] < salary["max"]
    assert salary["step"] > 0
    assert salary["choices"] == list(SALARY_CHOICES)
    assert all(salary["min"] <= value <= salary["max"] for value in salary["choices"])


def test_security_headers_on_every_response():
    for path in ("/healthz", "/miniapp/", "/miniapp/meta.json", "/miniapp/app.js"):
        _, headers, _ = fetch(path)
        assert headers["X-Content-Type-Options"] == "nosniff"
        assert headers["Cache-Control"] == "no-store"
        script_sources = next(
            directive.split()[1:]
            for directive in headers["Content-Security-Policy"].split(";")
            if directive.strip().startswith("script-src ")
        )
        assert {"https://telegram.org", "https://cdn.jsdelivr.net"} <= set(script_sources)


def test_shipped_static_files_exist():
    for name in ("index.html", "app.js", "styles.css"):
        assert (STATIC / name).is_file(), f"нет {name}: образ уедет без шторки"


def test_resolve_port_prefers_webapp_port():
    assert resolve_port(8080, {"WEBAPP_PORT": "9090", "PORT": "80"}) == 9090


def test_resolve_port_falls_back_to_platform_port():
    assert resolve_port(8080, {"PORT": "80"}) == 80


def test_resolve_port_falls_back_to_config():
    assert resolve_port(8080, {}) == 8080


def test_resolve_port_ignores_garbage():
    assert resolve_port(8080, {"WEBAPP_PORT": "abc"}) == 8080
    assert resolve_port(None, {"PORT": "0"}) == 80
    assert resolve_port(99999, {}) == 80


def test_disabled_webapp_starts_nothing():
    settings = Settings(webapp=WebAppConfig(enabled=False))
    assert run(lambda: start_webapp(settings)) is None


def test_stop_webapp_accepts_none():
    assert run(lambda: stop_webapp(None)) is None


def test_busy_port_does_not_break_startup(monkeypatch):
    """Занятый порт — обычная история на Amvera: бот обязан продолжить polling."""

    async def failing(port, host="0.0.0.0", app=None):
        raise OSError(98, "Address already in use")

    monkeypatch.setattr("jobhunt.web.server.start", failing)
    settings = Settings(webapp=WebAppConfig(port=80))
    assert run(lambda: start_webapp(settings)) is None


def test_start_webapp_serves_healthz_over_http():
    async def scenario():
        port = free_port()
        runner = await start_webapp(Settings(webapp=WebAppConfig(port=port)))
        try:
            assert runner is not None
            async with ClientSession() as session:
                async with session.get(f"http://127.0.0.1:{port}/healthz") as response:
                    assert response.status == 200
                    assert await response.json() == {"ok": True}
                async with session.get(f"http://127.0.0.1:{port}/miniapp/") as page:
                    assert page.status == 200
        finally:
            await stop_webapp(runner)

    run(scenario)


def test_start_accepts_custom_application(tmp_path):
    """create_app можно собрать на своём каталоге — так тестируется разметка."""
    (tmp_path / "index.html").write_text("<html>привет</html>", encoding="utf-8")

    async def scenario():
        runner = await start(0, app=create_app(static_dir=tmp_path))
        try:
            port = runner.addresses[0][1]
            async with ClientSession() as session:
                async with session.get(f"http://127.0.0.1:{port}/miniapp/") as response:
                    assert "привет" in await response.text()
        finally:
            await stop_webapp(runner)

    run(scenario)
