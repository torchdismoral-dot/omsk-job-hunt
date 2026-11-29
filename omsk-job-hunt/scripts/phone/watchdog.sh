#!/data/data/com.termux/files/usr/bin/bash
# watchdog.sh — демон живучести (M9). Раз в 5 минут:
#   - пишет телеметрию (pid бота, батарея, память) в /sdcard/Download/jobhunt-watchdog.log;
#   - бот мёртв → перезапускает start-bot-debian.sh; две неудачи подряд → алерт админу;
#   - в 03 часа раз в сутки дёргает backup-db.sh;
#   - не мешает деплою: пропускает цикл при свежем /sdcard/Download/deploy-lock.
# Запуск: из start-bot-debian.sh (setsid nohup) — переживает перезагрузку
# через ~/.termux/boot. Ручная проверка алерта: bash watchdog.sh --alert-test
set -u

APP="$HOME/jobhunt-app"
LOCK=/sdcard/Download/deploy-lock
LOG=/sdcard/Download/jobhunt-watchdog.log
INTERVAL=300
FAILS=0

battery() {
  local cap temp
  cap=$(cat /sys/class/power_supply/battery/capacity 2>/dev/null || echo "")
  temp=$(cat /sys/class/power_supply/battery/temp 2>/dev/null || echo "")
  # MIUI закрывает sysfs от приложений — фолбэк на Termux:API, если стоит
  if [ -z "$cap" ] && command -v termux-battery-status >/dev/null 2>&1; then
    local j; j=$(termux-battery-status 2>/dev/null)
    cap=$(printf '%s' "$j" | sed -n 's/.*"capacity"[^0-9]*\([0-9]*\).*/\1/p')
    temp=$(printf '%s' "$j" | sed -n 's/.*"temperature"[^0-9]*\([0-9.]*\).*/\1/p')
  fi
  # sysfs-температура в десятых градуса; termux-api отдаёт уже в градусах
  case "$temp" in
    ''|*.*) ;;
    *) temp="$((temp / 10)).$((temp % 10))C" ;;
  esac
  echo "bat ${cap:-?}% ${temp:-?}"
}

bot_pid() { pgrep -f 'venv/bin/python main.py' | head -1; }

alert() {  # $1 — текст; best effort: Telegram может быть недоступен
  local env_file="$HOME/debian-rootfs/root/jobhunt/.env" token admin code
  token=$(grep -E '^BOT_TOKEN=' "$env_file" 2>/dev/null | head -1 | cut -d= -f2-)
  admin=$(grep -E '^ADMIN_ID=' "$env_file" 2>/dev/null | head -1 | cut -d= -f2-)
  if [ -z "$token" ]; then echo "  alert-skip: нет BOT_TOKEN"; return; fi
  if [ -z "$admin" ]; then echo "  alert-skip: нет ADMIN_ID в .env"; return; fi
  # curl при недоступной сети сам печатает 000 через -w; || true не даёт
  # командной подстановке упасть, не дублируя код
  code=$(curl -sS -m 20 -o /dev/null -w '%{http_code}' \
    -X POST "https://api.telegram.org/bot${token}/sendMessage" \
    --data-urlencode "chat_id=${admin}" --data-urlencode "text=$1" 2>/dev/null || true)
  if [ "$code" = 200 ]; then echo "  alert-sent"; else echo "  alert-failed: HTTP $code"; fi
}

trim_log() {  # держим лог ≤512 КБ, обрезая по месту (inode не меняется)
  local size
  size=$(stat -c %s "$LOG" 2>/dev/null || echo 0)
  if [ "$size" -gt 524288 ]; then
    tail -c 262144 "$LOG" > "$LOG.tmp" && cat "$LOG.tmp" > "$LOG" && rm -f "$LOG.tmp"
  fi
}

if [ "${1:-}" = "--alert-test" ]; then
  alert "[jobhunt-watchdog] тестовое сообщение: канал алертов жив"
  exit 0
fi

while true; do
  now=$(date '+%F %T')
  mem=$(awk '/MemAvailable/{printf "%dM", $2/1024}' /proc/meminfo)
  # свежий deploy-lock: деплой сам убьёт и поднимет бота, не мешаем
  if [ -f "$LOCK" ] && [ $(( $(date +%s) - $(stat -c %Y "$LOCK" 2>/dev/null || echo 0) )) -lt 600 ]; then
    echo "$now skip: deploy-lock ($(battery), mem $mem)"
    trim_log; sleep "$INTERVAL"; continue
  fi
  pid=$(bot_pid)
  if [ -n "$pid" ]; then
    FAILS=0
    echo "$now ok: pid $pid ($(battery), mem $mem)"
  else
    FAILS=$((FAILS + 1))
    echo "$now DEAD ($FAILS): перезапускаю ($(battery), mem $mem)"
    if bash "$APP/start-bot-debian.sh" >/dev/null 2>&1; then
      sleep 8
      pid=$(bot_pid)
      if [ -n "$pid" ]; then
        echo "$now revived: pid $pid"; FAILS=0
      else
        echo "$now revive-failed"
        [ "$FAILS" -ge 2 ] && alert "[jobhunt-watchdog] бот не поднимается ($FAILS попыток подряд). $(battery), mem $mem"
      fi
    else
      echo "$now revive-failed (start-bot exit $?)"
      [ "$FAILS" -ge 2 ] && alert "[jobhunt-watchdog] бот не поднимается ($FAILS попыток подряд). $(battery), mem $mem"
    fi
  fi
  # суточный бэкап в 03 часа, если сегодня ещё не делали
  if [ "$(date +%H)" = 03 ] && [ ! -f "/sdcard/Download/backup/jobhunt-$(date +%Y%m%d).db" ]; then
    if bash "$APP/backup-db.sh" >/dev/null 2>&1; then echo "$now backup-done"; else echo "$now backup-failed"; fi
  fi
  trim_log
  sleep "$INTERVAL"
done
