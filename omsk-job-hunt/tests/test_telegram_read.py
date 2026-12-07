import asyncio
import codecs
import csv
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from types import ModuleType, SimpleNamespace

import pytest

from scripts import telegram_read


@dataclass
class Channel:
    id: int
    username: str | None = None
    megagroup: bool = False
    broadcast: bool = True
    min: bool = False
    usernames: tuple = ()


@dataclass
class PeerChannel:
    channel_id: int


@dataclass
class GetFullChannelRequest:
    channel: Channel


class RPCError(Exception):
    pass


class ChannelPrivateError(RPCError):
    pass


class FloodError(RPCError):
    pass


class FloodWaitError(FloodError):
    seconds = 43


class FakeClient:
    def __init__(self):
        self.session = SimpleNamespace(save_entities=True)
        self.entities = {}
        self.linked = {}
        self.messages = {}
        self.calls = []

    def factory(self, *args, **kwargs):
        self.calls.append(("client", args, kwargs))
        return self

    async def start(self):
        self.calls.append("start")
        assert self.session.save_entities is False

    async def disconnect(self):
        self.calls.append("disconnect")

    async def get_entity(self, handle):
        self.calls.append(("resolve", handle))
        value = self.entities[handle]
        if isinstance(value, Exception):
            raise value
        return value

    async def __call__(self, request):
        assert isinstance(request, GetFullChannelRequest)
        self.calls.append(("full", request.channel.id))
        discussion = self.linked[request.channel.id]
        return SimpleNamespace(full_chat=SimpleNamespace(linked_chat_id=discussion.id), chats=[discussion])

    async def iter_messages(self, channel, *, limit, reply_to=None):
        self.calls.append(("read", channel.id, limit, reply_to))
        for value in self.messages.get((channel.id, reply_to), [])[:limit]:
            if isinstance(value, Exception):
                raise value
            yield value


@pytest.fixture
def offline(monkeypatch, tmp_path):
    client = FakeClient()
    module = ModuleType("telethon")
    module.TelegramClient = client.factory
    module.types = SimpleNamespace(Channel=Channel, PeerChannel=PeerChannel)
    module.functions = SimpleNamespace(channels=SimpleNamespace(GetFullChannelRequest=GetFullChannelRequest))
    module.errors = SimpleNamespace(RPCError=RPCError, FloodError=FloodError)
    monkeypatch.setitem(sys.modules, "telethon", module)
    monkeypatch.setenv("TELEGRAM_API_ID", "123")
    monkeypatch.setenv("TELEGRAM_API_HASH", "test-hash")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "appdata"))
    return client


def message(peer, msg_id, text):
    return SimpleNamespace(
        peer_id=PeerChannel(peer), id=msg_id, message=text,
        sender=SimpleNamespace(first_name="Анна", last_name="Иванова", phone="123456789"),
        date=datetime(2026, 12, 4, 17, tzinfo=timezone(timedelta(hours=6))),
    )


def test_history_comments_order_limit_and_russian_match(offline, tmp_path, capsys):
    offline.entities = {
        "@jobs": Channel(11, "Jobs"),
        "@omsk": Channel(22, "omsk", megagroup=True, broadcast=False),
    }
    offline.linked[11] = Channel(33, "Discussion", megagroup=True, broadcast=False)
    offline.messages = {
        (11, None): [message(11, 42, "Не ищу\n  РАБОТУ"), message(11, 43, "past limit")],
        (11, 12): [message(33, 99, "Нужна ПОДРАБОТКА: смены\tДНЁМ")],
        (11, 13): [message(11, 101, "wrong discussion peer")],
        (22, None): [message(22, 55, "Обычное сообщение")],
    }
    assert telegram_read.main([
        "--chat", "@Jobs", "--comments", "https://t.me/Jobs/12", "--chat", "@omsk",
        "--comments", "https://t.me/jobs/13",
        "--phrase", "ищу работу", "--phrase", "смены  днем", "--limit", "1",
    ]) == 0
    assert offline.calls == [
        ("client", (str(tmp_path / "appdata" / "omwork" / "telegram-read" / "reader.session"),
                    123, "test-hash"), {"flood_sleep_threshold": 0, "receive_updates": False}),
        "start", ("resolve", "@jobs"), ("read", 11, 1, None),
        ("resolve", "@jobs"), ("full", 11), ("read", 11, 1, 12),
        ("resolve", "@omsk"), ("read", 22, 1, None),
        ("resolve", "@jobs"), ("full", 11), ("read", 11, 1, 13), "disconnect",
    ]
    out, err = capsys.readouterr()
    assert not err
    assert "https://t.me/jobs/42" in out
    assert "https://t.me/jobs/12?comment=99" in out
    assert "https://t.me/omsk/55" in out
    assert out.count("HOT LEAD") == 2
    assert "2026-12-04T11:00:00+00:00 | Анна Иванова" in out
    assert all(value not in out for value in ("past limit", "wrong discussion peer", "123456789"))


def test_nonpublic_and_inaccessible_sources(offline, capsys):
    offline.entities = {
        "@private": Channel(1), "@person": SimpleNamespace(id=2, username="person"),
        "@denied": ChannelPrivateError("do not print RPC payload"), "@public": Channel(3, "public"),
    }
    offline.linked[3] = Channel(4, megagroup=True, broadcast=False)
    assert telegram_read.main([
        "--chat", "@private", "--chat", "@person", "--comments", "https://t.me/public/5",
        "--chat", "@denied", "--chat", "@public",
    ]) == 1
    assert [call for call in offline.calls if call[0] == "read"] == [("read", 3, 100, None)]
    out, err = capsys.readouterr()
    assert not out
    assert "@person" in err and "not a public supergroup" in err and "ChannelPrivateError" in err
    assert "do not print RPC payload" not in err


def test_flood_wait_stops_all_sources(offline, capsys):
    offline.entities["@jobs"] = Channel(11, "Jobs")
    offline.messages[11, None] = [FloodWaitError()]
    assert telegram_read.main(["--chat", "@jobs", "--chat", "@later"]) == 1
    assert ("resolve", "@later") not in offline.calls
    assert offline.calls[-1] == "disconnect"
    assert "Wait 43 seconds" in capsys.readouterr().err


def test_csv_bom_formula_escape_and_no_overwrite(offline, tmp_path, capsys):
    offline.entities["@jobs"] = Channel(11, "Jobs")
    msg = message(11, 42, '  ="Опасно, кавычки"\nновая строка')
    msg.sender.first_name = "+Анна"
    offline.messages[11, None] = [msg]
    path = tmp_path / "found.csv"
    args = ["--chat", "@jobs", "--csv", str(path)]
    assert telegram_read.main(args) == 0
    original = path.read_bytes()
    assert original.startswith(codecs.BOM_UTF8)
    with path.open(encoding="utf-8-sig", newline="") as file:
        fields, row = list(csv.reader(file))
    assert fields == list(telegram_read.FIELDS)
    assert row == ["'@jobs", "https://t.me/jobs/42", "'+Анна Иванова", "2026-12-04T11:00:00+00:00",
                   "", "'" + msg.message]
    assert not capsys.readouterr().out
    offline.calls.clear()
    assert telegram_read.main(args) == 1
    assert path.read_bytes() == original
    assert not offline.calls


@pytest.mark.parametrize("args", [
    [], ["--chat", "-100123"], ["--chat", "+invite"], ["--comments", "https://t.me/+invite"],
    ["--comments", "https://t.me/c/123/5"], ["--comments", "https://t.me/jobs/0"],
    ["--comments", "https://t.me/jobs/12?comment=33"], ["--chat", "@jobs", "--limit", "0"],
    ["--chat", "@jobs", "--limit", "1001"], ["--chat", "@jobs", "--phrase", " \t"],
])
def test_rejects_bad_args_before_client(offline, args):
    with pytest.raises(SystemExit) as exc:
        telegram_read.main(args)
    assert exc.value.code == 2
    assert not offline.calls


def test_xdg_session_and_repo_rejection(offline, monkeypatch, tmp_path):
    monkeypatch.delenv("LOCALAPPDATA")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    assert telegram_read.session_path() == tmp_path / "omwork" / "telegram-read" / "reader.session"
    monkeypatch.setenv("XDG_STATE_HOME", str(telegram_read.PROJECT_ROOT))
    with pytest.raises(ValueError, match="outside the repository"):
        telegram_read.session_path()


def test_credentials_are_required_before_client(offline, monkeypatch, capsys):
    monkeypatch.delenv("TELEGRAM_API_HASH")
    assert telegram_read.main(["--chat", "@jobs"]) == 1
    assert "TELEGRAM_API_HASH" in capsys.readouterr().err
    assert not offline.calls



class StopWatch(Exception):
    pass


def watch_args(*extra):
    return telegram_read.parse_args(["--chat", "@jobs", "--phrase", "ищу работу", "--watch", *extra])


def test_watch_alerts_only_new_hot_leads_after_first_pass(offline, monkeypatch):
    offline.entities["@jobs"] = Channel(11, "Jobs")
    offline.messages[11, None] = [message(11, 42, "ищу работу удаленка")]
    sent, polls = [], []

    async def fake_sleep(seconds):
        polls.append(seconds)
        if len(polls) == 1:
            offline.messages[11, None][:0] = [message(11, 44, "Ищу РАБОТУ срочно"), message(11, 43, "обычный пост")]
        else:
            raise StopWatch

    monkeypatch.setenv("BOT_TOKEN", "t")
    monkeypatch.setenv("ADMIN_ID", "1318155081")
    with pytest.raises(StopWatch):
        asyncio.run(telegram_read.watch(watch_args("--interval", "20"), telegram_read.session_path(),
                                        123, "test-hash", sent.append, sleep=fake_sleep))
    assert polls == [20, 20]
    assert [row[1] for row in sent] == ["https://t.me/jobs/44"]
    assert telegram_read.alert_text(sent[0]).startswith("HOT LEAD\nhttps://t.me/jobs/44")
    assert offline.calls.count(("read", 11, 100, None)) == 2
    assert offline.calls[-1] == "disconnect"


def test_watch_survives_bot_failure_without_leaking_error(offline, monkeypatch, capsys):
    offline.entities["@jobs"] = Channel(11, "Jobs")
    offline.messages[11, None] = [message(11, 42, "ищу работу")]
    polls = []

    async def fake_sleep(seconds):
        polls.append(seconds)
        if len(polls) == 1:
            offline.messages[11, None][:0] = [message(11, 43, "ищу работу снова")]
        else:
            raise StopWatch

    def broken(row):
        raise OSError("token=secret")

    monkeypatch.setenv("BOT_TOKEN", "t")
    monkeypatch.setenv("ADMIN_ID", "1318155081")
    with pytest.raises(StopWatch):
        asyncio.run(telegram_read.watch(watch_args(), telegram_read.session_path(), 123, "h", broken,
                                        sleep=fake_sleep))
    err = capsys.readouterr().err
    assert "OSError" in err and "secret" not in err


def test_watch_stops_on_flood_wait(offline, monkeypatch, capsys):
    offline.entities["@jobs"] = Channel(11, "Jobs")
    offline.messages[11, None] = [FloodWaitError()]

    async def no_sleep(seconds):
        raise AssertionError("must not sleep after a flood wait")

    assert asyncio.run(telegram_read.watch(watch_args(), telegram_read.session_path(), 123, "h",
                                           lambda row: None, sleep=no_sleep)) == 1
    assert offline.calls[-1] == "disconnect"
    assert "Wait 43 seconds" in capsys.readouterr().err


@pytest.mark.parametrize("args", [
    ["--chat", "@jobs", "--watch"],
    ["--chat", "@jobs", "--phrase", "ищу", "--watch", "--csv", "x.csv"],
    ["--chat", "@jobs", "--phrase", "ищу", "--interval", "5"],
    ["--chat", "@jobs", "--phrase", "ищу", "--watch", "--interval", "3601"],
])
def test_watch_argument_rules(args):
    with pytest.raises(SystemExit) as exc:
        telegram_read.parse_args(args)
    assert exc.value.code == 2


def test_notifier_requires_bot_settings(monkeypatch):
    monkeypatch.delenv("BOT_TOKEN", raising=False)
    monkeypatch.delenv("ADMIN_ID", raising=False)
    with pytest.raises(ValueError, match="BOT_TOKEN"):
        telegram_read.bot_notifier()
