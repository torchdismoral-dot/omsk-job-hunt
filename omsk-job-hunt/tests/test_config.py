import logging
import pathlib

import pytest

from jobhunt.config import Settings, load_config, normalize_api_base, parse_seconds

REPO_CONFIG = pathlib.Path(__file__).resolve().parents[1] / "config.yaml"

HH_SECTION = """
hh:
  enabled: false
  area_omsk: 68
  area_remote: 0
  max_pages_remote: 4
  delay_ms: 200
  search_period_days: 1
"""

WEBAPP_SECTION = """
webapp:
  enabled: false
  port: 8080
  path: miniapp
  url: "https://example.org/miniapp/"
"""


@pytest.fixture(autouse=True)
def clean_webapp_env(monkeypatch):
    """WEBAPP_URL/WEBAPP_ENABLED и тюнинг polling перекрывают файл: тесты не зависят от окружения хоста."""
    monkeypatch.delenv("WEBAPP_URL", raising=False)
    monkeypatch.delenv("WEBAPP_ENABLED", raising=False)
    monkeypatch.delenv("TELEGRAM_PROXY", raising=False)
    monkeypatch.delenv("TELEGRAM_POLLING_TIMEOUT", raising=False)
    monkeypatch.delenv("TELEGRAM_POLL_DELAY", raising=False)


def write_config(tmp_path, text):
    path = tmp_path / "config.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def test_telegram_web_defaults_disabled(tmp_path):
    sources = load_config(write_config(tmp_path, "# пусто")).sources
    assert sources.telegram_web_enabled is False
    assert sources.telegram_channels == ()
    assert sources.telegram_limit == 30


def test_telegram_web_section_parses_channels(tmp_path):
    settings = load_config(write_config(
        tmp_path,
        'telegram_web:\n  enabled: true\n  channels: ["@Omsk_Vakansii", rabota_omsk]\n  limit: 12\n',
    ))
    assert settings.sources.telegram_web_enabled is True
    assert settings.sources.telegram_channels == ("Omsk_Vakansii", "rabota_omsk")
    assert settings.sources.telegram_limit == 12


def test_hh_defaults_without_section(tmp_path, monkeypatch):
    monkeypatch.delenv("HH_PROXY", raising=False)
    settings = load_config(write_config(tmp_path, "# пусто"))
    assert settings.sources.hh_enabled is True
    assert settings.sources.hh_area_omsk == 68
    assert settings.sources.hh_area_remote == 113
    assert settings.sources.hh_max_pages_omsk == 15
    assert settings.sources.hh_max_pages_remote == 12
    assert settings.sources.hh_delay_ms == 1500


def test_hh_section_overrides_defaults(tmp_path):
    settings = load_config(write_config(tmp_path, HH_SECTION))
    assert settings.sources.hh_enabled is False
    assert settings.sources.hh_area_remote == 0
    assert settings.sources.hh_max_pages_remote == 4
    assert settings.sources.hh_delay_ms == 200
    assert settings.sources.hh_search_period_days == 1


def test_hh_proxy_comes_from_env(tmp_path, monkeypatch):
    monkeypatch.setenv("HH_PROXY", "http://user:pass@host:8080")
    settings = load_config(write_config(tmp_path, "#"))
    assert settings.hh_proxy == "http://user:pass@host:8080"


def test_hh_proxy_none_when_env_empty(tmp_path, monkeypatch):
    monkeypatch.setenv("HH_PROXY", "")
    settings = load_config(write_config(tmp_path, "#"))
    assert settings.hh_proxy is None


def test_hh_proxy_env_name_is_configurable(tmp_path, monkeypatch):
    monkeypatch.delenv("HH_PROXY", raising=False)
    monkeypatch.setenv("MY_PROXY", "http://host:3128")
    path = write_config(tmp_path, "hh:\n  proxy_env: MY_PROXY\n")
    assert load_config(path).hh_proxy == "http://host:3128"


def test_shipped_config_enables_hh():
    settings = load_config(REPO_CONFIG)
    assert settings.sources.hh_enabled is True
    assert settings.sources.hh_base_url == "https://hh.ru"
    assert settings.sources.hh_area_remote == 113


def test_webapp_defaults_without_section(tmp_path):
    settings = load_config(write_config(tmp_path, "# пусто"))
    assert settings.webapp.enabled is True
    assert settings.webapp.port == 80
    assert settings.webapp.path == "/miniapp/"
    assert settings.webapp.url is None


def test_webapp_section_overrides_defaults(tmp_path):
    settings = load_config(write_config(tmp_path, WEBAPP_SECTION))
    assert settings.webapp.enabled is False
    assert settings.webapp.port == 8080
    assert settings.webapp.url == "https://example.org/miniapp/"


def test_webapp_path_is_normalized(tmp_path):
    # Без слэшей относительные ссылки статики (app.js, meta.json) ломаются.
    assert load_config(write_config(tmp_path, WEBAPP_SECTION)).webapp.path == "/miniapp/"
    assert load_config(write_config(tmp_path, "webapp:\n  path: /app/\n")).webapp.path == "/app/"


def test_webapp_url_from_env_wins(tmp_path, monkeypatch):
    monkeypatch.setenv("WEBAPP_URL", "https://omwork.amvera.io/miniapp/")
    settings = load_config(write_config(tmp_path, WEBAPP_SECTION))
    assert settings.webapp.url == "https://omwork.amvera.io/miniapp/"


def test_webapp_enabled_env_off_wins_over_yaml(tmp_path, monkeypatch):
    monkeypatch.setenv("WEBAPP_ENABLED", "0")
    assert load_config(write_config(tmp_path, "webapp:\n  enabled: true\n")).webapp.enabled is False


def test_webapp_enabled_env_on_wins_over_yaml(tmp_path, monkeypatch):
    monkeypatch.setenv("WEBAPP_ENABLED", "true")
    assert load_config(write_config(tmp_path, WEBAPP_SECTION)).webapp.enabled is True


def test_webapp_enabled_env_garbage_ignored(tmp_path, monkeypatch):
    monkeypatch.setenv("WEBAPP_ENABLED", "может быть")
    assert load_config(write_config(tmp_path, "webapp:\n  enabled: false\n")).webapp.enabled is False


def test_webapp_url_empty_in_yaml_stays_none(tmp_path):
    settings = load_config(write_config(tmp_path, 'webapp:\n  url: ""\n'))
    assert settings.webapp.url is None


def test_webapp_bad_port_falls_back(tmp_path):
    assert load_config(write_config(tmp_path, "webapp:\n  port: abc\n")).webapp.port == 80
    assert load_config(write_config(tmp_path, "webapp:\n  port: 99999\n")).webapp.port == 80


def test_shipped_config_enables_webapp():
    settings = load_config(REPO_CONFIG)
    assert settings.webapp.enabled is True
    assert settings.webapp.port == 80
    assert settings.webapp.path == "/miniapp/"


# --- TELEGRAM_PROXY (M13): база Bot API через reverse-proxy -------------------


def test_normalize_api_base_keeps_https_and_strips_slash():
    assert normalize_api_base(" https://worker.example/dev/ ") == "https://worker.example/dev"


def test_normalize_api_base_rejects_empty_and_junk():
    for raw in ("", None, "   ", "worker.example", "https://", "ftp://worker.example"):
        assert normalize_api_base(raw) is None, raw


def test_normalize_api_base_warns_on_junk(caplog):
    with caplog.at_level(logging.WARNING, logger="jobhunt.config"):
        assert normalize_api_base("ftp://worker.example") is None
    assert "TELEGRAM_PROXY" in caplog.text


def test_telegram_proxy_property_reads_env(monkeypatch):
    monkeypatch.setenv("TELEGRAM_PROXY", "https://worker.example/")
    assert Settings().telegram_proxy == "https://worker.example"


# --- polling через reverse-proxy (M13): timeout=0 + пауза --------------------

BOT_POLL_SECTION = """
bot:
  polling_timeout: 0
  poll_delay: 2.5
"""


def test_polling_defaults_are_long_poll(tmp_path):
    settings = load_config(write_config(tmp_path, "# пусто"))
    assert settings.polling_timeout == 30
    assert settings.poll_delay == 0.0


def test_polling_from_yaml(tmp_path):
    settings = load_config(write_config(tmp_path, BOT_POLL_SECTION))
    assert settings.polling_timeout == 0
    assert settings.poll_delay == 2.5


def test_polling_env_overrides_yaml(tmp_path, monkeypatch):
    monkeypatch.setenv("TELEGRAM_POLLING_TIMEOUT", "0")
    monkeypatch.setenv("TELEGRAM_POLL_DELAY", "1.5")
    settings = load_config(write_config(tmp_path, BOT_POLL_SECTION))
    assert settings.polling_timeout == 0
    assert settings.poll_delay == 1.5


def test_parse_seconds_rejects_garbage_and_negatives():
    assert parse_seconds("2.5", 30) == 2.5
    assert parse_seconds("0", 30) == 0
    assert parse_seconds("abc", 30) == 30
    assert parse_seconds(None, 30) == 30
    assert parse_seconds("-5", 30) == 30
