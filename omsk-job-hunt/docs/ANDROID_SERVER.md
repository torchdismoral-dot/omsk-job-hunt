# Сервер бота на телефоне (Termux + Debian bookworm в proot)

Бот jobhunt может жить не на Amvera, а на Android-телефоне. Нативная сборка в
Termux — тупик (Python 3.14 в репозитории Termux новее, чем поддерживает PyO3 ≤
0.13, `ld.lld` на старых Snapdragon сегфолтится), поэтому приложение крутится в
**Debian bookworm под proot**: там python 3.11 и готовые wheels pydantic-core.
Провижининг полностью автоматизирован по USB через adb (`scripts/phone/provision.ps1`).

## Архитектура

```
ПК (Windows)                              Телефон (Android 7+, arm64)
provision.ps1                             Termux
  ├─ adb install Termux + Termux:Boot       └ bash n.sh  (одна строка через input text)
  ├─ serve.py на 127.0.0.1:8765 ──►            ├ pkg install proot curl ...
  │    (adb reverse tcp:8765)                  ├ debian-bookworm-rootfs.tar.gz (~48 МБ)
  │    отдаёт: n.sh, app.tar.gz, env,          ├ ~/debian-rootfs (tar, umask 022)
  │    rootfs, jobhunt.db, fsm.db              ├ ~/enter-debian.sh (proot -b ...)
  ◄── GET /log/<шаг> ───────────────────       ├ setup-container.sh: apt(mephi), venv py3.11,
  └─ читает logs/progress.log + скриншоты         pip install, ~/jobhunt-data
                                                └ ~/.termux/boot/start-bot-debian.sh
                                                   (автозапуск после ребута)
```

- `serve.py` слушает только 127.0.0.1; телефон приходит на него через
  `adb reverse`, т.е. артефакты и `.env` с секретами не покидают USB.
- Код приложения (`src/`, `main.py`, `config.yaml`, `requirements.txt`)
  уезжает на телефон одним `app.tar.gz`.
- Rootfs берётся с Docker Hub (`library/debian:bookworm`) одним слоем —
  ghcr.io, откуда proot-distro качает рутфсы, из РФ недоступен.
- Базы `jobhunt.db`/`fsm.db` кладутся в `~/jobhunt-data` (в госте —
  `/root/jobhunt-data`). Setup **не перезаписывает** их при повторных запусках.
- `WEBAPP_ENABLED=0` в phone-`.env`: Mini App шторка отключена, т.к. публичного
  HTTPS-адреса у телефона нет (см. `src/jobhunt/config.py::parse_webapp`).
- `requirements.txt` держит `aiogram>=3.20,<3.32`: с 3.32 `rich_text_union`
  не импортируется на python 3.11 (unhashable FailFast в typing.Union).

## Быстрый старт

1. Телефон: Настройки → О телефоне → 7 тапов по «Номер сборки» → включается
   режим разработчика; там же включи «Отладка по USB».
   **Xiaomi/MIUI:** там же включи «Установка через USB» (без неё adb install
   вернёт `INSTALL_FAILED_USER_RESTRICTED`; для включения MIUI требует
   Mi-аккаунт и интернет на телефоне).
2. Подключи кабель (режим USB «Передача файлов»), подтверди RSA-ключ на экране.
3. Подключи телефон к Wi-Fi (adb не умеет вводить пароль от сети).
4. Разблокируй экран и не блокируй до конца провижининга.
5. На ПК из корня репозитория:

   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\phone\provision.ps1
   ```

6. Дождись `== ГОТОВО` (10–20 минут: скачать rootfs + apt/pip в госте). Прогресс
   виден в консоли и в `scripts/phone/logs/progress.log`.
7. MIUI вручную (adb это не всегда может): Настройки → Приложения →
   Все приложения → Termux → **Автозапуск = вкл**, Контроль расхода батареи =
   «Нет». То же для Termux:Boot.
8. Проверка: напиши боту `/stats` в Telegram.

## Повседневные команды

| Задача | Команда |
|---|---|
| Статус, скриншот, лог бота | `powershell -File scripts\phone\status.ps1` |
| Перезапустить бота | Termux: `bash ~/jobhunt-app/start-bot-debian.sh` |
| Зайти в Debian | Termux: `~/enter-debian.sh` |
| Бэкап баз на ПК (по USB) | Termux: `bash ~/jobhunt-app/backup.sh` (нужен запущенный `serve.py` + `adb reverse`; копии всегда падают в `~/backup`) |
| Обновить код бота | `powershell -File scripts\phone\deploy.ps1 -Message "что меняем"` (соберёт, перенесёт, перезапустит, проверит polling) |
| Перезапустить бота без нового кода | `powershell -File scripts\phone\deploy.ps1 -Restart` |
| Прогнать тесты в прод-среде (py3.11) | `powershell -File scripts\phone\test-on-phone.ps1` (или `-Filter "webapp"`) |
| Лог бота | `status.ps1` или в Termux: `tail -f ~/debian-rootfs/root/jobhunt/bot.log` |

## Деплой и тесты одной командой

`deploy.ps1` заменяет ручные `adb push` + `input text` + `cat`:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\phone\deploy.ps1 -Message "починил дайджест"
```

Что происходит: тесты на ПК (красное не уезжает) → `payload/deploy.tar.gz`
(`src/`, `main.py`, `config.yaml`, `requirements.txt`, без `__pycache__`) →
`serve.py` + `adb reverse` → пуш `deploy.sh` → одна строка в Termux → телефон
сам тянет архив, распаковывает поверх `/root/jobhunt`, при изменении
`requirements.txt` ставит зависимости в venv, перезапускает бота и докладывает
маркерами `dep-00…dep-05, DONE` в `logs/progress.log`. Успех = «Start polling»
после последнего стартового маркера `=== ... start ===` в логе бота (маркер
пишет `start-bot-debian.sh`, иначе polling прошлого запуска дал бы ложный
успех). Провал = скриншот + хвост лога + `exit 1`.

- `-Restart` — только перезапуск: маркер `/sdcard/Download/deploy-restart`,
  архив не собирается и не тянется.
- `-SkipTests`, `-NoType`, `-TimeoutSec` — как в `provision.ps1`.
- Минута тишины после ввода = инжект не дошёл: скрипт повторяет ввод один раз.
- `test-on-phone.ps1` гоняет pytest ВНУТРИ гостя (python 3.11 + боевой aiogram):
  кладёт `tests/`, `conftest.py`, `pytest.ini` и `src/` в `/sdcard/jhtests`
  (`src/` обязателен: тест шторки ищет статику относительно корня тестов),
  отчёт уезжает в `scripts/phone/logs/tests-<время>.log`.

Инжект `input text` остаётся самым хрупким звеном (нужен разблокированный
экран и Termux на переднем плане). Полный уход от него — через Termux
RUN_COMMAND intent (`allow-external-apps=true`), это бэклог M12.1.

## Watchdog и бэкапы

- `watchdog.sh` — демон живучести: цикл 5 минут, лог
  `/sdcard/Download/jobhunt-watchdog.log` (pid бота или DEAD, заряд и
  температура батареи, MemAvailable). Бот мёртв → перезапуск через
  `start-bot-debian.sh`; две неудачи подряд → сообщение админу через бота
  (нужны `BOT_TOKEN` и `ADMIN_ID` в гостевом `.env`). Ручная проверка канала:
  `bash ~/jobhunt-app/watchdog.sh --alert-test` (при недоступном Telegram
  в лог уйдёт `alert-failed` — это штатно). Батарея на MIUI из Termux
  недоступна (sysfs закрыт по правам) — в логе будет `bat ?% ?`; чтобы
  цифры появились, поставь приложение Termux:API и пакет `termux-api`.
- Watchdog пропускает циклы, пока свеж (`<10` мин) `/sdcard/Download/deploy-lock`:
  деплой сам убивает и поднимает бота, второй экземпляр дал бы 409 Conflict.
- `backup-db.sh` — ежедневный бэкап в 03:00 (дёргает watchdog) или вручную:
  консистентный снимок `jobhunt.db` и `fsm.db` через sqlite backup API (не
  мешает WAL и живому боту) → `/sdcard/Download/backup/`, ротация «7 последних»,
  проверка `PRAGMA integrity_check` копии.
- SQLite в `db.py` работает в WAL с `busy_timeout=5000`: база переживает
  внезапное обесточивание, читатели не блокируют запись.
- `deploy.sh` каждый деплой синхронизирует скрипты `~/jobhunt-app`
  (`start-bot-debian.sh`, `watchdog.sh`, `backup-db.sh`), маркеры `dep-00b-*`.

## Ручной ввод (если input text не сработал)

Открой Termux и вставь одну строку:

```
pkg i -y curl; curl -s http://127.0.0.1:8765/n.sh -o n.sh; bash n.sh
```

Предварительно на ПК должны работать `serve.py` и `adb reverse`
(`provision.ps1 -NoType` делает всё до этого шага и не печатает в терминал).

## Troubleshooting

| Симптом | Причина / лечение |
|---|---|
| `unauthorized` в `adb devices` | Не подтверждён RSA-ключ на экране телефона |
| `INSTALL_FAILED_USER_RESTRICTED` | MIUI: включи «Установка через USB» в настройках разработчика (нужен Mi-аккаунт и интернет на телефоне); иначе ставь APK руками из Проводника (Download) |
| В терминал приезжает искажённый текст / съедается первый символ | Активная IME (Gboard) коверкает инжект `input text`. provision.ps1 сам гасит IME на время ввода и возвращает в финале. Жертвенный префикс `X;` обязателен: MIUI съедает первый токен |
| Команда ушла в Google-поиск вместо Termux | После ребута foreground-приложение — не Termux. Подними его: `adb shell monkey -p com.termux -c android.intent.category.LAUNCHER 1`, тапни в терминал |
| proot: пути гостя ломаются, `execve` ведёт в хост | Termux инжектит `libtermux-exec.so` через `LD_PRELOAD`, он переписывает пути в `execve`. Входить только через `~/enter-debian.sh`, внутри которого `env -u LD_PRELOAD proot ...` |
| `tar` падает на hardlink'ах, рутфс распакован наполовину | Android не даёт `link()` (EPERM). Распаковывать с `--exclude='usr/bin/perl5.36.0' --exclude='usr/bin/uncompress'` (это hardlink-дубли) |
| Всё из рутфса стало 700/600, `Permission denied` | Android-umask 077. Перед `tar` делать `umask 022` |
| `ImportError ... rich_text_union / unhashable type: 'FailFast'` | aiogram ≥ 3.32 на python 3.11. Держи пин `aiogram<3.32` (в requirements.txt и в payload) |
| `sqlite3.OperationalError: unable to open database file` | В `.env` хостовые пути Termux (`/data/data/com.termux/...`), а в госте home = `/root`. setup-container.sh делает sed-замену префикса на `/root/` |
| pidfile мёртвый, а бот живой (или два бота и 409) | proot-обёртка умирает после fork; в pidfile пишут pid python'а (`pgrep -f 'venv/bin/python main.py'`), start-bot-debian.sh это делает |
| `apt` не работает из РФ | В setup-container.sh прописан mirror `mirror.mephi.ru/debian` |
| `CANNOT LINK EXECUTABLE "curl": ... SSL_set_quic_tls_early_data_enabled` | Прерванный pkg upgrade оставил libcurl новее openssl. Лечение: скачать с ПК `openssl_<ver>_aarch64.deb` из pool/main/o/openssl репозитория Termux, `adb push` в /sdcard/Download, в Termux `dpkg -i` (на вопрос о conffile — N), затем `pkg upgrade -y` |
| Тишина после ввода, нет `step-00` | Экран заблокирован или фокус не в Termux: разблокируй (`input keyevent 224`), смахни локскрин, тапни в терминал |
| `FAIL:pkg-install` | Нет Wi-Fi/интернета на телефоне |
| Бот умер после ребута | Не включён автозапуск Termux в MIUI (см. шаг 7); открой приложение Termux:Boot один раз вручную |
| Бот есть, но 409 Conflict в логе | Одновременно работает копия на Amvera — останови контейнер там |
| «Telegram недоступен» в логе бота, остальные сайты открываются | Провайдер режет `api.telegram.org` по всей сети: проверь с ПК `curl https://api.telegram.org/`. Бот ретраит сам и оживает без вмешательства; деплой в этом случае печатает маркер `dep-05-net-bad` и предупреждение |
| `phantom process` убивает бота (Android 12+) | `adb shell settings put global settings_enable_monitor_phantom_procs false` + `device_config` (provision делает сам) |

## Что где лежит

- ПК: `scripts/phone/payload/` — собранные артефакты (не в git),
  `scripts/phone/cache/` — APK, `scripts/phone/logs/` — прогресс, скриншоты,
  `logs/uploads/` — бэкапы с телефона.
- Телефон (Termux): `~/jobhunt-app/` — артефакты и pid, `~/jobhunt-data/` — базы,
  `~/debian-rootfs/` — корень Debian, внутри него `/root/jobhunt/` — код, venv,
  `.env`, `bot.log`; `~/enter-debian.sh` — вход в proot,
  `~/.termux/boot/start-bot-debian.sh` — автозапуск, `~/backup/` — локальные бэкапы.
