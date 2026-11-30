# OmWork — карьера в Омске

Telegram-бот поиска вакансий: SuperJob + «Работа России» + hh.ru, фильтры под новичка
без опыта, сферы, стоп-слова, личный порог зарплаты, дайджест и донаты через Telegram Stars.

## Локальный запуск

```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
cp .env.example .env          # вписать BOT_TOKEN и SUPERJOB_KEY
PYTHONPATH=src python -m jobhunt.bot.app
```

Проверки и обслуживание:

```bash
PYTHONPATH=src python -m pytest -q
PYTHONPATH=src python -m jobhunt.cli refresh    # собрать вакансии
PYTHONPATH=src python -m jobhunt.cli top --by salary
PYTHONPATH=src python -m jobhunt.cli stats
```

## Деплой на Amvera

1. Залей репозиторий на GitHub и подключи его в панели Amvera
   (или загрузи архив через вкладку «Файлы»).
2. Во вкладке **«Переменные окружения»** задай:

   | Переменная     | Значение                                   |
   |----------------|--------------------------------------------|
   | `BOT_TOKEN`    | токен от @BotFather                        |
   | `SUPERJOB_KEY` | ключ приложения SuperJob                   |
   | `ADMIN_ID`     | твой telegram user_id для уведомлений о донатах (необязательно) |

   `ADMIN_ID` из панели важнее значения в `config.yaml` — одноимённая переменная
   окружения перекрывает файл.

3. Включи **постоянный диск** (persistence) и примонтируй его в `/data`, затем добавь:

   | Переменная        | Значение            |
   |-------------------|---------------------|
   | `JOBHUNT_DB`      | `/data/jobhunt.db`  |
   | `JOBHUNT_FSM_DB`  | `/data/fsm.db`      |

   Без тома база вакансий и онбординг-состояния обнуляются при каждом деплое.

4. Сборка идёт по `requirements.txt`, запуск — по `amvera.yml`: `python main.py`.

### Как деплоить

Git-репозиторий лежит выше проекта (в `D:\CLAUDE CODE`), а Amvera требует
`amvera.yml` в корне репозитория. Поэтому деплой идёт из **`omwork/`** — это
отдельный репозиторий с тем же кодом, а корень остаётся источником правды:

```bash
.\scripts\sync_omwork.ps1 -Push -Message "Добавить коллектор hh.ru"
```

Скрипт зеркалит `src/`, `tests/`, `scripts/` и файлы конфигурации в `omwork/`
(секреты `.env` и локальные базы не трогает), затем коммитит и делает
`git push -f amvera master`. `omwork/` добавлен в `.gitignore` корня, чтобы
копия не попадала в основной репозиторий.

Проверить сбор после деплоя: отправить боту `/refresh` — он вернёт счётчики
`SuperJob: N, Trudvsem: N` и `Собрано с hh.ru: N`, а при блокировке площадки —
строку `⚠️ ...` с текстом ошибки. Полную картину базы даёт `/stats`.

`.env` на хостинг не нужен и не должен туда попадать — он в `.gitignore`.

## Сервер на телефоне (без хостинга)

Бот может жить на Android-телефоне: Termux + Debian bookworm в proot,
провижининг и деплой по USB целиком автоматизированы. Подробности,
troubleshooting и архитектура — в [`docs/ANDROID_SERVER.md`](docs/ANDROID_SERVER.md).

```powershell
powershell -ExecutionPolicy Bypass -File scripts\phone\provision.ps1      # первичная установка
powershell -ExecutionPolicy Bypass -File scripts\phone\deploy.ps1 -Message "..."  # обновить код
powershell -ExecutionPolicy Bypass -File scripts\phone\test-on-phone.ps1  # тесты в прод-среде (py3.11)
powershell -ExecutionPolicy Bypass -File scripts\phone\status.ps1         # диагностика
```

Команды на телефон идут через очередь `jhq` (`adb push` → демон в Termux),
поэтому экран может быть заблокирован, а раскладка клавиатуры не важна;
`-LegacyInject` у `deploy.ps1`/`test-on-phone.ps1` возвращает старый ввод
строки через `input text`.

## Переменные окружения

| Переменная        | По умолчанию  | Назначение                                  |
|-------------------|---------------|---------------------------------------------|
| `BOT_TOKEN`       | —             | токен бота, обязателен                      |
| `SUPERJOB_KEY`    | —             | ключ SuperJob API                           |
| `ADMIN_ID`        | —             | user_id для уведомлений о донатах           |
| `JOBHUNT_DB`      | `jobhunt.db`  | путь к базе вакансий                        |
| `JOBHUNT_FSM_DB`  | `fsm.db`      | путь к хранилищу состояний онбординга       |
| `JOBHUNT_CONFIG`  | `config.yaml` | путь к конфигу                              |
| `JOBHUNT_LOG_FILE`| `bot.log`     | файл лога; пустое значение — только stdout  |
| `HH_PROXY`        | —             | резидентный прокси для hh.ru: `http://user:pass@host:port` (не обязателен) |
| `TELEGRAM_PROXY`  | —             | база Bot API через reverse-proxy (Cloudflare Worker), если провайдер режет `api.telegram.org`; методы уходят на `<адрес>/bot<token>/<method>`. Это не CONNECT-прокси |
| `TELEGRAM_POLLING_TIMEOUT` | `30` | `timeout` метода `getUpdates`; `0` — отвечать сразу (нужно, когда reverse-proxy не держит долгий запрос) |
| `TELEGRAM_POLL_DELAY` | `0`  | пауза в секундах между опросами `getUpdates`: держит частоту запросов в лимите прокси |
| `WEBAPP_URL`      | —             | публичный HTTPS-адрес Mini App (шторка настроек), берётся из вкладки «Домены» |
| `WEBAPP_PORT`     | `80`          | порт HTTP-сервера шторки; локально удобнее `8080` |

Логи по умолчанию идут в **stdout** (их забирает платформа) и дублируются в `bot.log`,
если файл удаётся открыть.

## Mini App (шторка настроек)

Бот поднимает HTTP-сервер (`src/jobhunt/web/`) в том же процессе, что и long
polling: Amvera транслирует `containerPort: 80` в публичный HTTPS-домен, а
Telegram открывает Mini App только по HTTPS.

| Путь | Что отдаёт |
|---|---|
| `/healthz` | `{"ok": true}` — живость контейнера |
| `/miniapp/` | страница шторки (`index.html`, `app.js`, `styles.css`) |
| `/miniapp/meta.json` | справочники: локации, сферы, группы стоп-слов, границы ЗП |

`meta.json` собирается из тех же словарей, что и клавиатуры бота (`SPHERES`,
`STOP_GROUPS`, `LOCATIONS`, `SALARY_CHOICES`), поэтому подписи в чате и в
шторке не разъезжаются. Regex-паттерны сфер наружу не отдаются. Статика
раздаётся по белому списку: файл, которого нет в `PUBLIC_FILES`, не отдастся,
даже если лежит в каталоге.

Локально (Telegram требует HTTPS, поэтому смотрим просто в браузере):

```bash
WEBAPP_PORT=8080 python main.py     # Windows: $env:WEBAPP_PORT=8080; python main.py
# http://127.0.0.1:8080/healthz и http://127.0.0.1:8080/miniapp/
```

На Amvera задай `WEBAPP_URL` = адрес из вкладки «Домены» + `/miniapp/`. Пока
переменная пустая, сервер работает, а кнопка шторки в чате не показывается.
Если порт не освободился, сервер пишет ошибку в лог и **бот продолжает
работать** — шторка не критична для выдачи.

Фаза B включена: форма шлёт настройки боту через `Telegram.WebApp.sendData`
(нативная MainButton «Сохранить»), payload — JSON
`{v, location, spheres, stop_groups, min_salary}`. Бот (`bot/webapp.py`)
валидирует ключи по тем же словарям, кастомные стоп-слова не теряет, ЗП
зажимает в границы слайдера и пишет настройки тем же путём, что онбординг
(`db.save_user_settings`), отвечая итогом и топ-5 вакансий. Кнопка
«🪟 Настройки — шторка» появляется в главном меню только при непустом
`WEBAPP_URL`. Ограничение фазы B: форма стартует от дефолтов, а не от текущих
настроек пользователя (префилл не передаётся в статику осознанно).

### Статик-хостинг шторки (без сервера)

Если платформа с доменом недоступна, шторка живёт чистой статикой: каталог
`webapp-dist/` в репозитории — публичные файлы + `meta.json` + `_headers`
(CSP и прочие заголовки безопасности в формате статик-хостингов). Бэкенд для
сохранения настроек не нужен: `sendData` идёт через Telegram прямо в бота.

Деплой — GitHub Pages в отдельном публичном репозитории
`torchdismoral-dot/omsk-job-hunt-web` (основной репозиторий остаётся
приватным): адрес `https://torchdismoral-dot.github.io/omsk-job-hunt-web/`,
он же значение `WEBAPP_URL`. Публикация — одной командой: скрипт пересобирает
`webapp-dist` и пушит его в web-репозиторий:

```powershell
powershell -File scripts/sync_webapp_web.ps1
```

Netlify (`omsk-job-hunt.netlify.app`) оставлен запасным зеркалом: бесплатный
тариф Netlify внедряет в `index.html` свой бейдж-HUD, поэтому основным адресом
он не стал. У GitHub Pages нет поддержки `_headers`: файл публикуется, но в
заголовки ответа не превращается — CSP там держится только на совести статики.

После правки фильтров или разметки папку пересобрать:

```bash
python scripts/build_webapp_dist.py
```

Свежесть `webapp-dist/` сторожит `tests/test_webapp_dist.py`: забыл
перегенерировать — тесты красные.

## Источники вакансий

| Источник | Как берём | Настройка |
|---|---|---|
| SuperJob | официальный API, ключ `SUPERJOB_KEY` | `superjob:` в `config.yaml` |
| hh.ru | страница выдачи, JSON в `HH-Lux-InitialState` (API закрыт) | `hh:` в `config.yaml` |
| trudvsem | открытые данные без ключа | `trudvsem:` в `config.yaml` |

hh отключается одной строкой `hh: {enabled: false}` — сбор остальных площадок
продолжается. Фикстуру выдачи обновлять вручную: `python scripts/fetch_hh_fixture.py`.

Каждая площадка собирается **независимо**: 403, таймаут или битый JSON одного
источника не отменяют прогон — остальные записываются в базу, а причина отказа
показывается админу в итоге `/refresh` и в `/stats`.

## Если бот отвечает «пусто»

Сортировки «По дате / По ЗП / По близости» используют один и тот же фильтр,
поэтому пустой ответ всегда об одной из трёх причин. Диагностика по шагам:

1. **`/stats`** (только для `ADMIN_ID`) — покажет файл базы, сколько вакансий и
   по каким источникам, число пользователей и итог последнего сбора с ошибками.
2. **`/refresh`** — ручной сбор. В ответе будут счётчики по площадкам и `⚠️`
   напротив той, что не пустила.
3. Если `Всего вакансий: 0`, а ошибок нет — база просто ещё не собрана. При
   старте бот сам запускает сбор, когда видит пустую базу (не дожидаясь 09:00).
4. Если `/stats` ругается на `JOBHUNT_DB` — база лежит вне `/data` и будет
   стираться при каждом деплое. На Amvera переменные окружения задаются **в
   панели**, `ENV` из `Dockerfile` платформа не читает (сборка идёт по
   `amvera.yml`). Нужно: `JOBHUNT_DB=/data/jobhunt.db`,
   `JOBHUNT_FSM_DB=/data/fsm.db` и постоянный диск, примонтированный к `/data`.
5. Если вакансий много, но они не подходят под фильтры — текст ответа сам
   подскажет снизить ЗП или добавить сферы; в этом случае полезно сравнить с
   `По близости`/`По ЗП`: они дают то же самое, значит дело в настройках
   пользователя, а не в базе.

## Docker (альтернатива)

```bash
docker build -t omwork .
docker run -d --env-file .env -v omwork_data:/data omwork
```

Контейнер слушает не порт, а Telegram long polling, поэтому порты публиковать не нужно.
Данные монтируются в `/data`.

## Структура

```
src/jobhunt/        сбор, фильтры, рендер, CLI
src/jobhunt/bot/    aiogram-бот, онбординг, дайджест, донаты
src/jobhunt/web/    HTTP-сервер Mini App: статика шторки и meta.json
tests/              pytest
config.yaml         порог зарплаты, стоп-слова, сферы, time-настройки
```
