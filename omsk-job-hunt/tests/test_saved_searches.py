import asyncio
import json
from datetime import datetime, timedelta, timezone

from jobhunt.bot.saved_searches import (
    matching_vacancies,
    push_text,
    saved_searches_job,
    search_from_prefs,
    search_prefs,
    send_saved_pushes,
)
from jobhunt.db import DB, UserSettings
from jobhunt.normalize import Vacancy


def V(n: int, **kw):
    base = dict(
        key=f"superjob:{n}",
        source="superjob",
        source_id=str(n),
        title=f"Вакансия {n}",
        company="ООО",
        salary_from=50000,
        currency="RUB",
        city="Омск",
        url=f"https://example.org/{n}",
        published_at=f"2026-11-{n:02d}",
    )
    base.update(kw)
    return Vacancy(**base)


class FakeBot:
    def __init__(self, fail_for=()):
        self.messages = []
        self.fail_for = set(fail_for)

    async def send_message(self, chat_id, text, **kw):
        if chat_id in self.fail_for:
            raise RuntimeError("chat unavailable")
        self.messages.append((chat_id, text))


def seed(db_path, vacancies, first_seen: str):
    db = DB(db_path)
    for vacancy in vacancies:
        db.upsert(vacancy)
    db.conn.execute("UPDATE vacancies SET first_seen_at = ?", (first_seen,))
    db.conn.commit()
    db.close()


def iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds")


def make_search(db_path, user_id, name, filters, last_run_at=None):
    db = DB(db_path)
    search_id = db.add_saved_search(user_id, name, json.dumps(filters, ensure_ascii=False))
    if last_run_at is not None:
        db.mark_saved_search_run(search_id, last_run_at)
    db.close()
    return search_id


def test_search_round_trip_keeps_all_filter_fields():
    prefs = UserSettings(
        user_id=1,
        city="Омск",
        remote=True,
        job_types=("it", "support"),
        stop_words=("продаж",),
        min_salary=60000,
    )
    filters = search_from_prefs(prefs)
    restored = search_prefs(1, filters)

    assert filters == {
        "location": "all",
        "spheres": ["it", "support"],
        "stop_words": ["продаж"],
        "min_salary": 60000,
    }
    assert (restored.city, restored.remote) == ("Омск", True)
    assert restored.job_types == ("it", "support")
    assert restored.stop_words == ("продаж",)
    assert restored.min_salary == 60000


def test_location_remote_only_has_no_city():
    restored = search_prefs(1, {"location": "remote"})
    assert restored.city is None and restored.remote is True


def test_matching_respects_stop_words_and_spheres(tmp_path):
    db_path = str(tmp_path / "jobhunt.db")
    now = datetime.now(timezone.utc)
    seed(
        db_path,
        [
            V(1, title="Python разработчик", description="backend"),
            V(2, title="Менеджер по продажам", description="продажи"),
            V(3, title="Бухгалтер", description="учёт"),
        ],
        first_seen=iso(now),
    )
    db = DB(db_path)
    filters = {"location": "all", "spheres": ["it"], "stop_words": ["продаж"], "min_salary": 0}
    found = matching_vacancies(db, 1, filters, since=iso(now - timedelta(hours=1)))
    db.close()
    assert [vacancy.title for vacancy in found] == ["Python разработчик"]


def test_first_run_looks_back_one_day_only(tmp_path):
    db_path = str(tmp_path / "jobhunt.db")
    now = datetime.now(timezone.utc)
    seed(db_path, [V(1, title="Свежая")], first_seen=iso(now - timedelta(hours=2)))
    db = DB(db_path)
    db.conn.execute("UPDATE vacancies SET first_seen_at = ? WHERE key = 'superjob:1'", (iso(now - timedelta(days=3)),))
    db.conn.commit()
    db.upsert(V(2, title="Новая"))
    db.conn.execute("UPDATE vacancies SET first_seen_at = ? WHERE key = 'superjob:2'", (iso(now),))
    db.conn.commit()
    found = matching_vacancies(db, 1, {"location": "all"}, since=None)
    db.close()
    assert [vacancy.title for vacancy in found] == ["Новая"]


def test_push_sent_for_new_matching_vacancies_and_run_marked(tmp_path):
    db_path = str(tmp_path / "jobhunt.db")
    now = datetime.now(timezone.utc)
    last = iso(now - timedelta(days=1))
    seed(db_path, [V(1, title="Python разработчик")], first_seen=iso(now))
    make_search(db_path, 7, "Удалёнка IT",{"location": "all", "spheres": ["it"]}, last_run_at=last)

    bot = FakeBot()
    db = DB(db_path)
    sent = asyncio.run(send_saved_pushes(bot, db, now=now))
    stored = db.get_saved_search(7, 1)
    db.close()

    assert sent == 1
    assert bot.messages[0][0] == 7
    assert "Удалёнка IT" in bot.messages[0][1]
    assert "появились новые вакансии" in bot.messages[0][1]
    assert stored["last_run_at"] == iso(now)


def test_no_push_when_nothing_new_but_run_still_advances(tmp_path):
    db_path = str(tmp_path / "jobhunt.db")
    now = datetime.now(timezone.utc)
    seed(db_path, [V(1, title="Старая")], first_seen=iso(now - timedelta(days=5)))
    make_search(db_path, 7, "Все", {"location": "all"}, last_run_at=iso(now - timedelta(days=1)))

    bot = FakeBot()
    db = DB(db_path)
    sent = asyncio.run(send_saved_pushes(bot, db, now=now))
    stored = db.saved_searches(7)[0]
    db.close()

    assert sent == 0
    assert bot.messages == []
    assert stored["last_run_at"] == iso(now)


def test_second_run_does_not_repeat_the_same_vacancies(tmp_path):
    db_path = str(tmp_path / "jobhunt.db")
    now = datetime.now(timezone.utc)
    seed(db_path, [V(1, title="Python")], first_seen=iso(now))
    make_search(db_path, 7, "IT", {"location": "all"}, last_run_at=iso(now - timedelta(days=1)))

    bot = FakeBot()
    db = DB(db_path)
    first = asyncio.run(send_saved_pushes(bot, db, now=now))
    second = asyncio.run(send_saved_pushes(bot, db, now=now + timedelta(days=1)))
    db.close()

    assert (first, second) == (1, 0)
    assert len(bot.messages) == 1


def test_failed_push_keeps_other_users_and_does_not_hide_vacancies(tmp_path):
    db_path = str(tmp_path / "jobhunt.db")
    now = datetime.now(timezone.utc)
    seed(db_path, [V(1, title="Python")], first_seen=iso(now))
    make_search(db_path, 7, "A", {"location": "all"}, last_run_at=iso(now - timedelta(days=1)))
    make_search(db_path, 8, "B", {"location": "all"}, last_run_at=iso(now - timedelta(days=1)))

    bot = FakeBot(fail_for={7})
    db = DB(db_path)
    sent = asyncio.run(send_saved_pushes(bot, db, now=now))
    db.close()

    assert sent == 1
    assert [chat for chat, _ in bot.messages] == [8]


def test_push_skips_red_flag_vacancies(tmp_path):
    db_path = str(tmp_path / "jobhunt.db")
    now = datetime.now(timezone.utc)
    seed(db_path, [V(1, title="Python", red_flags=("долги",))], first_seen=iso(now))
    make_search(db_path, 7, "Все", {"location": "all"}, last_run_at=iso(now - timedelta(days=1)))

    bot = FakeBot()
    db = DB(db_path)
    sent = asyncio.run(send_saved_pushes(bot, db, now=now))
    db.close()
    assert sent == 0


def test_saved_searches_job_runs_on_database(tmp_path):
    db_path = str(tmp_path / "jobhunt.db")
    now = datetime.now(timezone.utc)
    seed(db_path, [V(1, title="Python")], first_seen=iso(now))
    make_search(db_path, 7, "IT", {"location": "all"}, last_run_at=iso(now - timedelta(days=1)))

    bot = FakeBot()
    assert asyncio.run(saved_searches_job(bot, db_path)) == 1
    assert "IT" in bot.messages[0][1]


def test_push_text_escapes_user_name():
    text = push_text("<b>x</b>", 2)
    assert "<b>x</b>" not in text
    assert "&lt;b&gt;" in text
