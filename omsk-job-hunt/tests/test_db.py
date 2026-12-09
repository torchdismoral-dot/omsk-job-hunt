import json
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone

import pytest

from jobhunt.db import DB, UserSettings, init_db, persistence_warning
from jobhunt.normalize import Vacancy


def test_init_db_creates_employer_tables():
    with closing(sqlite3.connect(":memory:")) as conn:
        init_db(conn)
        tables = {
            name
            for (name,) in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        assert {"employers", "categories", "employer_vacancies"} <= tables
        assert conn.execute("PRAGMA foreign_keys").fetchone() == (1,)


def test_init_db_seeds_categories_without_duplicates(tmp_path):
    path = tmp_path / "categories.db"
    query = "SELECT id, slug, name FROM categories ORDER BY slug"
    with closing(sqlite3.connect(path)) as conn:
        init_db(conn)
        initial = conn.execute(query).fetchall()

    assert [(slug, name) for _, slug, name in initial] == [
        ("courier", "Курьер"),
        ("office", "Офис"),
        ("one-time", "Разовые задачи"),
        ("part-time", "Подработка"),
        ("remote", "Удалёнка"),
    ]

    # Новое соединение проверяет и сохранение категорий, и повторный запуск.
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute(query).fetchall() == initial
        init_db(conn)
        assert conn.execute(query).fetchall() == initial


def test_db_startup_preserves_legacy_vacancy(tmp_path):
    path = tmp_path / "legacy.db"
    vacancy = (
        "superjob:42", "superjob", "42", "Курьер",
        "https://example.org/jobs/42", "2026-12-01T09:00:00+00:00",
        "2026-12-02T09:00:00+00:00",
    )

    # Создаём старую таблицу напрямую, без init_db и таблиц работодателей.
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute(
            """CREATE TABLE vacancies (
                key TEXT PRIMARY KEY,
                source TEXT NOT NULL,
                source_id TEXT NOT NULL,
                title TEXT NOT NULL,
                url TEXT NOT NULL,
                first_seen_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL
            )"""
        )
        conn.execute("INSERT INTO vacancies VALUES (?, ?, ?, ?, ?, ?, ?)", vacancy)

    # Штатный запуск выполняет init_db и прежние миграции.
    with closing(DB(path)) as db:
        rows = db.conn.execute(
            """SELECT key, source, source_id, title, url, first_seen_at, last_seen_at
               FROM vacancies"""
        )
        assert [tuple(row) for row in rows] == [vacancy]
        assert db.conn.execute("SELECT COUNT(*) FROM categories").fetchone()[0] == 5
        assert db.conn.execute("SELECT * FROM employer_vacancies").fetchall() == []


def _create_legacy_employer_schema(conn, *, allows_pending=False):
    statuses = "'pending', 'active', 'archive'" if allows_pending else "'active', 'archive'"
    conn.executescript(
        f"""
        CREATE TABLE employers (
          id INTEGER PRIMARY KEY, telegram_id INTEGER NOT NULL UNIQUE,
          username TEXT, company_name TEXT, contact_phone TEXT,
          is_premium INTEGER NOT NULL DEFAULT 0 CHECK (is_premium IN (0, 1)),
          created_at TEXT NOT NULL
        );
        CREATE TABLE categories (
          id INTEGER PRIMARY KEY, slug TEXT NOT NULL UNIQUE, name TEXT NOT NULL
        );
        CREATE TABLE employer_vacancies (
          id INTEGER PRIMARY KEY,
          employer_id INTEGER NOT NULL REFERENCES employers (id),
          category_id INTEGER NOT NULL REFERENCES categories (id),
          title TEXT NOT NULL, description TEXT NOT NULL, salary TEXT NOT NULL,
          contact_info TEXT NOT NULL,
          status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ({statuses})),
          is_boosted INTEGER NOT NULL DEFAULT 0 CHECK (is_boosted IN (0, 1)),
          created_at TEXT NOT NULL, expires_at TEXT NOT NULL
        );
        CREATE INDEX employer_vacancies_by_employer ON employer_vacancies (employer_id);
        CREATE INDEX employer_vacancies_by_category
          ON employer_vacancies (category_id, status, expires_at);
        CREATE INDEX legacy_boosted ON employer_vacancies (expires_at) WHERE is_boosted = 1;
        CREATE TABLE vacancy_refs (
          vacancy_id INTEGER REFERENCES employer_vacancies (id) ON DELETE CASCADE
        );
        CREATE VIEW legacy_vacancies AS SELECT id, title FROM employer_vacancies;
        CREATE TABLE vacancy_audit (vacancy_id INTEGER, status TEXT);
        CREATE TRIGGER legacy_status_audit AFTER UPDATE OF status ON employer_vacancies
        BEGIN
          INSERT INTO vacancy_audit VALUES (NEW.id, NEW.status);
        END;

        INSERT INTO employers VALUES (15, 100, 'owner', 'ООО', '+7000', 1, '2026-12-01');
        INSERT INTO categories VALUES (25, 'office', 'Мой офис');
        INSERT INTO employer_vacancies VALUES
          (35, 15, 25, 'A', 'Desc A', '100', '@a', 'active', 1, '2026-12-01', '2026-12-08'),
          (45, 15, 25, 'B', 'Desc B', '200', '@b', 'archive', 0, '2026-12-02', '2026-12-09');
        INSERT INTO vacancy_refs VALUES (35);
        """
    )


@pytest.mark.parametrize("allows_pending", [False, True])
def test_init_db_migrates_legacy_employer_vacancies(tmp_path, allows_pending):
    path = tmp_path / "legacy-employers.db"
    vacancies = "SELECT * FROM employer_vacancies ORDER BY id"
    indexes = """SELECT name, sql FROM sqlite_master
                 WHERE type = 'index' AND tbl_name = 'employer_vacancies' ORDER BY name"""
    foreign_keys = "PRAGMA foreign_key_list(employer_vacancies)"
    insert = """INSERT INTO employer_vacancies
                  (employer_id, category_id, title, description, salary, contact_info,
                   created_at, expires_at)
                VALUES (?, ?, 'C', 'Desc C', '300', '@c', '2026-12-03', '2026-12-10')"""
    with closing(sqlite3.connect(path)) as conn:
        _create_legacy_employer_schema(conn, allows_pending=allows_pending)
        if allows_pending:
            with conn:
                conn.execute("UPDATE employer_vacancies SET status = 'pending' WHERE id = 35")
        original_rows = conn.execute(vacancies).fetchall()
        original_indexes = conn.execute(indexes).fetchall()
        original_fks = conn.execute(foreign_keys).fetchall()
        original_employer = conn.execute("SELECT * FROM employers").fetchone()
        with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
            conn.execute("UPDATE employer_vacancies SET status = 'approved' WHERE id = 35")

    with closing(sqlite3.connect(path)) as conn:
        conn.execute("PRAGMA foreign_keys=ON")
        init_db(conn)
        assert conn.execute(vacancies).fetchall() == [
            row + (0, 0, 0, None, None) for row in original_rows
        ]
        assert conn.execute("SELECT * FROM vacancy_refs").fetchall() == [(35,)]
        assert conn.execute("SELECT * FROM legacy_vacancies ORDER BY id").fetchall() == [
            (35, 'A'), (45, 'B'),
        ]
        assert conn.execute(indexes).fetchall() == original_indexes
        assert conn.execute(foreign_keys).fetchall() == original_fks
        assert conn.execute("SELECT * FROM employers").fetchone() == original_employer
        assert conn.execute("SELECT id, name FROM categories WHERE slug = 'office'").fetchone() == (
            25, "Мой офис",
        )
        assert conn.execute("PRAGMA foreign_keys").fetchone() == (1,)
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []

        for ids in ((999, 25), (15, 999)):
            with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY constraint failed"):
                conn.execute(insert, ids)
        with conn:
            new_id = conn.execute(insert, (15, 25)).lastrowid
            status = "SELECT status FROM employer_vacancies WHERE id = ?"
            assert conn.execute(status, (new_id,)).fetchone() == ("active",)
            for value in ('approved', 'rejected', 'pending'):
                conn.execute("UPDATE employer_vacancies SET status = ? WHERE id = ?", (value, new_id))
            assert conn.execute(
                "SELECT status FROM vacancy_audit WHERE vacancy_id = ? ORDER BY rowid", (new_id,)
            ).fetchall() == [('approved',), ('rejected',), ('pending',)]
            with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
                conn.execute("UPDATE employer_vacancies SET status = 'unknown' WHERE id = ?", (new_id,))
            with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
                conn.execute("UPDATE employer_vacancies SET is_boosted = 2 WHERE id = ?", (new_id,))
        migrated_rows = conn.execute(vacancies).fetchall()
        schema_version = conn.execute("PRAGMA schema_version").fetchone()

    with closing(sqlite3.connect(path)) as conn:
        init_db(conn)
        assert conn.execute("PRAGMA schema_version").fetchone() == schema_version
        assert conn.execute(vacancies).fetchall() == migrated_rows
        assert conn.execute(status, (new_id,)).fetchone() == ("pending",)
        assert conn.execute(indexes).fetchall() == original_indexes


def test_init_db_rolls_back_failed_employer_vacancy_rebuild():
    with closing(sqlite3.connect(":memory:")) as conn:
        _create_legacy_employer_schema(conn)
        schema = "SELECT type, name, sql FROM sqlite_master ORDER BY type, name"
        original_schema = conn.execute(schema).fetchall()
        original_rows = conn.execute("SELECT * FROM employer_vacancies ORDER BY id").fetchall()

        # Fail the rename after the old table has been dropped.
        def deny_rename(action, *_):
            return sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_ALTER_TABLE else sqlite3.SQLITE_OK

        conn.set_authorizer(deny_rename)
        with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
            init_db(conn)
        conn.set_authorizer(None)
        assert conn.execute(schema).fetchall() == original_schema
        assert conn.execute("SELECT * FROM employer_vacancies ORDER BY id").fetchall() == original_rows
        assert conn.execute("PRAGMA foreign_keys").fetchone() == (1,)
        assert not conn.in_transaction


def test_upsert_employer_keeps_id_and_existing_metadata(tmp_path):
    path = tmp_path / "employers.db"
    with closing(DB(path)) as db:
        employer_id = db.upsert_employer(100, None, "Старая компания")
        assert isinstance(employer_id, int)
        assert db.upsert_employer(101, "other", "Другая") != employer_id
        with db.conn:
            db.conn.execute(
                """UPDATE employers SET is_premium = 1, contact_phone = '+7000',
                     created_at = '2026-12-01' WHERE id = ?""",
                (employer_id,),
            )
        assert db.upsert_employer(100, "owner", "Новая компания") == employer_id

    with closing(DB(path)) as db:
        rows = db.conn.execute(
            """SELECT id, username, company_name, is_premium, contact_phone, created_at
               FROM employers WHERE telegram_id = 100"""
        ).fetchall()
        assert [tuple(row) for row in rows] == [
            (employer_id, "owner", "Новая компания", 1, "+7000", "2026-12-01"),
        ]


def test_list_categories_and_submit_employer_vacancy(tmp_path):
    path = tmp_path / "submissions.db"
    with closing(DB(path)) as db:
        categories = db.list_categories()
        assert len(categories) == 5
        assert all(isinstance(row, sqlite3.Row) and row.keys() == ["id", "name", "slug"]
                   for row in categories)
        category = next(row for row in categories if row["slug"] == "courier")
        assert category["name"] == "Курьер"
        fields = dict(
            employer_id=db.upsert_employer(100, "owner", "ООО"),
            category_id=category["id"],
            title="Курьер",
            salary="50 000 ₽",
            description="Доставка",
            contact_info="@owner",
        )
        earliest = datetime.now(timezone.utc).replace(microsecond=0)
        vacancy_id = db.submit_employer_vacancy(**fields)
        latest = datetime.now(timezone.utc).replace(microsecond=0)
        assert isinstance(vacancy_id, int)
        assert db.all() == []

    with closing(DB(path)) as db:
        row = db.get_employer_vacancy(vacancy_id)
        assert isinstance(row, sqlite3.Row)
        assert {key: row[key] for key in fields} == fields
        assert (row["company_name"], row["telegram_id"], row["category_name"]) == ("ООО", 100, "Курьер")
        assert row["status"] == "pending"
        assert all(row[flag] == 0 for flag in (
            "is_boosted", "is_direct_employer", "needs_experience", "is_remote",
        ))
        assert row["work_format"] is row["rejection_reason"] is None
        assert db.list_pending_employer_vacancies() == [row]
        assert db.get_employer_vacancy(vacancy_id + 1) is None
        created_at = datetime.fromisoformat(row["created_at"])
        expires_at = datetime.fromisoformat(row["expires_at"])
        assert created_at.utcoffset() == expires_at.utcoffset() == timedelta(0)
        assert earliest <= created_at <= latest
        assert expires_at - created_at == timedelta(days=7)


def _submit_moderation_vacancy(db):
    return db.submit_employer_vacancy(
        employer_id=db.upsert_employer(100, None, None),
        category_id=db.list_categories()[0]["id"],
        title="Курьер",
        salary="50 000 ₽",
        description="Доставка",
        contact_info="@owner",
    )


def test_pending_employer_vacancies_filter_and_limit():
    with closing(DB(":memory:")) as db:
        ids = [_submit_moderation_vacancy(db) for _ in range(26)]
        with db.conn:
            db.conn.execute("UPDATE employer_vacancies SET created_at = '2026-12-01'")
            db.conn.execute(
                "UPDATE employer_vacancies SET created_at = '2026-11-30' WHERE id = ?", (ids[-1],)
            )
            db.conn.executemany(
                "UPDATE employer_vacancies SET status = ? WHERE id = ?",
                zip(("active", "archive", "approved", "rejected"), ids),
            )
        expected = [ids[-1], *ids[4:-1]]
        assert [row["id"] for row in db.list_pending_employer_vacancies()] == expected[:20]
        assert [row["id"] for row in db.list_pending_employer_vacancies(2)] == expected[:2]
        assert db.list_pending_employer_vacancies(0) == []


def test_list_approved_employer_vacancies_excludes_other_statuses_and_expired(monkeypatch):
    now = "2026-12-07T12:00:00+00:00"
    future = "2026-12-07T12:00:01+00:00"
    monkeypatch.setattr("jobhunt.db._now", lambda: now)
    with closing(DB(":memory:")) as db:
        cases = [
            ("approved", future),
            ("approved", now),
            ("approved", "2026-12-07T11:59:59+00:00"),
            *((status, future) for status in ("pending", "rejected", "active", "archive")),
        ]
        ids = [_submit_moderation_vacancy(db) for _ in cases]
        with db.conn:
            db.conn.executemany(
                "UPDATE employer_vacancies SET status = ?, expires_at = ? WHERE id = ?",
                [(status, expires_at, vacancy_id)
                 for (status, expires_at), vacancy_id in zip(cases, ids)],
            )
        rows = db.list_approved_employer_vacancies(limit=10)
        assert len(rows) == 1
        assert isinstance(rows[0], sqlite3.Row)
        assert rows == [db.get_employer_vacancy(ids[0])]
        assert db.list_approved_employer_vacancies(limit=0) == []


def test_list_approved_employer_vacancies_paginates_by_created_at_and_id(monkeypatch):
    monkeypatch.setattr("jobhunt.db._now", lambda: "2026-12-07T12:00:00+00:00")
    with closing(DB(":memory:")) as db:
        newest, tied_low, tied_high, oldest = [_submit_moderation_vacancy(db) for _ in range(4)]
        with db.conn:
            db.conn.executemany(
                """UPDATE employer_vacancies SET status = 'approved', created_at = ?,
                   expires_at = '2026-12-14T12:00:00+00:00' WHERE id = ?""",
                [
                    ("2026-12-07T11:00:00+00:00", newest),
                    ("2026-12-06T11:00:00+00:00", tied_low),
                    ("2026-12-06T11:00:00+00:00", tied_high),
                    ("2026-12-05T11:00:00+00:00", oldest),
                ],
            )
        first = db.list_approved_employer_vacancies(limit=2)
        assert [row["id"] for row in first] == [newest, tied_high]
        second = db.list_approved_employer_vacancies(
            limit=2, before=(first[-1]["created_at"], first[-1]["id"])
        )
        assert [row["id"] for row in second] == [tied_low, oldest]
        assert db.list_approved_employer_vacancies(
            limit=2, before=(second[-1]["created_at"], second[-1]["id"])
        ) == []


def test_employer_approval_resets_expiry_once_from_approval_time(monkeypatch):
    now = datetime(2026, 12, 1, 12, 0, 0, 123456, tzinfo=timezone.utc)

    class FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz):
            return now.astimezone(tz)

    monkeypatch.setattr("jobhunt.db.datetime", FrozenDatetime)
    approval = dict(is_direct_employer=False, needs_experience=False, work_format="office")
    with closing(DB(":memory:")) as db:
        vacancy_id = _submit_moderation_vacancy(db)
        pending = db.get_employer_vacancy(vacancy_id)
        now += timedelta(days=8)
        assert pending["expires_at"] < now.isoformat(timespec="seconds")
        assert db.approve_employer_vacancy(vacancy_id, **approval) is True
        approved = db.get_employer_vacancy(vacancy_id)
        assert approved["created_at"] == pending["created_at"]
        assert approved["expires_at"] == "2026-12-16T12:00:00+00:00"
        assert db.list_approved_employer_vacancies(limit=1) == [approved]

        now += timedelta(days=1)
        assert db.approve_employer_vacancy(vacancy_id, **approval) is False
        assert db.get_employer_vacancy(vacancy_id) == approved


def test_employer_moderation_only_changes_pending_once(tmp_path):
    path = tmp_path / "moderation.db"
    approval = dict(is_direct_employer=True, needs_experience=True, work_format="hybrid")
    with closing(DB(path)) as db, closing(DB(path)) as other:
        approved, rejected, active, archive = [_submit_moderation_vacancy(db) for _ in range(4)]
        with db.conn:
            db.conn.executemany(
                "UPDATE employer_vacancies SET status = ? WHERE id = ?",
                (("active", active), ("archive", archive)),
            )
        assert other.get_employer_vacancy(approved)["status"] == "pending"
        assert db.approve_employer_vacancy(approved, **approval) is True
        assert other.reject_employer_vacancy(approved, "Позднее решение") is False
        assert db.reject_employer_vacancy(rejected, "Неверные контакты") is True
        assert other.approve_employer_vacancy(rejected, **approval) is False
        for vacancy_id in (approved, rejected, active, archive, archive + 1):
            assert other.approve_employer_vacancy(vacancy_id, **approval) is False
            assert other.reject_employer_vacancy(vacancy_id, "Другая причина") is False
        row = other.get_employer_vacancy(approved)
        assert row["status"] == "approved"
        assert row["is_direct_employer"] == row["needs_experience"] == 1
        assert row["work_format"] == "hybrid"
        assert row["rejection_reason"] is None
        row = other.get_employer_vacancy(rejected)
        assert row["status"] == "rejected"
        assert row["rejection_reason"] == "Неверные контакты"
        assert row["is_direct_employer"] == row["needs_experience"] == 0
        assert row["work_format"] is None
        assert other.list_pending_employer_vacancies() == []
        assert other.all() == []


@pytest.mark.parametrize("work_format, is_remote", [("remote", 1), ("office", 0), ("hybrid", 0)])
def test_employer_approval_derives_remote_flag(work_format, is_remote):
    with closing(DB(":memory:")) as db:
        vacancy_id = _submit_moderation_vacancy(db)
        assert db.approve_employer_vacancy(
            vacancy_id, is_direct_employer=False, needs_experience=False, work_format=work_format
        ) is True
        row = db.get_employer_vacancy(vacancy_id)
        assert row["work_format"] == work_format
        assert row["is_remote"] == is_remote
        assert row["is_direct_employer"] == row["needs_experience"] == 0


def test_employer_moderation_constraints():
    with closing(DB(":memory:")) as db:
        vacancy_id = _submit_moderation_vacancy(db)
        for flag in ("is_boosted", "is_direct_employer", "needs_experience", "is_remote"):
            with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
                with db.conn:
                    db.conn.execute(f"UPDATE employer_vacancies SET {flag} = 2")
        before = db.get_employer_vacancy(vacancy_id)
        with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
            db.approve_employer_vacancy(
                vacancy_id, is_direct_employer=True, needs_experience=True, work_format="unknown"
            )
        assert db.get_employer_vacancy(vacancy_id) == before


def test_file_db_uses_wal_and_busy_timeout(tmp_path):
    """На телефоне-сервере читатели (watchdog, бэкап) работают рядом с ботом:
    WAL не блокирует запись при чтении и переживает внезапное обесточивание."""
    db = DB(tmp_path / "wal.db")
    try:
        mode = db.conn.execute("PRAGMA journal_mode").fetchone()[0]
        timeout = db.conn.execute("PRAGMA busy_timeout").fetchone()[0]
    finally:
        db.close()
    assert mode == "wal"
    assert timeout >= 5000


def V(key="superjob:1", **kw):
    base = dict(
        key=key,
        source="superjob",
        source_id=key.split(":")[1],
        title="Оператор",
        company="ООО",
        salary_from=50000,
        salary_to=None,
        currency="RUB",
        city="Омск",
        district="Кировский",
        is_remote=False,
        experience="Без опыта",
        url="https://example.org/1",
        published_at="2026-11-25",
    )
    base.update(kw)
    return Vacancy(**base)


def test_first_upsert_is_new_second_is_not(tmp_path):
    db = DB(tmp_path / "t.db")
    assert db.upsert(V()) is True
    assert db.upsert(V()) is False


def test_vacancies_are_stored(tmp_path):
    db = DB(tmp_path / "t.db")
    db.upsert(V())
    stored = db.all()
    assert len(stored) == 1
    assert stored[0].title == "Оператор"
    assert stored[0].district == "Кировский"


def test_sent_is_excluded_from_unsent(tmp_path):
    db = DB(tmp_path / "t.db")
    db.upsert(V("superjob:1"))
    db.upsert(V("superjob:2", title="Пекарь"))
    db.mark_sent(["superjob:1"], user_id=10)
    left = db.unsent(user_id=10)
    assert [v.key for v in left] == ["superjob:2"]


def test_unsent_is_per_user(tmp_path):
    db = DB(tmp_path / "t.db")
    db.upsert(V("superjob:1"))
    db.mark_sent(["superjob:1"], user_id=10)
    assert len(db.unsent(user_id=11)) == 1


def test_sent_vacancies_table_has_requested_columns(tmp_path):
    db = DB(tmp_path / "t.db")
    columns = {
        row[1] for row in db.conn.execute("PRAGMA table_info(sent_vacancies)")
    }
    assert {"user_id", "vacancy_id"} <= columns


def test_old_sent_rows_are_migrated(tmp_path):
    import sqlite3

    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE sent (
          vacancy_key TEXT NOT NULL,
          chat_id     INTEGER NOT NULL,
          kind        TEXT NOT NULL,
          sent_at     TEXT NOT NULL,
          PRIMARY KEY (vacancy_key, chat_id, kind)
        );
        INSERT INTO sent VALUES ('superjob:1', 10, 'digest', '2026-11-01T00:00:00+00:00');
        """
    )
    conn.commit()
    conn.close()

    db = DB(path)
    assert db.unsent(user_id=10) == []
    db.upsert(V("superjob:2"))
    assert [v.key for v in db.unsent(user_id=10)] == ["superjob:2"]


def test_red_flags_persisted(tmp_path):
    db = DB(tmp_path / "t.db")
    v = V()
    v.red_flags = ["продаж"]
    db.upsert(v)
    assert db.all()[0].red_flags == ["продаж"]


def test_mark_sent_twice_is_safe(tmp_path):
    db = DB(tmp_path / "t.db")
    db.upsert(V("superjob:1"))
    db.mark_sent(["superjob:1"], user_id=10)
    db.mark_sent(["superjob:1"], user_id=10)
    assert db.unsent(user_id=10) == []


def test_coordinates_persisted(tmp_path):
    db = DB(tmp_path / "t.db")
    v = V()
    v.lat = 54.99
    v.lng = 73.37
    db.upsert(v)
    stored = db.all()[0]
    assert stored.lat == 54.99
    assert stored.lng == 73.37


def test_user_settings_absent_by_default(tmp_path):
    db = DB(tmp_path / "t.db")
    assert db.get_user_settings(42) is None
    assert db.has_user_settings(42) is False


def test_user_settings_roundtrip(tmp_path):
    db = DB(tmp_path / "t.db")
    prefs = UserSettings(
        user_id=42,
        city="Омск",
        remote=True,
        stop_words=("стройк", "курьер"),
        job_types=("it", "logistics"),
        min_salary=55000,
    )
    db.save_user_settings(prefs)
    assert db.has_user_settings(42) is True
    assert db.get_user_settings(42) == prefs


def test_user_settings_job_types_default_empty(tmp_path):
    db = DB(tmp_path / "t.db")
    db.save_user_settings(UserSettings(user_id=7))
    assert db.get_user_settings(7).job_types == ()


def test_delete_user_settings_removes_row(tmp_path):
    db = DB(tmp_path / "t.db")
    db.save_user_settings(UserSettings(user_id=42, min_salary=55000))
    db.delete_user_settings(42)
    assert db.get_user_settings(42) is None
    assert db.has_user_settings(42) is False


def test_user_settings_update_keeps_one_row(tmp_path):
    db = DB(tmp_path / "t.db")
    db.save_user_settings(UserSettings(user_id=42, min_salary=40000))
    db.save_user_settings(UserSettings(user_id=42, min_salary=80000, remote=True))
    stored = db.get_user_settings(42)
    assert stored.min_salary == 80000
    assert stored.remote is True
    rows = db.conn.execute("SELECT COUNT(*) FROM user_settings").fetchone()[0]
    assert rows == 1


def test_user_settings_remote_only_without_city(tmp_path):
    db = DB(tmp_path / "t.db")
    db.save_user_settings(UserSettings(user_id=7, city=None, remote=True))
    stored = db.get_user_settings(7)
    assert stored.city is None
    assert stored.remote is True


def test_digest_is_enabled_by_default(tmp_path):
    db = DB(tmp_path / "t.db")
    db.save_user_settings(UserSettings(user_id=7))
    assert db.get_user_settings(7).digest_enabled is True
    assert [prefs.user_id for prefs in db.digest_recipients()] == [7]


def test_digest_recipients_skip_disabled_and_unknown(tmp_path):
    db = DB(tmp_path / "t.db")
    db.save_user_settings(UserSettings(user_id=7))
    db.save_user_settings(UserSettings(user_id=8, digest_enabled=False))
    assert [prefs.user_id for prefs in db.digest_recipients()] == [7]
    db.set_digest_enabled(7, False)
    assert db.digest_recipients() == []
    assert db.get_user_settings(7).digest_enabled is False


def test_digest_enabled_flag_survives_resave(tmp_path):
    db = DB(tmp_path / "t.db")
    db.save_user_settings(UserSettings(user_id=7, digest_enabled=False))
    db.save_user_settings(UserSettings(user_id=7, min_salary=80000, digest_enabled=False))
    stored = db.get_user_settings(7)
    assert stored.digest_enabled is False
    assert stored.min_salary == 80000


def test_old_user_settings_get_digest_column(tmp_path):
    import sqlite3

    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE user_settings (
          user_id    INTEGER PRIMARY KEY,
          city       TEXT,
          remote     INTEGER NOT NULL DEFAULT 0,
          stop_words TEXT NOT NULL DEFAULT '[]',
          min_salary INTEGER NOT NULL DEFAULT 40000,
          updated_at TEXT NOT NULL
        );
        INSERT INTO user_settings (user_id, city, remote, stop_words, min_salary, updated_at)
        VALUES (7, 'Омск', 0, '[]', 40000, '2026-11-01T00:00:00+00:00');
        """
    )
    conn.commit()
    conn.close()

    db = DB(path)
    assert db.get_user_settings(7).digest_enabled is True


def test_old_user_settings_get_job_types_column(tmp_path):
    import sqlite3

    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE user_settings (
          user_id        INTEGER PRIMARY KEY,
          city           TEXT,
          remote         INTEGER NOT NULL DEFAULT 0,
          stop_words     TEXT NOT NULL DEFAULT '[]',
          min_salary     INTEGER NOT NULL DEFAULT 40000,
          digest_enabled INTEGER NOT NULL DEFAULT 1,
          updated_at     TEXT NOT NULL
        );
        INSERT INTO user_settings VALUES (7, 'Омск', 0, '[]', 40000, 1, '2026-11-01T00:00:00+00:00');
        """
    )
    conn.commit()
    conn.close()

    db = DB(path)
    prefs = db.get_user_settings(7)
    assert prefs.job_types == ()
    db.save_user_settings(UserSettings(user_id=7, job_types=("it",)))
    assert db.get_user_settings(7).job_types == ("it",)


def test_add_donation_stores_payment(tmp_path):
    db = DB(tmp_path / "d.db")
    db.add_donation(7, 100, "charge-1")
    row = db.conn.execute(
        "SELECT user_id, amount, telegram_payment_charge_id, created_at FROM donations"
    ).fetchone()
    db.close()
    assert row["user_id"] == 7
    assert row["amount"] == 100
    assert row["telegram_payment_charge_id"] == "charge-1"
    assert row["created_at"]


def test_add_donation_ignores_repeated_charge(tmp_path):
    db = DB(tmp_path / "d.db")
    db.add_donation(7, 50, "charge-1")
    db.add_donation(7, 50, "charge-1")
    db.add_donation(8, 500, "charge-2")
    count, total = db.donations_total()
    db.close()
    assert count == 2
    assert total == 550


def test_count_by_source(tmp_path):
    db = DB(tmp_path / "c.db")
    db.upsert(V("superjob:1"))
    db.upsert(V("superjob:2"))
    db.upsert(V("hh:1", source="hh"))
    counts = db.count_by_source()
    db.close()
    assert counts == {"superjob": 2, "hh": 1}


def test_count_by_source_on_empty_database(tmp_path):
    db = DB(tmp_path / "e.db")
    assert db.count_by_source() == {}
    db.close()


def test_record_run_stores_history(tmp_path):
    db = DB(tmp_path / "r.db")
    stats = {
        "fetched": 10, "relevant": 8, "fresh": 3, "total": 100,
        "superjob_fetched": 6, "trudvsem_fetched": 0, "hh_fetched": 4,
        "errors": {"trudvsem": "trudvsem: HTTP 500"},
    }
    db.record_run(stats, "2026-11-28T09:00:00+00:00")
    run = db.last_run()
    db.close()
    assert run["started_at"] == "2026-11-28T09:00:00+00:00"
    assert run["fetched"] == 10
    assert run["fresh"] == 3
    assert run["total"] == 100
    assert "trudvsem" in run["error"]
    assert json.loads(run["sources"]) == {"superjob": 6, "trudvsem": 0, "hh": 4}


def test_last_run_returns_most_recent(tmp_path):
    db = DB(tmp_path / "r2.db")
    db.record_run({"fetched": 1, "fresh": 1, "total": 1}, "2026-11-27T09:00:00+00:00")
    db.record_run({"fetched": 2, "fresh": 1, "total": 2}, "2026-11-28T09:00:00+00:00")
    run = db.last_run()
    db.close()
    assert run["started_at"] == "2026-11-28T09:00:00+00:00"


def test_last_run_is_none_without_history(tmp_path):
    db = DB(tmp_path / "n.db")
    assert db.last_run() is None
    db.close()


def test_old_runs_table_grows_new_columns(tmp_path):
    """База, созданная до счётчиков по источникам, должна достроиться."""
    import sqlite3

    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.execute(
        """CREATE TABLE runs (
             id INTEGER PRIMARY KEY AUTOINCREMENT,
             started_at TEXT, finished_at TEXT,
             fetched INTEGER, fresh INTEGER, error TEXT)"""
    )
    conn.commit()
    conn.close()

    db = DB(path)
    db.record_run({"fetched": 5, "fresh": 2, "total": 9,
                   "superjob_fetched": 5, "hh_fetched": 0}, "2026-11-28T09:00:00+00:00")
    run = db.last_run()
    db.close()
    assert run["total"] == 9
    assert json.loads(run["sources"])["superjob"] == 5


def test_persistence_warning_is_silent_on_data_disk():
    assert persistence_warning("/data/jobhunt.db", container=True) is None


def test_persistence_warning_is_silent_for_memory_database():
    assert persistence_warning(":memory:", container=True) is None


def test_persistence_warning_flags_ephemeral_paths():
    for path in ("jobhunt.db", "/app/jobhunt.db", "./var/jobhunt.db"):
        warning = persistence_warning(path, container=True)
        assert warning is not None
        assert "JOBHUNT_DB" in warning


def test_persistence_warning_silent_outside_container():
    """На рабочей машине путь вне /data — норма, пугать деплоем не нужно."""
    assert persistence_warning("jobhunt.db", container=False) is None


def test_update_overwrites_all_changed_fields(tmp_path):
    db = DB(tmp_path / "t.db")
    db.upsert(V(city="Омск", currency="RUB", is_remote=False, salary_from=50000))
    db.upsert(V(city="Москва", currency="USD", is_remote=True, salary_from=90000,
                experience="От 1 года", title="Оператор ПК"))
    stored = db.get_vacancy("superjob:1")
    assert stored.city == "Москва"
    assert stored.currency == "USD"
    assert stored.is_remote is True
    assert stored.salary_from == 90000
    assert stored.experience == "От 1 года"


def test_deactivated_vacancy_leaves_feed_and_digest(tmp_path):
    db = DB(tmp_path / "t.db")
    db.upsert(V("superjob:1"))
    db.upsert(V("superjob:2", title="Пекарь"))
    db.add_favorite(10, "superjob:1")
    assert db.deactivate({"superjob:1"}) == 1
    assert [v.key for v in db.all()] == ["superjob:2"]
    assert [v.key for v in db.unsent(10)] == ["superjob:2"]
    assert db.favorites(10) == []
    assert db.count() == 1


def test_reappearing_vacancy_is_reactivated(tmp_path):
    db = DB(tmp_path / "t.db")
    db.upsert(V("superjob:1"))
    db.deactivate({"superjob:1"})
    assert db.upsert(V("superjob:1")) is False
    assert [v.key for v in db.all()] == ["superjob:1"]


def test_deactivate_skips_already_inactive(tmp_path):
    db = DB(tmp_path / "t.db")
    db.upsert(V("superjob:1"))
    assert db.deactivate({"superjob:1"}) == 1
    assert db.deactivate({"superjob:1", "superjob:404"}) == 0


def test_old_vacancies_table_gets_active_column(tmp_path):
    import sqlite3

    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.execute(
        """CREATE TABLE vacancies (key TEXT PRIMARY KEY, source TEXT NOT NULL,
           source_id TEXT NOT NULL, title TEXT NOT NULL, company TEXT,
           salary_from INTEGER, salary_to INTEGER, currency TEXT, city TEXT,
           district TEXT, is_remote INTEGER NOT NULL DEFAULT 0, experience TEXT,
           url TEXT NOT NULL, published_at TEXT, description TEXT, lat REAL,
           lng REAL, first_seen_at TEXT NOT NULL, last_seen_at TEXT NOT NULL,
           red_flags TEXT, raw TEXT)"""
    )
    conn.execute(
        "INSERT INTO vacancies (key, source, source_id, title, url, first_seen_at, "
        "last_seen_at) VALUES ('superjob:9', 'superjob', '9', 'Old', 'u', 'x', 'x')"
    )
    conn.commit()
    conn.close()
    db = DB(path)
    try:
        assert [v.key for v in db.all()] == ["superjob:9"]
    finally:
        db.close()


def test_saved_searches_are_isolated_per_user(tmp_path):
    db = DB(tmp_path / "jobhunt.db")
    first = db.add_saved_search(1, "Удалёнка", '{"remote": true}')
    db.add_saved_search(2, "Офис", '{"remote": false}')

    assert [row["name"] for row in db.saved_searches(1)] == ["Удалёнка"]
    assert [row["name"] for row in db.saved_searches(2)] == ["Офис"]
    assert db.remove_saved_search(2, first) is False
    assert [row["name"] for row in db.saved_searches(1)] == ["Удалёнка"]
    assert db.remove_saved_search(1, first) is True
    assert db.saved_searches(1) == []
    db.close()


def test_saved_searches_table_added_to_existing_database(tmp_path):
    path = tmp_path / "jobhunt.db"
    legacy = sqlite3.connect(path)
    legacy.execute("CREATE TABLE user_settings (user_id INTEGER PRIMARY KEY)")
    legacy.commit()
    legacy.close()

    db = DB(path)
    search_id = db.add_saved_search(5, "Тест", "{}")
    assert db.saved_searches(5)[0]["id"] == search_id
    db.close()
