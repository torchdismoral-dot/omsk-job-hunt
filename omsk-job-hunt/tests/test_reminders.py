import asyncio
from datetime import datetime, timedelta, timezone

from jobhunt.bot.reminders import send_reminders
from jobhunt.db import DB
from jobhunt.normalize import Vacancy


class FakeBot:
    def __init__(self, fail_for=()):
        self.sent = []
        self.fail_for = set(fail_for)

    async def send_message(self, chat_id, text, **kwargs):
        if chat_id in self.fail_for:
            raise RuntimeError("blocked")
        self.sent.append((chat_id, text))


def vacancy(n):
    return Vacancy(
        key=f"superjob:{n}", source="superjob", source_id=str(n), title=f"Вакансия {n}",
        company="ООО Ромашка", salary_from=40000, salary_to=None, currency="RUB",
        city="Омск", district=None, is_remote=False, experience=None,
        url="https://example.com", published_at="2026-12-01T10:00:00+00:00",
        description="", lat=None, lng=None,
    )


def test_due_reminder_sent_once_and_cleared(tmp_path):
    db = DB(tmp_path / "jobhunt.db")
    db.upsert(vacancy(1))
    now = datetime(2026, 12, 9, 12, tzinfo=timezone.utc)
    db.add_application(7, "superjob:1", (now - timedelta(hours=1)).isoformat(timespec="seconds"))
    bot = FakeBot()

    first = asyncio.run(send_reminders(bot, db, now))
    second = asyncio.run(send_reminders(bot, db, now))

    assert first == 1 and second == 0
    assert bot.sent[0][0] == 7
    assert "Вакансия 1" in bot.sent[0][1]


def test_future_reminder_waits(tmp_path):
    db = DB(tmp_path / "jobhunt.db")
    db.upsert(vacancy(1))
    now = datetime(2026, 12, 9, 12, tzinfo=timezone.utc)
    db.add_application(7, "superjob:1", (now + timedelta(days=1)).isoformat(timespec="seconds"))
    bot = FakeBot()

    assert asyncio.run(send_reminders(bot, db, now)) == 0
    assert bot.sent == []


def test_failed_reminder_stays_due_for_retry(tmp_path):
    db = DB(tmp_path / "jobhunt.db")
    db.upsert(vacancy(1))
    now = datetime(2026, 12, 9, 12, tzinfo=timezone.utc)
    db.add_application(7, "superjob:1", (now - timedelta(hours=1)).isoformat(timespec="seconds"))

    assert asyncio.run(send_reminders(FakeBot(fail_for={7}), db, now)) == 0
    assert len(db.due_reminders(now.isoformat(timespec="seconds"))) == 1


def test_closed_application_gets_no_reminder(tmp_path):
    db = DB(tmp_path / "jobhunt.db")
    db.upsert(vacancy(1))
    now = datetime(2026, 12, 9, 12, tzinfo=timezone.utc)
    db.add_application(7, "superjob:1", (now - timedelta(hours=1)).isoformat(timespec="seconds"))
    db.update_application(7, "superjob:1", "closed", None)
    bot = FakeBot()

    assert asyncio.run(send_reminders(bot, db, now)) == 0
