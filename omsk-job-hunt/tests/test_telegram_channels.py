from datetime import datetime, timezone
from types import SimpleNamespace

from jobhunt.collectors import telegram_channels as tc
from jobhunt.db import DB


def msg(message_id, text, date=None):
    return SimpleNamespace(
        id=message_id,
        text=text,
        url=f"https://t.me/omsk_vakansii/{message_id}",
        date=date,
    )


def fake_scrape(table):
    calls = []

    def scrape(channel, limit):
        calls.append((channel, limit))
        result = table[channel]
        if isinstance(result, Exception):
            raise result
        return result

    scrape.calls = calls
    return scrape


def test_keyword_filter_matches_case_insensitively():
    assert tc.is_candidate_post("ИЩУ кассира в Омске")
    assert tc.is_candidate_post("Вакансия: продавец")
    assert not tc.is_candidate_post("Новость дня: курс рубля")
    assert not tc.is_candidate_post("")
    assert not tc.is_candidate_post(None)


def test_collect_keeps_only_matching_posts_with_source_and_key():
    date = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)
    scrape = fake_scrape({
        "omsk_vakansii": [
            msg(10, "Ищу продавца\nГрафик 2/2, от 40 000", date),
            msg(11, "Курс доллара вырос"),
        ],
    })
    found = tc.collect(["@Omsk_Vakansii"], scrape, limit=5)
    assert scrape.calls == [("omsk_vakansii", 5)]
    assert len(found) == 1
    vacancy = found[0]
    assert vacancy.source == "telegram_web"
    assert vacancy.key == "telegram_web:omsk_vakansii/10"
    assert vacancy.source_id == "omsk_vakansii/10"
    assert vacancy.title == "Ищу продавца"
    assert vacancy.url == "https://t.me/omsk_vakansii/10"
    assert vacancy.published_at == date.isoformat()
    assert vacancy.description == "Ищу продавца\nГрафик 2/2, от 40 000"


def test_failing_channel_does_not_stop_others():
    scrape = fake_scrape({
        "broken": RuntimeError("t.me недоступен"),
        "good": [msg(1, "Работа на складе")],
    })
    found = tc.collect(["broken", "good"], scrape)
    assert [v.source_id for v in found] == ["good/1"]


def test_empty_channel_names_are_skipped():
    scrape = fake_scrape({"good": []})
    assert tc.collect(["", "  ", "good"], scrape) == []
    assert scrape.calls == [("good", 30)]


def test_title_is_trimmed_and_falls_back_for_empty_text():
    long = "Ищу " + "а" * 300
    vacancy = tc.to_vacancy("ch", 1, "u", long, None)
    assert len(vacancy.title) == tc.TITLE_CHARS
    fallback = tc.to_vacancy("ch", 2, "u", "   ", None)
    assert fallback.title == "Пост @ch"


def test_save_counts_only_new_vacancies(tmp_path):
    db = DB(str(tmp_path / "jobs.db"))
    try:
        vacancies = [
            tc.to_vacancy("ch", 1, "u1", "Ищу кассира", None),
            tc.to_vacancy("ch", 2, "u2", "Вакансия курьера", None),
        ]
        assert tc.save(vacancies, db) == 2
        assert tc.save(vacancies, db) == 0
        row = db.conn.execute(
            "SELECT source, source_id, title FROM vacancies WHERE key = ?",
            ("telegram_web:ch/1",),
        ).fetchone()
        assert tuple(row) == ("telegram_web", "ch/1", "Ищу кассира")
    finally:
        db.close()
