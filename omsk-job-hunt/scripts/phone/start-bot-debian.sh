#!/data/data/com.termux/files/usr/bin/bash
# Запуск бота внутри Debian-proot. Идемпотентный: второй экземпляр не стартует,
# пока жив первый (иначе Telegram отдаст 409 Conflict).
# Кладётся в ~/.termux/boot для автостарта после перезагрузки телефона.
termux-wake-lock >/dev/null 2>&1 || true

# Демон живучести (M9): гарантируем на любом пути, включая «already running»
pgrep -f 'jobhunt-app/watchdog.sh' >/dev/null 2>&1 || \
  setsid nohup bash "$HOME/jobhunt-app/watchdog.sh" >>/sdcard/Download/jobhunt-watchdog.log 2>&1 &

PIDFILE="$HOME/jobhunt-app/bot-debian.pid"
LOG="$HOME/jobhunt-app/bot-debian.log"
if [ -f "$PIDFILE" ]; then
  pid=$(cat "$PIDFILE" 2>/dev/null || echo "")
  if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
    echo "[bot] already running, pid $pid"
    exit 0
  fi
fi

# Маркер старта для deploy.ps1: «Start polling» ищется только после последней
# такой строки, иначе успешный polling прошлого запуска даст ложный успех
echo "=== $(date '+%F %T') start ===" >> /sdcard/Download/jobhunt-bot.log 2>/dev/null || true

# setsid + nohup: процесс переживает закрытие терминала Termux
if command -v setsid >/dev/null 2>&1; then
  setsid nohup "$HOME/enter-debian.sh" /root/jobhunt/run-bot.sh >>"$LOG" 2>&1 &
else
  nohup "$HOME/enter-debian.sh" /root/jobhunt/run-bot.sh >>"$LOG" 2>&1 &
fi
echo $! > "$PIDFILE"

sleep 5
# proot-обёртка умирает сразу после fork, живой процесс — python внутри гостя;
# в pidfile пишем именно его, иначе идемпотентность сломается и второй
# экземпляр словит 409 Conflict
real=$(pgrep -f 'venv/bin/python main.py' 2>/dev/null | head -n 1)
[ -n "$real" ] && echo "$real" > "$PIDFILE"

if [ -n "$real" ] && kill -0 "$real" 2>/dev/null; then
  echo "[bot] started, pid $real"
else
  echo "[bot] FAILED to start; tail of log:"
  tail -n 20 "$LOG" 2>/dev/null
  exit 1
fi
