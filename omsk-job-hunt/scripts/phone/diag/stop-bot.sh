#!/data/data/com.termux/files/usr/bin/bash
# stop-bot.sh — остановить бота для диагностики и не дать watchdog его поднять.
# deploy-lock свежий 10 минут: watchdog пропускает свои циклы (как при деплое).
set -u
touch /sdcard/Download/deploy-lock
for p in $(pgrep -f 'venv/bin/python main.py' 2>/dev/null); do kill "$p" 2>/dev/null; done
sleep 5
for p in $(pgrep -f 'venv/bin/python main.py' 2>/dev/null); do kill -9 "$p" 2>/dev/null; done
sleep 1
if pgrep -f 'venv/bin/python main.py' >/dev/null 2>&1; then
  echo "STILL-RUNNING pid=$(pgrep -f 'venv/bin/python main.py' | head -1)"
else
  echo "BOT-STOPPED"
fi
echo "python-procs=$(ps -A 2>/dev/null | grep -c '[p]ython')"
echo DONE