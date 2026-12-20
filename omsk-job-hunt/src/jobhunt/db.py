from __future__ import annotations

import json
import os
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from .normalize import Vacancy


@dataclass
class UserSettings:
    user_id: int
    city: str | None = "Омск"
    remote: bool = False
    stop_words: tuple[str, ...] = ()
    job_types: tuple[str, ...] = ()
    min_salary: int = 40000
    digest_enabled: bool = True
    is_premium: bool = False


_EMPLOYER_STATUS_CHECK = "CHECK (status IN ('pending', 'active', 'archive', 'approved', 'rejected'))"
_EMPLOYER_MODERATION_COLUMNS = {
    "is_direct_employer": "INTEGER NOT NULL DEFAULT 0 CHECK (is_direct_employer IN (0, 1))",
    "needs_experience": "INTEGER NOT NULL DEFAULT 0 CHECK (needs_experience IN (0, 1))",
    "is_remote": "INTEGER NOT NULL DEFAULT 0 CHECK (is_remote IN (0, 1))",
    "work_format": "TEXT CHECK (work_format IN ('remote', 'office', 'hybrid'))",
    "rejection_reason": "TEXT",
}
_EMPLOYER_MODERATION_DDL = ",\n  ".join(
    f"{name} {decl}" for name, decl in _EMPLOYER_MODERATION_COLUMNS.items()
)

_EMPLOYER_VACANCIES_DDL = f"""
CREATE TABLE IF NOT EXISTS employer_vacancies (
  id           INTEGER PRIMARY KEY,
  employer_id  INTEGER NOT NULL REFERENCES employers (id),
  category_id  INTEGER NOT NULL REFERENCES categories (id),
  title        TEXT NOT NULL,
  description  TEXT NOT NULL,
  salary       TEXT NOT NULL,
  contact_info TEXT NOT NULL,
  status       TEXT NOT NULL DEFAULT 'active' {_EMPLOYER_STATUS_CHECK},
  is_boosted   INTEGER NOT NULL DEFAULT 0 CHECK (is_boosted IN (0, 1)),
  created_at   TEXT NOT NULL,
  expires_at   TEXT NOT NULL,
  {_EMPLOYER_MODERATION_DDL}
);
"""

_EMPLOYER_VACANCY_SELECT = """
SELECT v.*, e.company_name, e.telegram_id, c.name AS category_name
FROM employer_vacancies AS v
JOIN employers AS e ON e.id = v.employer_id
JOIN categories AS c ON c.id = v.category_id
"""

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS vacancies (
  key             TEXT PRIMARY KEY,
  source          TEXT NOT NULL,
  source_id       TEXT NOT NULL,
  title           TEXT NOT NULL,
  company         TEXT,
  salary_from     INTEGER,
  salary_to       INTEGER,
  currency        TEXT,
  city            TEXT,
  district        TEXT,
  is_remote       INTEGER NOT NULL DEFAULT 0,
  experience      TEXT,
  url             TEXT NOT NULL,
  published_at    TEXT,
  description     TEXT,
  lat             REAL,
  lng             REAL,
  first_seen_at   TEXT NOT NULL,
  last_seen_at    TEXT NOT NULL,
  red_flags       TEXT,
  raw             TEXT,
  active          INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS sent_vacancies (
  user_id    INTEGER NOT NULL,
  vacancy_id TEXT NOT NULL,
  sent_at    TEXT NOT NULL,
  PRIMARY KEY (user_id, vacancy_id)
);

CREATE TABLE IF NOT EXISTS manual_replies (
  admin_id INTEGER NOT NULL,
  omsk_day TEXT NOT NULL,
  target   TEXT NOT NULL,
  PRIMARY KEY (admin_id, target)
);
CREATE INDEX IF NOT EXISTS manual_replies_daily ON manual_replies (admin_id, omsk_day);

CREATE TABLE IF NOT EXISTS monitor_sources (
  activation_id INTEGER PRIMARY KEY AUTOINCREMENT,
  label         TEXT NOT NULL UNIQUE,
  peer_id       INTEGER NOT NULL,
  post_id       INTEGER,
  cursor        INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS monitor_alerts (
  peer_id    INTEGER NOT NULL,
  message_id INTEGER NOT NULL,
  PRIMARY KEY (peer_id, message_id)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS user_settings (
  user_id        INTEGER PRIMARY KEY,
  city           TEXT,
  remote         INTEGER NOT NULL DEFAULT 0,
  stop_words     TEXT NOT NULL DEFAULT '[]',
  job_types      TEXT NOT NULL DEFAULT '[]',
  min_salary     INTEGER NOT NULL DEFAULT 40000,
  digest_enabled INTEGER NOT NULL DEFAULT 1,
  is_premium     INTEGER NOT NULL DEFAULT 0,
  skills         TEXT NOT NULL DEFAULT '',
  experience     TEXT NOT NULL DEFAULT '',
  education      TEXT NOT NULL DEFAULT '',
  updated_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS donations (
  id                        INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id                   INTEGER NOT NULL,
  amount                    INTEGER NOT NULL,
  telegram_payment_charge_id TEXT NOT NULL UNIQUE,
  created_at                TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS favorites (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id     INTEGER NOT NULL,
  vacancy_id  TEXT NOT NULL,
  created_at  TEXT NOT NULL,
  UNIQUE (user_id, vacancy_id)
);

CREATE TABLE IF NOT EXISTS saved_searches (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id      INTEGER NOT NULL,
  name         TEXT NOT NULL,
  filters_json TEXT NOT NULL,
  last_run_at  TEXT,
  created_at   TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS saved_searches_by_user ON saved_searches (user_id);

CREATE TABLE IF NOT EXISTS freelance_prefs (
  user_id     INTEGER PRIMARY KEY,
  categories  TEXT NOT NULL DEFAULT '[]',
  onboarded   INTEGER NOT NULL DEFAULT 0,
  digest_enabled INTEGER NOT NULL DEFAULT 1,
  updated_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS applications (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id     INTEGER NOT NULL,
  vacancy_id  TEXT NOT NULL,
  status      TEXT NOT NULL CHECK (status IN ('sent', 'interview', 'closed')),
  remind_at   TEXT,
  created_at  TEXT NOT NULL,
  updated_at  TEXT NOT NULL,
  UNIQUE (user_id, vacancy_id)
);

CREATE TABLE IF NOT EXISTS users (
  user_id           INTEGER PRIMARY KEY,
  referred_by       INTEGER,
  referral_rewarded INTEGER NOT NULL DEFAULT 0,
  premium_until     TEXT,
  created_at        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS premium_payments (
  transaction_id TEXT PRIMARY KEY,
  user_id        INTEGER NOT NULL,
  amount         INTEGER NOT NULL,
  created_at     TEXT NOT NULL,
  granted_at     TEXT
);

CREATE TABLE IF NOT EXISTS webapp_onboarding (
  user_id   INTEGER PRIMARY KEY,
  done_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  started_at TEXT, finished_at TEXT,
  fetched INTEGER, fresh INTEGER, error TEXT
);

CREATE TABLE IF NOT EXISTS employers (
  id            INTEGER PRIMARY KEY,
  telegram_id   INTEGER NOT NULL UNIQUE,
  username      TEXT,
  company_name  TEXT,
  contact_phone TEXT,
  is_premium    INTEGER NOT NULL DEFAULT 0 CHECK (is_premium IN (0, 1)),
  created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS categories (
  id   INTEGER PRIMARY KEY,
  slug TEXT NOT NULL UNIQUE,
  name TEXT NOT NULL
);

{_EMPLOYER_VACANCIES_DDL}

CREATE INDEX IF NOT EXISTS employer_vacancies_by_employer
  ON employer_vacancies (employer_id);

CREATE INDEX IF NOT EXISTS employer_vacancies_by_category
  ON employer_vacancies (category_id, status, expires_at);
"""

DEFAULT_CATEGORIES = (
    ("part-time", "Подработка"),
    ("one-time", "Разовые задачи"),
    ("courier", "Курьер"),
    ("remote", "Удалёнка"),
    ("office", "Офис"),
)


_LEGACY_EMPLOYER_STATUS = re.compile(
    r"CHECK\s*\(\s*status\s+IN\s*\(\s*(?:'pending'\s*,\s*)?"
    r"'active'\s*,\s*'archive'\s*\)\s*\)",
    re.IGNORECASE,
)


def _migrate_employer_vacancies(conn: sqlite3.Connection) -> None:
    (ddl,) = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'employer_vacancies'"
    ).fetchone()
    columns = [row[1] for row in conn.execute("PRAGMA table_info(employer_vacancies)")]
    if _LEGACY_EMPLOYER_STATUS.search(ddl):
        schema_objects = conn.execute(
            """SELECT sql FROM sqlite_master
               WHERE tbl_name = 'employer_vacancies' AND type IN ('index', 'trigger')
                 AND sql IS NOT NULL ORDER BY rowid"""
        ).fetchall()
        # Keep the original table definition (including constraints and any extra columns).
        body = _LEGACY_EMPLOYER_STATUS.sub(_EMPLOYER_STATUS_CHECK, ddl[ddl.index('('):], count=1)
        conn.execute(f"CREATE TABLE employer_vacancies_new {body}")
        names = ", ".join('"' + name.replace('"', '""') + '"' for name in columns)
        conn.execute(
            f"INSERT INTO employer_vacancies_new ({names}) "
            f"SELECT {names} FROM employer_vacancies"
        )
        conn.execute("DROP TABLE employer_vacancies")
        # Views and triggers on other tables still reference the original name.
        (legacy_alter_table,) = conn.execute("PRAGMA legacy_alter_table").fetchone()
        conn.execute("PRAGMA legacy_alter_table=ON")
        try:
            conn.execute("ALTER TABLE employer_vacancies_new RENAME TO employer_vacancies")
        finally:
            conn.execute(f"PRAGMA legacy_alter_table={legacy_alter_table}")
        for (sql,) in schema_objects:
            conn.execute(sql)
        if conn.execute("PRAGMA foreign_key_check(employer_vacancies)").fetchone() is not None:
            raise sqlite3.IntegrityError("Invalid foreign key in employer_vacancies")

    for name, decl in _EMPLOYER_MODERATION_COLUMNS.items():
        if name not in columns:
            conn.execute(f"ALTER TABLE employer_vacancies ADD COLUMN {name} {decl}")


def init_db(conn: sqlite3.Connection) -> None:
    """Создаёт и обновляет схему, добавляет начальные категории."""
    # Вызывается при открытии базы, до начала рабочих транзакций.
    # A table rebuild must not cascade deletes to tables referencing vacancies.
    conn.execute("PRAGMA foreign_keys=OFF")
    try:
        with conn:
            conn.executescript("BEGIN IMMEDIATE;\n" + SCHEMA)
            _migrate_employer_vacancies(conn)
            # При повторном запуске сохраняем ID и названия существующих категорий.
            conn.executemany(
                """INSERT INTO categories (slug, name) VALUES (?, ?)
                   ON CONFLICT (slug) DO NOTHING""",
                DEFAULT_CATEGORIES,
            )
    finally:
        conn.execute("PRAGMA foreign_keys=ON")


OMSK_TZ = ZoneInfo("Asia/Omsk")


def _omsk_day(now: datetime | None = None) -> str:
    return (now or datetime.now(OMSK_TZ)).astimezone(OMSK_TZ).date().isoformat()


FREELANCE_SOURCES = ("kwork", "tg_freelance")
_FREELANCE_SOURCES_SQL = ", ".join("?" for _ in FREELANCE_SOURCES)

FIELDS = (
    "key", "source", "source_id", "title", "company", "salary_from", "salary_to",
    "currency", "city", "district", "is_remote", "experience", "url",
    "published_at", "description", "lat", "lng",
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _words(raw) -> tuple[str, ...]:
    try:
        values = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return ()
    if not isinstance(values, list):
        return ()
    return tuple(str(word) for word in values)


PERSISTENCE_PREFIX = "/data/"


def persistence_warning(db_path: str, container: bool | None = None) -> str | None:
    """Текст предупреждения, если файл базы не на постоянном диске.

    Актуально только для Linux-контейнера: на Amvera каталог приложения
    пересоздаётся при каждой сборке, и база вне /data молча обнуляется после
    деплоя. На рабочей машине за относительным путём тоже может лежать база,
    поэтому там молчим.
    """
    if container is None:
        container = os.sep == "/"
    if not container:
        return None
    if db_path == ":memory:" or db_path.startswith(PERSISTENCE_PREFIX):
        return None
    return (
        f"JOBHUNT_DB={db_path!r}: база не в {PERSISTENCE_PREFIX} — файл сотрётся "
        "при пересборке образа, задай JOBHUNT_DB=/data/jobhunt.db"
    )


def has_premium(prefs: UserSettings | None, user_id: int, admin_id: int | None) -> bool:
    """Premium по флагу или по сроку; админ — всегда, без покупки."""
    if admin_id is not None and user_id == admin_id:
        return True
    return bool(prefs and prefs.is_premium)


class DB:
    def __init__(self, path: str | Path = "jobhunt.db"):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path)
        self.conn.row_factory = sqlite3.Row
        # WAL: база переживает внезапное обесточивание, а читатели (watchdog,
        # бэкап) не блокируют запись — критично для телефона-сервера.
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA busy_timeout=5000")
        init_db(self.conn)
        self._migrate()
        self.conn.commit()

    def _migrate(self) -> None:
        """Догоняет схему базы, созданной прошлой версией."""
        have = {row[1] for row in self.conn.execute("PRAGMA table_info(vacancies)")}
        for column, decl in (
            ("description", "TEXT"),
            ("lat", "REAL"),
            ("lng", "REAL"),
            ("active", "INTEGER NOT NULL DEFAULT 1"),
        ):
            if column not in have:
                self.conn.execute(f"ALTER TABLE vacancies ADD COLUMN {column} {decl}")

        settings_columns = {
            row[1] for row in self.conn.execute("PRAGMA table_info(user_settings)")
        }
        if "digest_enabled" not in settings_columns:
            self.conn.execute(
                "ALTER TABLE user_settings ADD COLUMN digest_enabled INTEGER NOT NULL DEFAULT 1"
            )
        if "is_premium" not in settings_columns:
            self.conn.execute(
                "ALTER TABLE user_settings ADD COLUMN is_premium INTEGER NOT NULL DEFAULT 0"
            )
        if "job_types" not in settings_columns:
            self.conn.execute(
                "ALTER TABLE user_settings ADD COLUMN job_types TEXT NOT NULL DEFAULT '[]'"
            )
        for column in ("skills", "experience", "education"):
            if column not in settings_columns:
                self.conn.execute(
                    f"ALTER TABLE user_settings ADD COLUMN {column} TEXT NOT NULL DEFAULT ''"
                )

        sent_columns = {
            row[1] for row in self.conn.execute("PRAGMA table_info(sent)")
        }
        if sent_columns:
            self.conn.execute(
                """INSERT OR IGNORE INTO sent_vacancies (user_id, vacancy_id, sent_at)
                   SELECT chat_id, vacancy_key, sent_at FROM sent"""
            )

        run_columns = {row[1] for row in self.conn.execute("PRAGMA table_info(runs)")}
        for column, decl in (
            ("relevant", "INTEGER"),
            ("total", "INTEGER"),
            ("sources", "TEXT"),
        ):
            if column not in run_columns:
                self.conn.execute(f"ALTER TABLE runs ADD COLUMN {column} {decl}")

    def upsert_employer(
        self, telegram_id: int, username: str | None, company_name: str | None
    ) -> int:
        with self.conn:
            self.conn.execute(
                """INSERT INTO employers (telegram_id, username, company_name, created_at)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT (telegram_id) DO UPDATE SET
                     username = excluded.username, company_name = excluded.company_name""",
                (telegram_id, username, company_name, _now()),
            )
            return self.conn.execute(
                "SELECT id FROM employers WHERE telegram_id = ?", (telegram_id,)
            ).fetchone()[0]

    def list_categories(self) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT id, name, slug FROM categories ORDER BY id").fetchall()

    def submit_employer_vacancy(
        self,
        *,
        employer_id: int,
        category_id: int,
        title: str,
        salary: str,
        description: str,
        contact_info: str,
    ) -> int:
        now = datetime.now(timezone.utc)
        # Предварительный срок; при одобрении отсчитываем его заново.
        expires_at = now + timedelta(days=7)
        with self.conn:
            cursor = self.conn.execute(
                """INSERT INTO employer_vacancies
                     (employer_id, category_id, title, salary, description, contact_info,
                      status, created_at, expires_at)
                   VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?)""",
                (
                    employer_id, category_id, title, salary, description, contact_info,
                    now.isoformat(timespec="seconds"), expires_at.isoformat(timespec="seconds"),
                ),
            )
            return cursor.lastrowid

    def get_employer_vacancy(self, vacancy_id: int) -> sqlite3.Row | None:
        return self.conn.execute(
            _EMPLOYER_VACANCY_SELECT + "WHERE v.id = ?", (vacancy_id,)
        ).fetchone()

    def list_pending_employer_vacancies(self, limit: int = 20) -> list[sqlite3.Row]:
        return self.conn.execute(
            _EMPLOYER_VACANCY_SELECT
            + "WHERE v.status = 'pending' ORDER BY v.created_at, v.id LIMIT ?",
            (limit,),
        ).fetchall()

    def list_approved_employer_vacancies(
        self, *, limit: int, before: tuple[str, int] | None = None
    ) -> list[sqlite3.Row]:
        """Return a newest-first page, excluding the (created_at, id) cursor itself."""
        if limit <= 0:
            return []
        query = _EMPLOYER_VACANCY_SELECT + "WHERE v.status = 'approved' AND v.expires_at > ?"
        params: tuple[str | int, ...] = (_now(),)
        if before is not None:
            query += " AND (v.created_at, v.id) < (?, ?)"
            params += before
        return self.conn.execute(
            query + " ORDER BY v.created_at DESC, v.id DESC LIMIT ?", (*params, limit)
        ).fetchall()

    def approve_employer_vacancy(
        self,
        vacancy_id: int,
        *,
        is_direct_employer: bool,
        needs_experience: bool,
        work_format: str,
    ) -> bool:
        expires_at = (datetime.now(timezone.utc) + timedelta(days=7)).isoformat(timespec="seconds")
        with self.conn:
            return self.conn.execute(
                """UPDATE employer_vacancies
                   SET status = 'approved', is_direct_employer = ?, needs_experience = ?,
                       is_remote = ?, work_format = ?, rejection_reason = NULL, expires_at = ?
                   WHERE id = ? AND status = 'pending'""",
                (
                    int(is_direct_employer), int(needs_experience),
                    int(work_format == "remote"), work_format, expires_at, vacancy_id,
                ),
            ).rowcount == 1

    def reject_employer_vacancy(self, vacancy_id: int, reason: str) -> bool:
        with self.conn:
            return self.conn.execute(
                """UPDATE employer_vacancies SET status = 'rejected', rejection_reason = ?
                   WHERE id = ? AND status = 'pending'""",
                (reason, vacancy_id),
            ).rowcount == 1

    def upsert(self, vacancy: Vacancy) -> bool:
        """True, если вакансия встретилась впервые."""
        exists = self.conn.execute(
            "SELECT 1 FROM vacancies WHERE key = ?", (vacancy.key,)
        ).fetchone()
        now = _now()
        flags = json.dumps(vacancy.red_flags, ensure_ascii=False)
        values = {
            "key": vacancy.key,
            "source": vacancy.source,
            "source_id": vacancy.source_id,
            "title": vacancy.title,
            "company": vacancy.company,
            "salary_from": vacancy.salary_from,
            "salary_to": vacancy.salary_to,
            "currency": vacancy.currency,
            "city": vacancy.city,
            "district": vacancy.district,
            "is_remote": int(vacancy.is_remote),
            "experience": vacancy.experience,
            "url": vacancy.url,
            "published_at": vacancy.published_at,
            "description": vacancy.description,
            "lat": vacancy.lat,
            "lng": vacancy.lng,
        }
        if exists:
            updatable = [f for f in FIELDS if f != "key"]
            assignments = ", ".join(f"{f} = ?" for f in updatable)
            self.conn.execute(
                f"""UPDATE vacancies
                    SET {assignments}, last_seen_at = ?, red_flags = ?, active = 1
                    WHERE key = ?""",
                [values[f] for f in updatable] + [now, flags, vacancy.key],
            )
            self.conn.commit()
            return False
        placeholders = ", ".join("?" for _ in FIELDS) + ", ?, ?, ?"
        self.conn.execute(
            f"INSERT INTO vacancies ({', '.join(FIELDS)}, first_seen_at, "
            f"last_seen_at, red_flags) VALUES ({placeholders})",
            [values[f] for f in FIELDS] + [now, now, flags],
        )
        self.conn.commit()
        return True

    def deactivate(self, keys) -> int:
        """Убирает из выдачи вакансии, которые перестали проходить фильтры; вернёт число изменённых."""
        cursor = self.conn.executemany(
            "UPDATE vacancies SET active = 0 WHERE key = ? AND active = 1",
            [(key,) for key in keys],
        )
        self.conn.commit()
        return cursor.rowcount

    def _to_vacancy(self, row: sqlite3.Row) -> Vacancy:
        return Vacancy(
            key=row["key"],
            source=row["source"],
            source_id=row["source_id"],
            title=row["title"],
            company=row["company"],
            salary_from=row["salary_from"],
            salary_to=row["salary_to"],
            currency=row["currency"] or "RUB",
            city=row["city"],
            district=row["district"],
            is_remote=bool(row["is_remote"]),
            experience=row["experience"],
            url=row["url"],
            published_at=row["published_at"],
            description=row["description"],
            lat=row["lat"],
            lng=row["lng"],
            red_flags=json.loads(row["red_flags"] or "[]"),
        )

    def all(self) -> list[Vacancy]:
        rows = self.conn.execute(
            "SELECT * FROM vacancies WHERE active = 1 AND source NOT IN "
            f"({', '.join(repr(s) for s in FREELANCE_SOURCES)}) "
            "ORDER BY published_at DESC"
        ).fetchall()
        return [self._to_vacancy(row) for row in rows]

    def freelance_items(self, limit: int = 200) -> list[Vacancy]:
        """Свежие заказы фриланса: kwork + Telegram-каналы, новые раньше."""
        if limit <= 0:
            return []
        rows = self.conn.execute(
            "SELECT * FROM vacancies WHERE active = 1 AND source IN "
            f"({_FREELANCE_SOURCES_SQL}) ORDER BY first_seen_at DESC LIMIT ?",
            (*FREELANCE_SOURCES, limit),
        ).fetchall()
        return [self._to_vacancy(row) for row in rows]

    def freelance_prefs(self, user_id: int) -> tuple[tuple[str, ...], bool]:
        """(категории пользователя, прошёл ли вход в раздел)."""
        row = self.conn.execute(
            "SELECT categories, onboarded FROM freelance_prefs WHERE user_id = ?",
            (user_id,),
        ).fetchone()
        if row is None:
            return (), False
        return _words(row["categories"]), bool(row["onboarded"])

    def save_freelance_prefs(self, user_id: int, categories, onboarded: bool) -> None:
        self.conn.execute(
            """INSERT INTO freelance_prefs (user_id, categories, onboarded, updated_at)
               VALUES (?, ?, ?, ?)
               ON CONFLICT (user_id) DO UPDATE SET
                 categories = excluded.categories,
                 onboarded = excluded.onboarded,
                 updated_at = excluded.updated_at""",
            (user_id, json.dumps(list(categories), ensure_ascii=False), int(onboarded), _now()),
        )
        self.conn.commit()

    def mark_freelance_sent(self, keys, user_id: int) -> None:
        """Фриланс показывает свой «показано» — поверх sent_vacancies."""
        self.mark_sent(keys, user_id)

    def unsent_freelance(self, user_id: int) -> list[Vacancy]:
        rows = self.conn.execute(
            f"""SELECT * FROM vacancies
                WHERE active = 1 AND source IN ({_FREELANCE_SOURCES_SQL}) AND key NOT IN (
                  SELECT vacancy_id FROM sent_vacancies WHERE user_id = ?
                )
                ORDER BY first_seen_at DESC""",
            (*FREELANCE_SOURCES, user_id),
        ).fetchall()
        return [self._to_vacancy(row) for row in rows]

    def freelance_recipients(self) -> list[int]:
        """Участники фриланс-рассылки, не отключившие уведомления бота."""
        rows = self.conn.execute(
            """SELECT f.user_id FROM freelance_prefs AS f
               LEFT JOIN user_settings AS u ON u.user_id = f.user_id
               WHERE f.onboarded = 1 AND COALESCE(u.digest_enabled, 1) = 1
               ORDER BY f.user_id"""
        ).fetchall()
        return [row["user_id"] for row in rows]

    def unsent(self, user_id: int) -> list[Vacancy]:
        rows = self.conn.execute(
            f"""SELECT * FROM vacancies
               WHERE active = 1 AND source NOT IN ({_FREELANCE_SOURCES_SQL}) AND key NOT IN (
                 SELECT vacancy_id FROM sent_vacancies WHERE user_id = ?
               )
               ORDER BY published_at DESC""",
            (*FREELANCE_SOURCES, user_id),
        ).fetchall()
        return [self._to_vacancy(row) for row in rows]

    def mark_sent(self, keys, user_id: int) -> None:
        now = _now()
        self.conn.executemany(
            "INSERT OR IGNORE INTO sent_vacancies (user_id, vacancy_id, sent_at) "
            "VALUES (?, ?, ?)",
            [(user_id, key, now) for key in keys],
        )
        self.conn.commit()

    def count_manual_replies(self, admin_id: int, *, now: datetime | None = None) -> int:
        row = self.conn.execute(
            "SELECT COUNT(*) FROM manual_replies WHERE admin_id = ? AND omsk_day = ?",
            (admin_id, _omsk_day(now)),
        ).fetchone()
        return row[0]

    def mark_manual_reply_sent(
        self, admin_id: int, target: str, *, now: datetime | None = None
    ) -> tuple[bool, int]:
        """Record an admin-confirmed, normalized target; return (new, daily count)."""
        now = now or datetime.now(OMSK_TZ)
        with self.conn:
            inserted = self.conn.execute(
                "INSERT OR IGNORE INTO manual_replies (admin_id, omsk_day, target) VALUES (?, ?, ?)",
                (admin_id, _omsk_day(now), target),
            ).rowcount == 1
            return inserted, self.count_manual_replies(admin_id, now=now)

    def monitor_sources(self) -> list[sqlite3.Row]:
        return self.conn.execute(
            """SELECT label, peer_id, post_id, cursor, activation_id
               FROM monitor_sources ORDER BY activation_id"""
        ).fetchall()

    def monitor_add(
        self, label: str, peer_id: int, post_id: int | None, cursor: int, limit: int
    ) -> str:
        with self.conn:
            # Serialize the duplicate and capacity checks with the insert.
            self.conn.execute("BEGIN IMMEDIATE")
            exists = self.conn.execute(
                """SELECT 1 FROM monitor_sources
                   WHERE label = ? OR (peer_id = ? AND post_id IS ?)""",
                (label, peer_id, post_id),
            ).fetchone()
            if exists is not None:
                return "exists"
            if self.conn.execute("SELECT COUNT(*) FROM monitor_sources").fetchone()[0] >= limit:
                return "full"
            self.conn.execute(
                "INSERT INTO monitor_sources (label, peer_id, post_id, cursor) VALUES (?, ?, ?, ?)",
                (label, peer_id, post_id, cursor),
            )
            return "added"

    def monitor_remove(self, label: str) -> bool:
        with self.conn:
            return self.conn.execute(
                "DELETE FROM monitor_sources WHERE label = ?", (label,)
            ).rowcount == 1

    def monitor_active(self, activation_id: int) -> bool:
        return self.conn.execute(
            "SELECT 1 FROM monitor_sources WHERE activation_id = ?", (activation_id,)
        ).fetchone() is not None

    def monitor_advance(
        self, activation_id: int, peer_id: int, message_id: int, matched: bool
    ) -> bool:
        """Advance the active source and return whether this call claimed the alert."""
        with self.conn:
            advanced = self.conn.execute(
                """UPDATE monitor_sources SET cursor = ?
                   WHERE activation_id = ? AND peer_id = ? AND cursor < ?""",
                (message_id, activation_id, peer_id, message_id),
            ).rowcount == 1
            if not advanced or not matched:
                return False
            # Retain exact claims: a future overlapping source can start at any cursor.
            return self.conn.execute(
                """INSERT INTO monitor_alerts (peer_id, message_id) VALUES (?, ?)
                   ON CONFLICT (peer_id, message_id) DO NOTHING""",
                (peer_id, message_id),
            ).rowcount == 1

    def set_digest_enabled(self, user_id: int, enabled: bool) -> None:
        self.conn.execute(
            "UPDATE user_settings SET digest_enabled = ?, updated_at = ? WHERE user_id = ?",
            (int(enabled), _now(), user_id),
        )
        self.conn.commit()

    def get_user_settings(self, user_id: int) -> UserSettings | None:
        row = self.conn.execute(
            "SELECT * FROM user_settings WHERE user_id = ?", (user_id,)
        ).fetchone()
        if row is None:
            return None
        return UserSettings(
            user_id=row["user_id"],
            city=row["city"],
            remote=bool(row["remote"]),
            stop_words=_words(row["stop_words"]),
            job_types=_words(row["job_types"]),
            min_salary=row["min_salary"],
            digest_enabled=bool(row["digest_enabled"]),
            is_premium=bool(row["is_premium"]) or self.active_premium_until(user_id) is not None,
        )

    def save_user_settings(self, prefs: UserSettings) -> None:
        self.conn.execute(
            """INSERT INTO user_settings
                 (user_id, city, remote, stop_words, job_types, min_salary,
                  digest_enabled, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(user_id) DO UPDATE SET
                 city = excluded.city,
                 remote = excluded.remote,
                 stop_words = excluded.stop_words,
                 job_types = excluded.job_types,
                 min_salary = excluded.min_salary,
                 digest_enabled = excluded.digest_enabled,
                 updated_at = excluded.updated_at""",
            (
                prefs.user_id,
                prefs.city,
                int(prefs.remote),
                json.dumps(list(prefs.stop_words), ensure_ascii=False),
                json.dumps(list(prefs.job_types), ensure_ascii=False),
                prefs.min_salary,
                int(prefs.digest_enabled),
                _now(),
            ),
        )
        self.conn.commit()

    def get_profile(self, user_id: int) -> dict[str, str] | None:
        row = self.conn.execute(
            "SELECT skills, experience, education FROM user_settings WHERE user_id = ?",
            (user_id,),
        ).fetchone()
        if row is None:
            return None
        return {"skills": row["skills"], "experience": row["experience"], "education": row["education"]}

    def save_profile(self, user_id: int, skills: str, experience: str, education: str) -> bool:
        """False, если настроек пользователя ещё нет: профиль не создаёт запись без онбординга."""
        cursor = self.conn.execute(
            """UPDATE user_settings
               SET skills = ?, experience = ?, education = ?, updated_at = ?
               WHERE user_id = ?""",
            (skills, experience, education, _now(), user_id),
        )
        self.conn.commit()
        return cursor.rowcount == 1

    def set_premium(self, user_id: int, value: bool) -> bool:
        """False, если профиля нет: Premium привязан к настройкам, а не отдельной записи."""
        cursor = self.conn.execute(
            "UPDATE user_settings SET is_premium = ?, updated_at = ? WHERE user_id = ?",
            (int(value), _now(), user_id),
        )
        self.conn.commit()
        return cursor.rowcount > 0

    def register_contact(self, user_id: int, referred_by: int | None = None) -> bool:
        """Первый контакт создаёт запись и фиксирует пригласившего; True — запись новая."""
        cursor = self.conn.execute(
            "INSERT OR IGNORE INTO users (user_id, referred_by, created_at) VALUES (?, ?, ?)",
            (user_id, referred_by, _now()),
        )
        self.conn.commit()
        return cursor.rowcount > 0

    def active_premium_until(self, user_id: int, now: datetime | None = None) -> datetime | None:
        row = self.conn.execute(
            "SELECT premium_until FROM users WHERE user_id = ?", (user_id,)
        ).fetchone()
        if row is None or row[0] is None:
            return None
        until = datetime.fromisoformat(row[0])
        return until if until > (now or datetime.now(timezone.utc)) else None

    def reward_referrer(
        self, user_id: int, days: int, now: datetime | None = None
    ) -> tuple[int, datetime] | None:
        """Продлевает Premium пригласившему один раз за приглашённого.

        Возвращает (id пригласившего, новый срок) или None, если награды нет.
        """
        row = self.conn.execute(
            """SELECT referred_by FROM users
               WHERE user_id = ? AND referred_by IS NOT NULL AND referred_by != user_id
                 AND referral_rewarded = 0""",
            (user_id,),
        ).fetchone()
        if row is None:
            return None
        inviter = row[0]
        now = now or datetime.now(timezone.utc)
        base = self.active_premium_until(inviter, now) or now
        until = base + timedelta(days=days)
        self.conn.execute(
            """INSERT INTO users (user_id, premium_until, created_at) VALUES (?, ?, ?)
               ON CONFLICT(user_id) DO UPDATE SET premium_until = excluded.premium_until""",
            (inviter, until.isoformat(timespec="seconds"), _now()),
        )
        self.conn.execute("UPDATE users SET referral_rewarded = 1 WHERE user_id = ?", (user_id,))
        self.conn.commit()
        return inviter, until

    def create_premium_payment(self, transaction_id: str, user_id: int, amount: int) -> None:
        self.conn.execute(
            "INSERT INTO premium_payments (transaction_id, user_id, amount, created_at) VALUES (?, ?, ?, ?)",
            (transaction_id, user_id, amount, _now()),
        )
        self.conn.commit()

    def grant_premium_payment(
        self, transaction_id: str, days: int, now: datetime | None = None
    ) -> tuple[int, datetime] | None:
        """Продлевает Premium по подтверждённому платежу один раз.

        Возвращает (user_id, новый срок) или None, если платёж неизвестен или уже выдан.
        """
        now = now or datetime.now(timezone.utc)
        claimed = self.conn.execute(
            "UPDATE premium_payments SET granted_at = ? WHERE transaction_id = ? AND granted_at IS NULL",
            (now.isoformat(timespec="seconds"), transaction_id),
        )
        if claimed.rowcount == 0:
            self.conn.rollback()
            return None
        user_id = self.conn.execute(
            "SELECT user_id FROM premium_payments WHERE transaction_id = ?", (transaction_id,)
        ).fetchone()[0]
        base = self.active_premium_until(user_id, now) or now
        until = base + timedelta(days=days)
        self.conn.execute(
            """INSERT INTO users (user_id, premium_until, created_at) VALUES (?, ?, ?)
               ON CONFLICT(user_id) DO UPDATE SET premium_until = excluded.premium_until""",
            (user_id, until.isoformat(timespec="seconds"), _now()),
        )
        self.conn.commit()
        return user_id, until

    def referral_count(self, user_id: int) -> int:
        """Сколько приглашённых прошли настройку и принесли награду."""
        return self.conn.execute(
            "SELECT COUNT(*) FROM users WHERE referred_by = ? AND referral_rewarded = 1",
            (user_id,),
        ).fetchone()[0]

    def recent_keys(self, since: str) -> set[str]:
        """Ключи вакансий, которые бот впервые увидел не раньше since (ISO, UTC)."""
        rows = self.conn.execute(
            "SELECT key FROM vacancies WHERE first_seen_at >= ?", (since,)
        ).fetchall()
        return {row[0] for row in rows}

    def webapp_onboarded(self, user_id: int) -> bool:
        row = self.conn.execute(
            "SELECT 1 FROM webapp_onboarding WHERE user_id = ?", (user_id,)
        ).fetchone()
        return row is not None

    def mark_webapp_onboarded(self, user_id: int) -> None:
        self.conn.execute(
            "INSERT OR IGNORE INTO webapp_onboarding (user_id, done_at) VALUES (?, ?)",
            (user_id, _now()),
        )
        self.conn.commit()

    def has_user_settings(self, user_id: int) -> bool:
        row = self.conn.execute(
            "SELECT 1 FROM user_settings WHERE user_id = ?", (user_id,)
        ).fetchone()
        return row is not None

    def delete_user_settings(self, user_id: int) -> None:
        self.conn.execute("DELETE FROM user_settings WHERE user_id = ?", (user_id,))
        self.conn.commit()

    def digest_recipients(self) -> list[UserSettings]:
        """Все, кто прошёл онбординг и не отключил рассылку."""
        rows = self.conn.execute(
            "SELECT user_id FROM user_settings WHERE digest_enabled = 1 ORDER BY user_id"
        ).fetchall()
        recipients = []
        for row in rows:
            prefs = self.get_user_settings(row["user_id"])
            if prefs is not None:
                recipients.append(prefs)
        return recipients

    def add_favorite(self, user_id: int, vacancy_id: str) -> None:
        self.conn.execute(
            """INSERT OR IGNORE INTO favorites (user_id, vacancy_id, created_at)
               VALUES (?, ?, ?)""",
            (user_id, vacancy_id, _now()),
        )
        self.conn.commit()

    def remove_favorite(self, user_id: int, vacancy_id: str) -> None:
        self.conn.execute(
            "DELETE FROM favorites WHERE user_id = ? AND vacancy_id = ?",
            (user_id, vacancy_id),
        )
        self.conn.commit()

    def favorite_keys(self, user_id: int) -> set[str]:
        rows = self.conn.execute(
            "SELECT vacancy_id FROM favorites WHERE user_id = ?", (user_id,)
        ).fetchall()
        return {row[0] for row in rows}

    def favorites(self, user_id: int) -> list[Vacancy]:
        rows = self.conn.execute(
            """SELECT v.* FROM favorites f
               JOIN vacancies v ON v.key = f.vacancy_id
               WHERE f.user_id = ? AND v.active = 1
               ORDER BY f.created_at DESC, f.id DESC""",
            (user_id,),
        ).fetchall()
        return [self._to_vacancy(row) for row in rows]

    def saved_searches(self, user_id: int) -> list[sqlite3.Row]:
        return self.conn.execute(
            """SELECT id, name, filters_json, last_run_at, created_at
               FROM saved_searches WHERE user_id = ?
               ORDER BY created_at DESC, id DESC""",
            (user_id,),
        ).fetchall()

    def add_saved_search(self, user_id: int, name: str, filters_json: str) -> int:
        cursor = self.conn.execute(
            """INSERT INTO saved_searches (user_id, name, filters_json, created_at)
               VALUES (?, ?, ?, ?)""",
            (user_id, name, filters_json, _now()),
        )
        self.conn.commit()
        return cursor.lastrowid

    def get_saved_search(self, user_id: int, search_id: int) -> sqlite3.Row | None:
        return self.conn.execute(
            """SELECT id, name, filters_json, last_run_at FROM saved_searches
               WHERE user_id = ? AND id = ?""",
            (user_id, search_id),
        ).fetchone()

    def all_saved_searches(self, limit: int) -> list[sqlite3.Row]:
        return self.conn.execute(
            """SELECT id, user_id, name, filters_json, last_run_at
               FROM saved_searches ORDER BY id LIMIT ?""",
            (limit,),
        ).fetchall()

    def mark_saved_search_run(self, search_id: int, moment: str) -> None:
        self.conn.execute(
            "UPDATE saved_searches SET last_run_at = ? WHERE id = ?", (moment, search_id)
        )
        self.conn.commit()

    def vacancies_first_seen_after(self, since: str) -> list[Vacancy]:
        rows = self.conn.execute(
            """SELECT * FROM vacancies
               WHERE active = 1 AND first_seen_at > ?
               ORDER BY first_seen_at""",
            (since,),
        ).fetchall()
        return [self._to_vacancy(row) for row in rows]

    def remove_saved_search(self, user_id: int, search_id: int) -> bool:
        cursor = self.conn.execute(
            "DELETE FROM saved_searches WHERE user_id = ? AND id = ?",
            (user_id, search_id),
        )
        self.conn.commit()
        return cursor.rowcount == 1

    def add_application(self, user_id: int, vacancy_id: str, remind_at: str) -> bool:
        now = _now()
        cursor = self.conn.execute(
            """INSERT OR IGNORE INTO applications
                 (user_id, vacancy_id, status, remind_at, created_at, updated_at)
               VALUES (?, ?, 'sent', ?, ?, ?)""",
            (user_id, vacancy_id, remind_at, now, now),
        )
        self.conn.commit()
        return cursor.rowcount > 0

    def update_application(
        self, user_id: int, vacancy_id: str, status: str, remind_at: str | None
    ) -> bool:
        cursor = self.conn.execute(
            """UPDATE applications SET status = ?, remind_at = ?, updated_at = ?
               WHERE user_id = ? AND vacancy_id = ?""",
            (status, remind_at, _now(), user_id, vacancy_id),
        )
        self.conn.commit()
        return cursor.rowcount > 0

    def remove_application(self, user_id: int, vacancy_id: str) -> None:
        self.conn.execute(
            "DELETE FROM applications WHERE user_id = ? AND vacancy_id = ?",
            (user_id, vacancy_id),
        )
        self.conn.commit()

    def applications(self, user_id: int) -> list[sqlite3.Row]:
        return self.conn.execute(
            """SELECT a.*, v.title, v.company, v.salary_from, v.salary_to, v.currency,
                      v.city, v.is_remote, v.url, v.published_at, v.description, v.source
               FROM applications a
               JOIN vacancies v ON v.key = a.vacancy_id
               WHERE a.user_id = ?
               ORDER BY a.updated_at DESC, a.id DESC""",
            (user_id,),
        ).fetchall()

    def application_statuses(self, user_id: int) -> dict[str, str]:
        rows = self.conn.execute(
            "SELECT vacancy_id, status FROM applications WHERE user_id = ?", (user_id,)
        ).fetchall()
        return {row[0]: row[1] for row in rows}

    def due_reminders(self, now: str) -> list[sqlite3.Row]:
        return self.conn.execute(
            """SELECT a.user_id, a.vacancy_id, v.title, v.company, v.url
               FROM applications a
               JOIN vacancies v ON v.key = a.vacancy_id
               WHERE a.remind_at IS NOT NULL AND a.remind_at <= ? AND a.status = 'sent'
               ORDER BY a.remind_at""",
            (now,),
        ).fetchall()

    def clear_reminder(self, user_id: int, vacancy_id: str) -> None:
        self.conn.execute(
            "UPDATE applications SET remind_at = NULL WHERE user_id = ? AND vacancy_id = ?",
            (user_id, vacancy_id),
        )
        self.conn.commit()

    def get_vacancy(self, key: str) -> Vacancy | None:
        row = self.conn.execute("SELECT * FROM vacancies WHERE key = ?", (key,)).fetchone()
        return self._to_vacancy(row) if row else None

    def vacancy_exists(self, key: str) -> bool:
        return self.conn.execute(
            "SELECT 1 FROM vacancies WHERE key = ?", (key,)
        ).fetchone() is not None

    def add_donation(self, user_id: int, amount: int, charge_id: str) -> bool:
        """False, если платёж с таким charge_id уже записан (повтор от Telegram)."""
        cursor = self.conn.execute(
            """INSERT OR IGNORE INTO donations
                 (user_id, amount, telegram_payment_charge_id, created_at)
               VALUES (?, ?, ?, ?)""",
            (user_id, amount, charge_id, _now()),
        )
        self.conn.commit()
        return cursor.rowcount > 0

    def donations_total(self) -> tuple[int, int]:
        row = self.conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(amount), 0) FROM donations"
        ).fetchone()
        return row[0], row[1]

    def users_count(self) -> int:
        return self.conn.execute("SELECT COUNT(*) FROM user_settings").fetchone()[0]

    def count_by_source(self) -> dict[str, int]:
        rows = self.conn.execute(
            "SELECT source, COUNT(*) FROM vacancies GROUP BY source ORDER BY source"
        ).fetchall()
        return {row[0]: row[1] for row in rows}

    def record_run(self, stats: dict, started_at: str | None = None) -> None:
        """Пишет прогон в runs: по /stats видно, когда собирали и что упало."""
        errors = stats.get("errors") or {}
        if stats.get("hh_error"):
            errors.setdefault("hh", stats["hh_error"])
        sources = {
            name: stats.get(f"{name}_fetched")
            for name in ("superjob", "trudvsem", "hh")
            if f"{name}_fetched" in stats
        }
        self.conn.execute(
            """INSERT INTO runs
               (started_at, finished_at, fetched, fresh, error, relevant, total, sources)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                started_at or _now(),
                _now(),
                stats.get("fetched"),
                stats.get("fresh"),
                "; ".join(errors.values()) or None,
                stats.get("relevant"),
                stats.get("total"),
                json.dumps(sources, ensure_ascii=False),
            ),
        )
        self.conn.commit()

    def last_run(self) -> dict | None:
        row = self.conn.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 1").fetchone()
        return dict(row) if row else None

    def count(self) -> int:
        return self.conn.execute(
            "SELECT COUNT(*) FROM vacancies WHERE active = 1"
        ).fetchone()[0]

    def close(self) -> None:
        self.conn.close()
