#!/data/data/com.termux/files/usr/bin/bash
# probe-proxy.sh — разовая диагностика M13: видит ли телефон reverse-proxy-воркер,
# отвечает ли через него Bot API, какой aiogram стоит в госте. Токен в вывод не
# попадает — печатаются только HTTP-коды.
set -u

ENV_FILE="$HOME/debian-rootfs/root/jobhunt/.env"

code() { curl -s -m "$1" -o /dev/null -w '%{http_code}' "$2" 2>/dev/null || true; }
envval() { grep -E "^$1=" "$ENV_FILE" 2>/dev/null | head -1 | cut -d= -f2- | tr -d '\r'; }

TOKEN=$(envval BOT_TOKEN)
# адрес берём из .env гостя: хардкод устаревает, а без TELEGRAM_PROXY проверяем
# api.telegram.org напрямую
WORKER="$(envval TELEGRAM_PROXY)"
WORKER="${WORKER%/}"
WORKER="${WORKER:-https://api.telegram.org}"
echo "env-file=$([ -f "$ENV_FILE" ] && echo present || echo missing)"
echo "env-proxy-now=${WORKER}"
echo "env-token-present=$([ -n "$TOKEN" ] && echo yes || echo no)"

c=$(code 12 "$WORKER/");            echo "worker-root=${c:-000}"
c=$(code 12 https://api.telegram.org/); echo "telegram-root=${c:-000}"
if [ -n "$TOKEN" ]; then
  c=$(code 20 "$WORKER/bot${TOKEN}/getMe"); echo "worker-getme=${c:-000}"
else
  echo "worker-getme=skip"
fi

echo "aiogram=$("$HOME/enter-debian.sh" -c 'cd /root/jobhunt && venv/bin/python -c "import aiogram; print(aiogram.__version__)"' 2>/dev/null || echo unknown)"
echo "bot-pid=$(pgrep -f 'venv/bin/python main.py' 2>/dev/null | head -1)"
echo "bot-log-tail:"
tail -n 5 /sdcard/Download/jobhunt-bot.log 2>/dev/null | sed 's/^/  /'
echo DONE