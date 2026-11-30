#!/data/data/com.termux/files/usr/bin/bash
# verify-proxy.sh — проверка M13 после деплоя: живой бот, стабильность polling,
# отсутствие сетевых ошибок и 409 с момента последнего старта.
# Алерт в Telegram шлётся только с флагом --alert (не спамим в чат).
set -u
BOTLOG=/sdcard/Download/jobhunt-bot.log
ENV_FILE="$HOME/debian-rootfs/root/jobhunt/.env"

envval() { grep -E "^$1=" "$ENV_FILE" 2>/dev/null | head -1 | cut -d= -f2- | tr -d '\r'; }

echo "== бот =="
echo "bot-pid=$(pgrep -f 'venv/bin/python main.py' 2>/dev/null | head -1)"
echo "python-procs=$(ps -A 2>/dev/null | grep -c '[p]ython')"
echo "proxy-in-env=$(envval TELEGRAM_PROXY)"
echo "polling-timeout=$(envval TELEGRAM_POLLING_TIMEOUT)"
echo "poll-delay=$(envval TELEGRAM_POLL_DELAY)"
echo "deploy-lock=$([ -f /sdcard/Download/deploy-lock ] && echo yes || echo no)"
echo "time-now=$(date '+%F %T')"

if [ "${1:-}" = "--alert" ]; then
  echo "== алерт через TELEGRAM_PROXY (watchdog --alert-test) =="
  bash "$HOME/jobhunt-app/watchdog.sh" --alert-test
fi

echo "== счётчики с момента последнего start ==="
awk '/ start ===/{ce=0; cf=0; ff=0; ps=0; sp=0}
     /ClientConnectorError/{ce++}
     /TelegramConflictError/{cf++}
     /Failed to fetch updates/{ff++}
     /Polling stopped/{ps++}
     /Start polling/{sp++}
     END{printf "conn-errors=%d conflict=%d fetch-failed=%d polling-stopped=%d start-polling=%d\n", ce+0, cf+0, ff+0, ps+0, sp+0}' "$BOTLOG"
echo "строк в логе с последнего start: $(awk '/ start ===/{n=0} {n++} END{print n+0}' "$BOTLOG")"

echo "== последние строки лога бота =="
tail -n 15 "$BOTLOG" 2>/dev/null
echo DONE