#!/data/data/com.termux/files/usr/bin/bash
# Запуск бота нативно в Termux (без proot). Ставится в ~/.termux/boot
# (старт после перезагрузки телефона) и вызывается из bootstrap-скрипта.
# Идемпотентный: второй экземпляр не запускает, если предыдущий жив.
termux-wake-lock >/dev/null 2>&1 || true

PIDFILE="$HOME/jobhunt-app/bot.pid"
if [ -f "$PIDFILE" ]; then
  pid=$(cat "$PIDFILE" 2>/dev/null || echo "")
  if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
    echo "[bot] already running, pid $pid"
    exit 0
  fi
fi

cd "$HOME/jobhunt" || { echo "[bot] нет ~/jobhunt"; exit 1; }
# setsid + nohup: процесс переживает закрытие терминала Termux
if command -v setsid >/dev/null 2>&1; then
  setsid env PYTHONUNBUFFERED=1 nohup "$HOME/jobhunt/venv/bin/python" main.py >>bot.log 2>&1 &
else
  env PYTHONUNBUFFERED=1 nohup "$HOME/jobhunt/venv/bin/python" main.py >>bot.log 2>&1 &
fi
echo $! > "$PIDFILE"

sleep 3
if kill -0 "$(cat "$PIDFILE")" 2>/dev/null; then
  echo "[bot] started, pid $(cat "$PIDFILE")"
else
  echo "[bot] FAILED to start; tail of bot.log:"
  tail -n 20 "$HOME/jobhunt/bot.log" 2>/dev/null
  exit 1
fi

