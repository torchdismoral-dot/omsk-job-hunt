#!/data/data/com.termux/files/usr/bin/bash
# Деплой нового кода бота на телефон (Debian proot). Запускается с ПК скриптом
# scripts/phone/deploy.ps1 одной строкой через adb; о каждом шаге докладывает
# на ПК через curl /log/<step> (serve.py + adb reverse), маркеры dep-*.
# Идемпотентный: повторный запуск безопасен.
set -u
umask 022
BASE=http://127.0.0.1:8765
APP="$HOME/jobhunt-app"
GUEST="$HOME/debian-rootfs/root/jobhunt"
BOTLOG=/sdcard/Download/jobhunt-bot.log

fetch() { local i; for i in 1 2 3 4 5 6; do curl -sf "$1" -o "$2" && return 0; sleep 5; done; return 1; }
log()  { local i; for i in 1 2 3; do curl -s "$BASE/log/$1" >/dev/null 2>&1 && return 0; sleep 3; done; echo "[termux] log-missed: $1"; }
die()  { log "FAIL:$1"; rm -f /sdcard/Download/deploy-lock; exit 1; }

log dep-00-start
# watchdog (M9) пропускает свои циклы, пока свеж замок деплоя: иначе он может
# поднять второго бота между нашим kill и start (409 Conflict)
touch /sdcard/Download/deploy-lock

# скрипты ~/jobhunt-app синхронизируются с ПК каждый деплой; mv, а не cp
# поверх: живой watchdog продолжает исполнять старый inode без глюков
for f in start-bot-debian.sh watchdog.sh backup-db.sh; do
  src="/sdcard/Download/$f"
  if [ -f "$src" ] && ! cmp -s "$src" "$APP/$f" 2>/dev/null; then
    cp "$src" "$APP/$f.tmp" && chmod +x "$APP/$f.tmp" && mv "$APP/$f.tmp" "$APP/$f" || die "sync-$f"
    log "dep-00b-synced-$f"
  fi
done
# venv/bin/python — симлинк на /usr/bin/python3.11 гостя: с хоста он битый,
# поэтому guard проверяем ВНУТРИ proot
"$HOME/enter-debian.sh" -c 'test -x /root/jobhunt/venv/bin/python' || die no-venv-run-provision

# режим перезапуска: deploy.ps1 -Restart кладёт маркер и не пересобирает архив
RESTART=0
if [ -f /sdcard/Download/deploy-restart ]; then
  RESTART=1
  rm -f /sdcard/Download/deploy-restart
  log dep-01-restart-mode
else
  fetch "$BASE/deploy.tar.gz" /sdcard/Download/deploy.tar.gz || die fetch-archive
  # src заменяем целиком: модули, удалённые в новой версии, не должны остаться
  rm -rf "$GUEST/src/jobhunt"
  tar xzf /sdcard/Download/deploy.tar.gz -C "$GUEST" || die untar
  [ -f "$GUEST/main.py" ] && [ -d "$GUEST/src/jobhunt" ] || die untar
  log dep-01-unpacked

  H=$(sha256sum "$GUEST/requirements.txt" | cut -d' ' -f1)
  OLD=$(cat "$APP/requirements.sha" 2>/dev/null || echo "")
  if [ "$H" != "$OLD" ]; then
    "$HOME/enter-debian.sh" -c "cd /root/jobhunt && venv/bin/pip install -q -r requirements.txt" \
      >>/sdcard/Download/deploy-pip.log 2>&1 || die pip
    echo "$H" > "$APP/requirements.sha"
    log dep-02-deps-updated
  else
    log dep-02-deps-same
  fi
fi

# Убиваем ВСЕ экземпляры бота (pidfile мог устареть после watchdog-рестартов),
# ждём выхода и добиваем SIGKILL: при недоступном Telegram graceful shutdown
# затягивается, и новый экземпляр без этого словил бы 409 Conflict
for p in $(pgrep -f 'venv/bin/python main.py' 2>/dev/null); do kill "$p" 2>/dev/null; done
for i in $(seq 1 15); do
  [ -z "$(pgrep -f 'venv/bin/python main.py' 2>/dev/null)" ] && break
  sleep 1
done
for p in $(pgrep -f 'venv/bin/python main.py' 2>/dev/null); do kill -9 "$p" 2>/dev/null; done
rm -f "$APP/bot-debian.pid"
bash "$APP/start-bot-debian.sh" >/dev/null 2>&1 || die start-bot
log dep-03-restarted

# "Start polling" ищем только ПОСЛЕ последнего стартового маркера: в логе есть
# строки прошлых запусков, наивный grep дал бы ложный успех
ok=""
for i in $(seq 1 30); do
  if awk '/ start ===/{buf=""} {buf=buf $0 "\n"} END{printf "%s", buf}' "$BOTLOG" 2>/dev/null \
     | grep -q 'Start polling'; then ok=1; break; fi
  sleep 2
done
[ -n "$ok" ] || die no-polling
log dep-04-polling
# доступность Telegram probe'им отдельно: «Start polling» печатается и когда
# сеть до api.telegram.org лежит (провайдерские блокировки бот переживает ретрями).
# M13: если в .env задан TELEGRAM_PROXY, бот ходит через reverse-proxy — probe
# тоже, иначе dep-05-net-bad врал бы про рабочий воркер.
API=$(grep -E '^TELEGRAM_PROXY=' "$GUEST/.env" 2>/dev/null | head -1 | cut -d= -f2- | tr -d '\r')
API="${API:-https://api.telegram.org}"
API="${API%/}"
# без -f: 302/404 на корне означает «хост отвечает», а не «сеть лежит».
# Три попытки: одиночный сбой сети не должен давать ложный dep-05-net-bad.
# `|| echo 000` здесь нельзя: curl и так печатает 000, вышла бы склейка «000000».
CODE=000
for i in 1 2 3; do
  CODE=$(curl -s --max-time 8 -o /dev/null -w '%{http_code}' "$API/" 2>/dev/null)
  CODE="${CODE:-000}"
  [ "$CODE" != "000" ] && break
  sleep 3
done
if [ "$CODE" != "000" ]; then
  log "dep-05-net-ok-$CODE"
else
  log dep-05-net-bad
fi
rm -f /sdcard/Download/deploy-lock
log DONE