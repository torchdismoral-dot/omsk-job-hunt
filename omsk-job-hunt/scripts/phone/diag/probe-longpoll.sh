#!/data/data/com.termux/files/usr/bin/bash
# probe-longpoll.sh — какой режим опроса работает через прокси ПОСЛЕ починки
# DNS/IPv6 гостя: обычный long poll (timeout=30, ~2.9 тыс. запросов в сутки)
# или щадящий (timeout=0 + пауза, ~35 тыс. в сутки).
set -u
GUEST_ROOT="$HOME/debian-rootfs"
ENV_FILE="$GUEST_ROOT/root/jobhunt/.env"
envval() { grep -E "^$1=" "$ENV_FILE" 2>/dev/null | head -1 | cut -d= -f2- | tr -d '\r'; }
WORKER="$(envval TELEGRAM_PROXY)"; WORKER="${WORKER%/}"
TOKEN=$(envval BOT_TOKEN)
guest() { "$HOME/enter-debian.sh" -c "$1"; }

touch /sdcard/Download/deploy-lock
for p in $(pgrep -f 'venv/bin/python main.py' 2>/dev/null); do kill "$p" 2>/dev/null; done
sleep 3

echo "== getMe x3 из гостя =="
for i in 1 2 3; do
  s=$(date +%s%N)
  code=$(guest "curl -s -m 20 -o /dev/null -w '%{http_code}' '$WORKER/bot${TOKEN}/getMe'" 2>/dev/null)
  e=$(date +%s%N)
  echo "  #$i http=${code:-000} $(( (e - s) / 1000000 )) мс"
  sleep 2
done

echo "== режимы опроса (aiogram через прокси) =="
cat > "$GUEST_ROOT/root/probe-longpoll.py" <<'PY'
"""Сравнивает режимы опроса: длинный (timeout=30) и короткий (timeout=0)."""
import asyncio
import os
import time

from jobhunt.bot.app import build_bot
from jobhunt.config import Settings, load_dotenv

load_dotenv()
TOKEN = os.environ["BOT_TOKEN"]


async def probe(label, timeout, delay, rounds):
    """rounds запросов get_updates в заданном режиме; печатает исход каждого."""
    settings = Settings(polling_timeout=timeout, poll_delay=delay)
    bot = build_bot(TOKEN, settings)
    results = []
    for _ in range(rounds):
        started = time.monotonic()
        try:
            updates = await bot.get_updates(timeout=timeout)
            outcome = "ok:%d" % len(updates)
        except Exception as error:
            outcome = type(error).__name__
        results.append("%s@%dмс" % (outcome, (time.monotonic() - started) * 1000))
        await asyncio.sleep(delay)
    await bot.session.close()
    print("%-22s %s" % (label, ", ".join(results)))


async def main():
    await probe("timeout=0 delay=2.5", 0, 2.5, 5)
    await probe("timeout=10 delay=0", 10, 0.0, 2)
    await probe("timeout=30 delay=0", 30, 0.0, 2)


asyncio.run(main())
print("LONGPOLL-DONE")
PY
guest 'cd /root/jobhunt && PYTHONPATH=src venv/bin/python /root/probe-longpoll.py' 2>&1
rm -f "$GUEST_ROOT/root/probe-longpoll.py"

touch /sdcard/Download/deploy-lock
echo DONE