# OMSK JOB HUNT — ТЗ v3

Версия от 26.11.2026. Заменяет v2: тот был построен на hh API, который закрыт для соискателей.

---

## 0. Состояние источников

| Источник | Статус | Почему |
|---|---|---|
| hh.ru API | **вычеркнут** | поддержка для соискателей прекращена 15.12.2025; `/vacancies` отдаёт 403 при любом UA, в браузере и без VPN |
| hh.ru выдача (HTML+JSON) | **рабочий, добавлен 28.11.2026** | страница `/search/vacancy` отдаётся без браузера, вся выборка лежит в `<template id="HH-Lux-InitialState">` |
| SuperJob API | **рабочий, основной** | ключ приложения `OmWork` (ID 5377) проверен 26.11.2026 |
| trudvsem (Работа России) | рабочий, второй | открытый JSON без ключа, но видно ~2% базы |

---

## 1. Цель v1

Telegram-бот, который раз в 2 дня собирает вакансии по Омску и удалёнке, фильтрует «без опыта / джун», ранжирует и присылает то, **чего ещё не присылал**.

Один пользователь (владелец). Монетизация — вне v1.

**Не делаем в v1:** Playwright, скрейпинг сайтов, банков, веб-интерфейс, оплата, мультипрофили.

---

## 2. SuperJob — основной источник

Ключ приложения лежит в `.env` строкой `SUPERJOB_KEY=...` (в git не попадает, есть в `.gitignore`).

```
GET https://api.superjob.ru/2.0/vacancies/
Header: X-Api-App-Id: <SUPERJOB_KEY>
```

### 2.1 Замеры на живом API (26.11.2026)

| Запрос | Всего вакансий |
|---|---|
| `town=17` (Омск), все | 668 |
| `town=17&period=2` | 487 |
| `town=17&period=7` | 665 |
| `town=17&place_of_work=2` (удалёнка в Омске) | 13 |
| `place_of_work=2` (удалёнка по РФ) | 1358 |

Омск — `town=17`. `[ИСПРАВЛЕНО]` В hh это был `area=68`, у SuperJob нумерация своя: **68 = не Омск**.
Омская область — `region=52`.

### 2.2 Ловушки API

- **Страница не больше 40 записей.** `count=50` и `count=100` возвращают те же 40. Значит пагинация по 40.
- **`experience` НЕ фильтруется на сервере.** Параметр молча игнорируется: `experience=0` не меняет `total`. Фильтр только на клиенте по полю `experience.id`.
- **`payment_from=40000` не отсекает беззарплатные вакансии** (665 из 668 проходят). Порог тоже проверяем на клиенте.
- `payment_from = 0` и `payment_to = 0` означают «не указано», а не ноль.
- Валюта — `"rub"` в нижнем регистре.
- `date_published` — unix-время в секундах.
- `address` — строка («Пенза»), не объект. Район города в ней обычно отсутствует.
- Флага gross/net в ответе нет. Зарплату берём как есть, без пересчёта, и помечаем как «неизвестно, до или после НДФЛ».

### 2.3 Значения справочников

`experience.id`: `0` — Не имеет значения, `1` — **Без опыта**, `2` — От 1 года, `3` — От 3 лет.
`place_of_work.id`: `0` — не указано, `1` — на территории работодателя, `2` — **удалённая работа**, `3` — разъездная.

### 2.4 Запросы прогона

**Офис (Омск):**
```
town=17
period=2
count=40
page=0..N-1
order_field=date
order_direction=desc
```
За 2 дня по Омску — ~487 вакансий, это ~13 страниц по 40.

**Удалёнка (вся РФ):**
```
place_of_work=2
period=2
count=40
page=0..N-1
keyword=<ключевые слова>
```
Удалёнка по РФ без ключевых слов даёт слишком широкую выборку (1358 за всё время) — прогоняем по списку слов из config.

### 2.5 Поля ответа, которые используем

```
id, profession, firm_name, firm_activity, link,
town.id, town.title, address, latitude, longitude,
payment_from, payment_to, currency,
experience.id, experience.title,
place_of_work.id, place_of_work.title, type_of_work.title,
date_published, work, candidat, compensation, catalogues
```

---

## 3. trudvsem — второй источник

```
GET https://opendata.trudvsem.ru/api/v1/vacancies/region/5500000000000
```

- Без ключа, без авторизации.
- `offset` упирается в ~150–199: дальше сервер отвечает 500. `page` игнорируется. Видно ~2% базы.
- Пул — рабочие специальности, образование, медицина. IT и офис почти нет.
- Роль: добить дайджест «свежаком», который SuperJob не покрывает.

Поля: `vacancy.id`, `vacancy.job-name`, `vacancy.company.name`, `vacancy.region.name`, `vacancy.salary_min`, `vacancy.salary_max`, `vacancy.requirement.experience`, `vacancy.creation-date`, `vacancy.vac_url`, `vacancy.addresses.address[0].location`.

`[ИСПРАВЛЕНО]` Проверено на фикстуре 26.11.2026: `salary` — строка вида «от 46500», а числа лежат отдельно в `salary_min` / `salary_max`. Дата — `creation-date`, не `publication-date`. Адрес — `addresses.address[0].location`, полная строка («Омская область, г Омск, Бульварная улица, дом 7»), района города в ней нет.

`[ДОПУЩЕНИЕ]` `requirement.experience` приходит целым числом (в фикстуре встречаются 0, 1, 6), а не строкой. Трактуем как требуемый стаж в годах: 0 → «Без опыта», 1 → «От 1 года», N → «От N лет». Проверить на живых данных и поправить, если окажется кодовым значением.

---

## 3b. hh.ru — третий источник (добавлено 28.11.2026)

Официальный API мёртв, но страница выдачи отдаётся обычным HTTP-запросом и
содержит всю выборку в JSON:

```
GET https://hh.ru/search/vacancy?text=&area=68&experience=noExperience
    &search_period=2&order_by=publication_time&page=0
Headers: User-Agent (браузерный), Accept-Language: ru-RU
Тело: <template id="HH-Lux-InitialState"> ...JSON, экранированный как HTML...
      vacancySearchResult.vacancies  -> список карточек
      vacancySearchResult.totalResults, .paging.lastPage.page
```

Замеры на живом hh (28.11.2026):

| Запрос | Всего вакансий | Страниц |
|---|---|---|
| `area=68` (Омск), без опыта, 2 дня | 690–705 | 14–15 |
| `area=113&work_format=REMOTE`, без опыта, 2 дня | 1772 | ~35 |
| `area=68&work_format=REMOTE` (удалёнка из Омска) | 18 | 1 |

Карточка содержит: `vacancyId`, `name`, `company.visibleName`,
`compensation{from,to,currencyCode,gross,mode,frequency}`, `area.name`,
`address.displayName`, `address.marker.@lat/@lng`, `publicationTime.@timestamp`,
`workExperience`, `workFormats[].workFormatsElement`, `links.desktop`, `@isAdv`.

Ловушки:

- **`api.hh.ru` даёт 403** и с `User-Agent`, и с `HH-User-Agent` — путь только через выдачу.
- **`User-Agent` обязан быть браузерным**: urllib-овский UA режется.
- **`@isAdv: true`** — платные вставки, у них `clickUrl` ведёт на `adsrv.hh.ru`
  и это вакансии чужих регионов. Отбрасываем на входе.
- **Описания в выдаче нет** — только заголовок и компания. Стоп-слова по описанию
  для hh не работают; при необходимости догружаем карточку `/vacancy/<id>` отдельно.
- `currencyCode = "RUR"` — это рубль, нормализуем в `RUB`.
- `workExperience` — код (`noExperience`/`between1And3`/...), а не подпись:
  переводим в формат SuperJob, иначе не совпадёт с `allowed_experience`.
- Удалёнка определяется по `workFormats[].workFormatsElement == "REMOTE"`,
  блок может прийти пустым (`[{}]`).
- `area=68` — Омск (в SuperJob свой нумератор: там Омск = 17).
- `paging.lastPage.page` — индекс последней страницы; `criteria.limit` приходит как `-1`,
  реальное число карточек на странице ~50.
- Разметку hh меняет часто: контракт изолирован в `hh.py`, фикстура
  `tests/fixtures/hh_search_omsk.json`, обновлять через `scripts/fetch_hh_fixture.py`.
- **Playwright не нужен**: выдача рендерится на сервере. Playwright не решает
  и главную угрозу — блокировку IP датацентра (на Amvera), лечится только прокси
  `HH_PROXY`. Отказ hh не должен ронять сбор остальных источников.

---

## 4. Нормализация

Обе площадки приводятся к одной записи:

| Поле | SuperJob | trudvsem | hh.ru |
|---|---|---|---|
| `source` | `superjob` | `trudvsem` | `hh` |
| `source_id` | `id` (int) | `vacancy.id` | `vacancyId` |
| `title` | `profession` | `job-name` | `name` |
| `company` | `firm_name` | `company.name` | `company.visibleName` |
| `salary_from` | `payment_from or None` | `salary_min or None` | `compensation.from or None` |
| `salary_to` | `payment_to or None` | `salary_max or None` | `compensation.to or None` |
| `currency` | `currency` (`rub`) | `RUB` | `compensation.currencyCode` (`RUR`→`RUB`) |
| `city` | `town.title` | из `addresses[0].location` | `area.name` |
| `is_remote` | `place_of_work.id == 2` | по тексту `schedule` | `workFormats[].workFormatsElement == 'REMOTE'` |
| `experience` | `experience.title` | `requirement.experience` | код `workExperience` → подпись SuperJob |
| `url` | `link` | `vac_url` | `links.desktop`, иначе `hh.ru/vacancy/<id>` |
| `published_at` | `date_published` (unix → ISO) | `creation-date` | `publicationTime.@timestamp` (unix → ISO) |
| `lat`/`lng` | `latitude`/`longitude` | `addresses[0].lat/lng` | `address.marker.@lat/@lng` |
| `description` | `work` + `candidat` | `duty` + `requirements` | нет в выдаче |

Ключ вакансии в БД: `source || ':' || source_id` — id у площадок пересекаются.

---

## 5. Хранилище

SQLite, `aiosqlite`. Без хранилища дайджест повторяет одно и то же.

```sql
CREATE TABLE vacancies (
  key             TEXT PRIMARY KEY,      -- 'superjob:48374898'
  source          TEXT NOT NULL,
  source_id       TEXT NOT NULL,
  title           TEXT NOT NULL,
  company         TEXT,
  salary_from     INTEGER,               -- NULL = не указана
  salary_to       INTEGER,
  currency        TEXT,
  city            TEXT,
  district        TEXT,                  -- Кировский / Центральный / NULL
  is_remote       INTEGER NOT NULL DEFAULT 0,
  experience      TEXT,
  url             TEXT NOT NULL,
  published_at    TEXT,
  first_seen_at   TEXT NOT NULL,
  last_seen_at    TEXT NOT NULL,
  red_flags       TEXT,                  -- JSON array
  raw             TEXT
);

CREATE TABLE sent (
  vacancy_key TEXT NOT NULL,
  chat_id     INTEGER NOT NULL,
  kind        TEXT NOT NULL,             -- 'digest' | 'top'
  sent_at     TEXT NOT NULL,
  PRIMARY KEY (vacancy_key, chat_id, kind)
);

CREATE TABLE subscriptions (
  chat_id    INTEGER PRIMARY KEY,
  created_at TEXT NOT NULL,
  active     INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  started_at TEXT, finished_at TEXT,
  fetched INTEGER, fresh INTEGER, error TEXT
);
```

Новизна: ключа нет в `vacancies` → вакансия новая → попадает в дайджест.

---

## 6. Фильтр

Порядок — от дешёвого к дорогому.

1. **География.** `city == 'Омск'` ИЛИ `is_remote`. Иначе отбрасываем.
2. **Опыт.** Оставляем `Без опыта`, `Не имеет значения`, `От 1 года` (на джуна смотрят и такие). `От 3 лет` — отбрасываем. Список настраивается в config.
3. **Стоп-слова** (config) по `title + company + description`: попадание → `red_flags`, **не выбрасываем**.
   `продаж`, `холодные звонки`, `колл-центр`, `call-центр`, `взыскан`, `телемаркетинг`, `без оплаты`, `оплата по результату`.
3a. **Жёсткий стоп-лист** (`drop_words`, config) — такие вакансии выбрасываются совсем: `военнослужащ`, `по контракту`, `беспилотн`, `вахт`.
   `[ДОБАВЛЕНО]` Иначе топ по ЗП занимают армейские контракты от 3 млн ₽ и вахтовые вакансии из других регионов.
4. **Зарплата.** Порог **40 000 ₽**.
   - `salary_from >= 40000` → проходит
   - `salary_from` пусто и `salary_to >= 40000` → проходит
   - оба пусты → `salary_unknown`, **оставляем** (идут в топ с пометкой)
   - иначе → отбрасываем
5. **Исключения работодателей** по названию компании (config, пусто по умолчанию).

---

## 7. Ранжирование

| Режим | Сортировка |
|---|---|
| По дате | `published_at` desc |
| По ЗП | `salary_from` desc, пустые **в конец** |
| По близости | см. ниже |

**По близости** — по координатам, а не по тексту.

1. Если у вакансии есть `lat`/`lng` и в config задан `home.lat`/`home.lng` — считаем расстояние по haversine, ближние первыми.
2. Нет координат, но в тексте адреса/названия есть округ: «Кировский» → раньше, «Центральный» → следом.
3. Остальной Омск.
4. Удалёнка — всегда в конце, даже если координаты близко.

`[ИСПРАВЛЕНО]` Раньше близость определялась только по тексту округа. На живой выгрузке округ не нашёлся ни у одной из 689 вакансий (`address` у SuperJob — просто «Омск»), режим вырождался в сортировку по дате. Координаты есть у части вакансий SuperJob и у trudvsem (`addresses[0].lat/lng`), поэтому сортировка теперь по ним. `home` по умолчанию — центр Омска; владелец меняет под себя.

---

## 8. Бот (aiogram 3)

- Токен: `BOT_TOKEN` из окружения, `.env` не коммитить.
- `/start` — краткая подсказка.
- `/top` — inline-кнопки «По дате» / «По ЗП» / «По близости». Топ-10 одним сообщением:
  ```
  1. Монтажник строительных лесов — КХМ Арктик
     180 000 ₽ · Омск · 25.11
     https://omsk.superjob.ru/vakansii/...
  ```
- `/subscribe` — включает подписку, `/unsubscribe` — выключает.
- 4096 символов на сообщение — режем по 8 вакансий.
- «Показать ещё» — следующие 10.

---

## 9. Планировщик

`APScheduler` (`AsyncIOScheduler`) в том же loop, что aiogram.

- Интервал 48 часов, первый запуск при старте.
- Дайджест = вакансии, которых нет в `sent` для этого `chat_id`.
- Новых нет — **молчим**.
- После успешной отправки пишем в `sent`.

### 9.1 Отказоустойчивость сбора (добавлено 28.11.2026)

Причина разбора: на Amvera `/refresh` падал с исключением, база оставалась
пустой и бот у всех показывал «по твоим фильтрам пусто». Виновник — вызовы
площадок шли без `try/except`, поэтому 403 или таймаут **одного** источника
отменял весь прогон, включая уже скачанные данные.

- `fetch_raw` больше не бросает: SuperJob (офис + удалёнка), trudvsem и hh
  собираются каждый в своём `try/except`, ошибка кладётся в
  `RawBundle.errors[source]`, остальные источники пишутся в базу.
- `refresh` сохраняет вакансии по одной в `try/except`: битая строка
  (например `NOT NULL` на новом поле) не роняет прогон, их число уходит в
  `stats["broken"]`.
- Каждый прогон пишется в таблицу `runs` (`started_at`, `finished_at`,
  `fetched`, `relevant`, `fresh`, `total`, `sources` JSON, `error`) — раньше
  таблица существовала, но была пуста.
- Один прогон за раз: `asyncio.Lock` в `bot/app.py` — автосбор на старте,
  планировщик и `/refresh` не выкачивают площадки параллельно.
- `ensure_database`: если при старте база пуста, сбор стартует через 10 с и
  повторяется до 3 раз (пауза 60 с). Без этого первые сутки после деплоя бот
  отвечал «пусто», потому что планировщик срабатывает только в 09:00.
- Админ-диагностика: `/refresh` возвращает счётчики по площадкам и `⚠️` с
  текстом ошибки каждого источника; `/stats` — файл базы, всего вакансий,
  разбивку по источникам, пользователей, донаты и итог последнего сбора.
- `persistence_warning(path)` предупреждает, когда `JOBHUNT_DB` вне `/data/`:
  Amvera собирает образ по `amvera.yml` и не применяет `ENV` из `Dockerfile`,
  поэтому без переменной база живёт в каталоге приложения и стирается при
  каждом деплое.
- Пустая выдача различает две ситуации: база пуста → «База пока пустая»
  (фильтры ни при чём), база полна, но совпадений нет → совет снизить ЗП или
  добавить сферы.

---

## 10. Схема проекта

```
omsk-job-hunt/
├── SPEC.md
├── config.yaml
├── .env            # SUPERJOB_KEY, BOT_TOKEN — не коммитить
├── .env.example
├── requirements.txt
├── src/jobhunt/
│   ├── __init__.py
│   ├── config.py            # yaml + env, валидация
│   ├── db.py                # schema, upsert, mark_sent, get_unsent
│   ├── superjob.py          # клиент API, пагинация по 40, паузы
│   ├── trudvsem.py          # клиент открытых данных
│   ├── hh.py                # клиент выдачи hh.ru (JSON из HH-Lux-InitialState)
│   ├── normalize.py         # raw JSON -> запись, единая схема
│   ├── filters.py           # география, опыт, стоп-слова, зарплата
│   ├── render.py            # общий текст: деньги, дата, место, расстояние
│   ├── ranker.py            # by_date / by_salary / by_distance
│   ├── pipeline.py          # fetch -> normalize -> filter -> upsert -> rank
│   ├── cli.py               # python -m jobhunt.cli top --by salary
│   ├── bot/
│   │   ├── app.py           # Bot, Dispatcher, polling + подъём HTTP-сервера
│   │   ├── handlers.py      # /start, /top, callback top:/more:
│   │   ├── keyboards.py     # три режима + «показать ещё»
│   │   └── messages.py      # HTML-рендер, по 8 вакансий на сообщение
│   └── web/
│       ├── server.py        # aiohttp: /healthz, /miniapp/, meta.json
│       ├── meta.py          # справочники шторки из тех же словарей, что и клавиатуры
│       └── static/          # index.html, app.js, styles.css — без сборки
└── tests/
    ├── fixtures/superjob_omsk.json
    ├── fixtures/trudvsem_omsk.json
    ├── test_normalize.py
    ├── test_filters.py
    └── test_ranker.py
```

`requirements.txt` для M1: `pyyaml` + `pytest`. HTTP и SQLite — на стандартной библиотеке (`urllib`, `sqlite3`), чтобы не зависеть от колёс под Python 3.15. Асинхронный стек (`aiogram`, `apscheduler`) добавляется в M2–M3.

---

## 11. config.yaml

```yaml
superjob:
  base_url: "https://api.superjob.ru/2.0"
  key_env: SUPERJOB_KEY
  page_size: 40
  delay_ms: 300

trudvsem:
  base_url: "https://opendata.trudvsem.ru/api/v1"
  region: "5500000000000"
  max_records: 150

search:
  town_omsk: 17
  remote_keywords: [помощник, оператор, младший, стажёр, junior, поддержка]

filter:
  salary_min: 40000
  keep_unknown_salary: true
  allowed_experience: [Без опыта, Не имеет значения, От 1 года]
  stop_words: [продаж, холодные звонки, колл-центр, call-центр, взыскан, телемаркетинг, без оплаты, оплата по результату]
  exclude_companies: []

rank:
  home_districts: [Кировский, Центральный]
  top_n: 10

bot:
  token_env: BOT_TOKEN
  digest_hours: 48
```

---

## 12. Тесты

Фикстуры — реальные ответы API, сохранённые в файлы. Тесты работают **без сети**.

Обязательно покрыть:
- `payment_to = 0` читается как «не указана», а не как ноль;
- вакансия только с `payment_from`, только с `payment_to`, без зарплаты;
- без зарплаты → `salary_unknown`, не выброшена;
- `experience.id == 3` («От 3 лет») отброшена, `1` и `2` — остались;
- стоп-слово → `red_flags` содержит его, вакансия осталась;
- удалёнка из другого города прошла, офис из Новосибирска — нет;
- `by_salary` ставит пустые в конец;
- повторный прогон не отдаёт уже отправленное;
- ключи `superjob:123` и `trudvsem:123` не конфликтуют.

Отказоустойчивость сбора (28.11.2026):

- 403 одного источника не отменяет прогон: остальные пишутся в базу, ошибка
  видна в `stats["errors"]` и в итоге `/refresh`;
- если упали все площадки — `refresh` всё равно возвращает статистику и не
  бросает;
- одна битая строка не мешает сохранить остальные (`stats["broken"]`);
- прогон пишется в `runs`, `last_run()` отдаёт свежую запись, старые таблицы
  `runs` достраиваются колонками;
- пустая база на старте запускает `ensure_database`, заполненная — нет;
- `persistence_warning` молчит для `/data/...` и `:memory:`, ругается на
  относительный путь;
- пустая выдача: «база пуста» и «не подошло под фильтры» — разные тексты.

---

## 13. Этапы

| Этап | Результат | Условие перехода |
|---|---|---|
| M0 | ключ SuperJob проверен | `/vacancies/` отдаёт JSON — **закрыт 26.11.2026** |
| M1 | `python -m jobhunt.cli top` печатает 10 вакансий | 80 тестов зелёные, живой прогон 556 вакансий — **закрыт 26.11.2026** |
| M2 | бот: `/top` с кнопками | роутер и сообщения покрыты тестами; живой запуск 26.11.2026 — **закрыт** |
| M3 | подписка + дайджест + дедуп | `sent` не даёт повторно отправить; без новинок молчит — **написан 26.11.2026**, 104 теста |
| M4 | «по близости» по координатам | ближние первыми, удалёнка в конце — **закрыт вместе с M1** |
| M5 | hh.ru без Playwright | third source: 280+ вакансий за прогон, отказ hh не роняет сбор — **закрыт 28.11.2026**, 276 тестов |
| M6 | сбор не зависит от одного источника + диагностика | `/refresh` падает на Amvera → база пустая: источники изолированы, есть `/stats`, автосбор пустой базы, история прогонов — **закрыт 28.11.2026**, 306 тестов |
| M7 | Mini App, фаза A: HTTP-сервер и каркас шторки | `/healthz` и `/miniapp/` отдаются тем же процессом, что и polling; отказ порта не роняет бота — **написан 28.11.2026**, 338 тестов |
| M8 | Mini App, фаза B: сохранение настроек из шторки | `sendData` → `web_app_data` → `user_settings`; битый payload не ломает бота |

---

## 14. Риски

| Риск | Что делаем |
|---|---|
| SuperJob режет бесплатный тариф по лимиту запросов | один прогон в 2 дня, паузы 300 мс, логировать 429 |
| `count` больше 40 молча обрезается | пагинация строго по 40, условие остановки — `more == false` |
| Малый объём «без опыта» по Омску | добираем «От 1 года» и trudvsem |
| Компьютер спит | первый релиз на ПК; деплой позже |
| Python 3.15 слишком новый, колёса aiogram/pydantic могут не поставиться | проверить `pip install` на M1; при проблемах — venv на 3.12 |
| Зарплата неизвестно до/после НДФЛ | не пересчитываем, помечаем как есть |
| Площадка не пускает IP Amvera (403) | источники изолированы: остальные пишутся в базу; текст ошибки виден в `/refresh` и `/stats`; для hh есть `HH_PROXY`, любой источник можно отключить в `config.yaml` |
| База вне `/data` стирается при деплое | `persistence_warning` в логах и в `/stats`; переменные задаются в панели Amvera, `ENV` из `Dockerfile` платформа не читает |
| После деплоя база пустая до 09:00 | `ensure_database` запускает сбор через 10 с после старта, до 3 попыток |
| Планировщик и ручной `/refresh` выкачивают площадки дважды | один прогон за раз через `asyncio.Lock` |
| HTTP-сервер шторки не поднял порт (занят, нет прав) | `start_webapp` ловит `OSError`, пишет ошибку и возвращает `None`: polling продолжается, бот жив |
| Telegram кэширует страницу шторки | `Cache-Control: no-store` на разметке и `meta.json`; в фазе B — версия в query адреса кнопки |
| Провайдер режет `api.telegram.org` (бот жив, но глух) | `TELEGRAM_PROXY`: база Bot API через свой reverse-proxy (Cloudflare Worker), см. раздел 16 |
| Reverse-proxy дублирует долгий запрос → 409 Conflict | короткий опрос `polling_timeout=0` + `poll_delay` (`ThrottledSession`): замеры и лимит запросов в разделе 16 |

---

## 15. Telegram Mini App (фаза A, 28.11.2026)

Шторка настроек вместо четырёх шагов в чате. Фаза A — транспорт и каркас:
страница открывается, справочники приходят с сервера. Сохранение настроек —
фаза B.

### 15.1 Почему aiohttp в том же процессе

Бот живёт на long polling, но Telegram открывает Mini App только по HTTPS, а
Amvera выдаёт домен на `containerPort`. Второй проект под статику — лишний
деплой и CORS, поэтому HTTP-сервер поднят рядом с polling: `web.AppRunner` +
`TCPSite("0.0.0.0", port)` с `handle_signals=False`, чтобы не перехватывать
сигналы у aiogram. `aiohttp` уже стоит как зависимость aiogram, в
`requirements.txt` закреплён явно.

### 15.2 Маршруты

| Метод | Путь | Ответ |
|---|---|---|
| GET | `/healthz` | `{"ok": true}` — без обращения к базе и диску |
| GET | `/miniapp` | 301 на `/miniapp/` |
| GET | `/miniapp/` | `index.html` |
| GET | `/miniapp/meta.json` | справочники фильтров |
| GET | `/miniapp/{name}` | `app.js`, `styles.css` — только из белого списка |

Заголовки: `Cache-Control: no-store`, `X-Content-Type-Options: nosniff`,
`Referrer-Policy: no-referrer`, CSP с разрешённым `https://telegram.org`.
Конкретные пути регистрируются раньше `{name}`, иначе их перехватит динамика.

### 15.3 meta.json — один источник правды

`web/meta.py` собирает мету из `SPHERES` (filters.py), `STOP_GROUPS` и
`LOCATIONS` (bot/prefs.py), `SALARY_CHOICES` (bot/keyboards.py). Regex-паттерны
сфер наружу не отдаются — только ключ и подпись. Границы слайдера зарплаты:
30 000–150 000 ₽ с шагом 5 000, прежние фиксированные варианты остаются
быстрыми пресетами. Тест сверяет ключи меты со словарями бота.

### 15.4 Порт и отказоустойчивость

`resolve_port`: `WEBAPP_PORT` → `PORT` (задаёт Amvera) → `port` из
`config.yaml` → 80; невалидное значение отбрасывается с предупреждением.
`start_webapp` ловит `OSError` (порт занят, нет прав) и возвращает `None` —
polling продолжается. `stop_webapp(None)` — no-op, вызывается в `finally`
после `poll_forever`. Публичный адрес задаётся `WEBAPP_URL`: он известен
только на хостинге, поэтому переменная важнее `config.yaml`.

### 15.5 Что проверено

- 23 теста сервера: маршруты и типы ответов, белый список статики, отказ на
  traversal, отсутствие regex в мете, кириллица в JSON, заголовки,
  `resolve_port`, подъём на реальном порту с живым HTTP-запросом, поведение
  при занятом порте;
- 7 тестов конфига: дефолты, блок `webapp:`, нормализация пути, приоритет
  `WEBAPP_URL`, отбрасывание мусорного порта;
- локальный смоук: все маршруты отдают 200, неизвестный файл — 404.

### 15.6 Фаза B (следующая)

`Telegram.WebApp.sendData(payload)` → `message.web_app_data` → валидация →
`save_user_settings`. Кнопка `InlineKeyboardButton(web_app=WebAppInfo(url))`
появится в главном меню, когда `WEBAPP_URL` задан. Там же — личная геолокация
(колонки `lat`/`lng` в `user_settings`) и расчёт расстояния от дома
пользователя, а не от центра Омска.

---

## 16. Транспорт Telegram через reverse-proxy (M13, 30.11.2026)

### 16.1 Зачем

Провайдер мобильного интернета режет `api.telegram.org`: бот на телефоне жив, но
в логе бесконечный `ClientConnectorError … api.telegram.org:443` — до Telegram он
не доходит. Обход: свой Cloudflare Worker, проксирующий Bot API.

### 16.2 Reverse-proxy, а не CONNECT

Worker отвечает на `GET/POST /bot<token>/<method>` и сам ходит в Telegram. Это
**не** CONNECT-туннель: `AiohttpSession(proxy=…)` с таким адресом не работает —
aiohttp туннелирует `api.telegram.org:443`, а воркер на CONNECT отвечает 400
(проверено `curl -x`). Поэтому подменяется **база API**:

```python
AiohttpSession(api=TelegramAPIServer.from_base(base))
```

`base` берётся из `TELEGRAM_PROXY`: `Settings.telegram_proxy` →
`normalize_api_base` (только http(s), хвостовой слэш срезается, мусор → `None` и
предупреждение в лог, работа напрямую). Переменная пуста — поведение прежнее.

### 16.3 Сеть гостя: настоящий виновник задержек — DNS и IPv6

Первые замеры (п. 16.4) снимались на больном госте и потому врали: каждый запрос
бота шёл 5–10 с. Дело оказалось не в воркере, а в proot-госте:

| проверка | до починки | после |
|---|---|---|
| `getent ahostsv4 <worker>` | 184 мс | 184 мс |
| `getent ahostsv6 <worker>` | 185 мс | 185 мс |
| `getent ahosts <worker>` (A+AAAA сразу) | **5 253 мс** | **418 мс** |
| `curl -4 <worker>/bot<token>/getMe` | 802 мс | — |
| `curl` (авто, тот же URL) | **10 831 мс** | **1 003 мс** |
| `/proc/net/if_inet6` | пуст (IPv6 нет) | пуст |

Две независимые поломки:

1. **DNS.** glibc шлёт A и AAAA с одного сокета, мобильный провайдер (DPI/NAT)
   один из ответов теряет, резолвер ждёт 5 с и повторяет. Отсюда ровно ~5 с на
   каждом запросе и «плавающие» 60-секундные таймауты aiogram.
   Лечение: `options single-request-reopen` в `/etc/resolv.conf`.
2. **IPv6.** Маршрута нет, но DNS отдаёт AAAA, и клиент сначала ломится по IPv6
   (~10 с), потом по IPv4. Заодно повторный запрос уезжает в Telegram вторым
   `getUpdates` → 409. Лечение: `precedence ::ffff:0:0/96  100` в `/etc/gai.conf`.

Обе правки делает идемпотентный `scripts/phone/fix-guest-network.sh` (бэкапы
кладёт рядом, в конце печатает контрольный замер). Он встроен в провижининг:
`provision.ps1` отправляет его в payload, `bootstrap-phone.sh` запускает после
`setup-container.sh` (маркер `step-04b-guest-network-fixed`). Пересобрал rootfs —
просто выполни скрипт ещё раз.

Побочный эффект шторма 409: Telegram на время перестаёт отвечать на запросы с этим
токеном — `getMe` висит до таймаута, тогда как неверный токен получает 401 за
0.36 с (воркер и Cloudflare здоровы). Отпускает само. Вывод: долбить `getUpdates`
нельзя, это не бесплатная диагностика.

### 16.4 Long poll через воркер ломается: замеры

Замеры после починки сети гостя (п. 16.3) — `curl -w '%{time_total}'` с ПК и
aiogram-зонд `scripts/phone/diag/probe-longpoll.sh` из гостя:

| запрос | результат |
|---|---|
| `getMe` | 200, 0.36–0.89 с |
| `getUpdates?timeout=0/1` | 200, 0.12–0.5 с |
| `getUpdates?timeout=3` | **409 через ~4.6 с** |
| `getUpdates?timeout=10` | **409 через 5.2–5.4 с** |
| `getUpdates?timeout=30` | **409 через 4.1–6.4 с** |

Конфликт прилетает на ~4.5 с независимо от `timeout`: запрос, который живёт
дольше, воркер дублирует, Telegram видит два `getUpdates` и отвечает 409.
Настоящий long poll (30 с) через этот воркер невозможен — конфликтует каждый
запрос, и бот не получает апдейты вовсе.

### 16.5 Рабочий режим: короткий опрос с паузой

- `polling_timeout` (`TELEGRAM_POLLING_TIMEOUT`, `bot.polling_timeout` в
  `config.yaml`) — `timeout` метода `getUpdates`; `0` значит «отвечать сразу».
  aiogram отбрасывает falsy-поле из формы, а HTTP-таймаут сессии (60 с) не
  меняется: таймаут метода и таймаут запроса — разные вещи;
- `poll_delay` (`TELEGRAM_POLL_DELAY`, `bot.poll_delay`) — пауза между опросами,
  `ThrottledSession` выдерживает её только для `GetUpdates`. Без паузы вышло бы
  2–3 запроса в секунду и дневной лимит Worker (100 000 запросов) сгорал бы за
  полдня; с паузой 2.5 с — около 35 000 в сутки.

По умолчанию `polling_timeout=30`, `poll_delay=0` — обычный long poll, как на
Amvera. На телефоне стоит `0` и `2.5` (`scripts/phone/set-telegram-proxy.ps1`).

409 не роняет бота: диспетчер aiogram ловит `TelegramConflictError`, ждёт ~5 с и
пробует снова (в логе — `Failed to fetch updates`). `poll_forever` по-прежнему
переживает только сетевые сбои. Несколько 409 в первые ~40 с после старта —
норма: пул соединений aiohttp ещё холодный (DNS+TLS), часть запросов переваливает
за порог дублирования. После прогрева запрос идёт 0.12–0.5 с и конфликты
прекращаются — так и было на замере: 5 конфликтов в первую минуту, затем ноль при
`conn-errors=0`.

### 16.6 Что проверено

- `getMe`, `getUpdates?timeout=0`, `sendMessage` (алерт watchdog) через воркер —
  200; `api.telegram.org` напрямую с телефона — `000`;
- `fix-guest-network.sh` на телефоне: `getent ahosts` 5 253 → 418 мс, `curl` к
  прокси 5.8 с → 1.0 с, `getMe` из гостя трижды подряд 818–885 мс;
- тесты базы API: дефолт без `TELEGRAM_PROXY`, база воркера, нормализация слэша и
  пробелов, мусор → дефолт с предупреждением;
- тесты polling: `poll_forever` передаёт `polling_timeout`, пауза действует
  только на `GetUpdates` и по умолчанию выключена, `parse_seconds` отбрасывает
  мусор и отрицательные;
- деплой на телефон: 370 тестов, маркер `dep-05-net-ok-302`, `Start polling` →
  `Run polling for bot @omwork_bot` через 0.54 с (до починки DNS — 60 с и
  таймаут), `diag/verify-proxy.sh --alert`: `conn-errors=0`, `alert-sent`.

### 16.7 Что осталось

Починить воркер: на запрос дольше ~4.5 с он шлёт второй `fetch` (убрать
дедлайн/повтор, прокидывать `AbortSignal` клиента). Тогда заработает long poll и
можно вернуть `-PollingTimeout 30 -PollDelay 0`: ~2 880 запросов в сутки вместо
35 000 и мгновенный отклик вместо задержки до 2.5 с. Проверять починку зондом
`diag/probe-longpoll.sh` — строка `timeout=30 delay=0` должна дать `ok`, а не
`TelegramConflictError`.
