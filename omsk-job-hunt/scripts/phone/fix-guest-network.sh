#!/data/data/com.termux/files/usr/bin/bash
# fix-guest-network.sh — чинит сеть Debian-гостя (Termux + proot). Идемпотентный.
#
# Две проблемы, обе дают задержку ~5-10 с на КАЖДЫЙ запрос бота:
#   1. glibc шлёт запросы A и AAAA с одного сокета, а DPI/NAT мобильного
#      провайдера один из ответов теряет — резолвер ждёт 5 с и повторяет.
#      Симптом: `getent ahostsv4` и `ahostsv6` быстрые, `getent ahosts` — 5 с.
#      Лечение: options single-request-reopen в /etc/resolv.conf.
#   2. IPv6-связности в госте нет (/proc/net/if_inet6 пуст), но DNS отдаёт AAAA,
#      и клиент сначала пытается идти по IPv6. Лечение: приоритет IPv4 в
#      /etc/gai.conf.
# Без этого бот ходит в Telegram по 5-10 с на запрос, а повторные getUpdates
# дают 409 Conflict, после чего Telegram временно душит токен.
#
# Запуск через очередь jhq:  bash /sdcard/Download/fix-guest-network.sh
set -u
GUEST_ROOT="$HOME/debian-rootfs"
RESOLV="$GUEST_ROOT/etc/resolv.conf"
GAI="$GUEST_ROOT/etc/gai.conf"
ENV_FILE="$GUEST_ROOT/root/jobhunt/.env"
STAMP=$(date +%s)

[ -d "$GUEST_ROOT" ] || { echo "FAIL: нет $GUEST_ROOT"; exit 1; }

MS=0
OUT=""
ms_of() { local s e; s=$(date +%s%N); OUT=$("$@" 2>/dev/null); e=$(date +%s%N); MS=$(( (e - s) / 1000000 )); }
guest() { "$HOME/enter-debian.sh" -c "$1"; }

# --- 1. resolv.conf: отдельный сокет на каждый запрос -------------------------
if [ -f "$RESOLV" ]; then
  if grep -q 'single-request-reopen' "$RESOLV"; then
    echo "resolv-ok: single-request-reopen уже есть"
  else
    cp "$RESOLV" "$RESOLV.bak.$STAMP" || { echo "FAIL: бэкап resolv.conf"; exit 1; }
    # свою строку options пишем последней: прежняя могла бы её переопределить
    grep -v '^options ' "$RESOLV" > "$RESOLV.tmp" || true
    mv "$RESOLV.tmp" "$RESOLV" || { echo "FAIL: перезапись resolv.conf"; exit 1; }
    echo 'options single-request-reopen' >> "$RESOLV" || { echo "FAIL: запись options"; exit 1; }
    echo "resolv-fixed: добавлен single-request-reopen (бэкап $RESOLV.bak.$STAMP)"
  fi
else
  echo "FAIL: нет $RESOLV"
  exit 1
fi

# --- 2. gai.conf: IPv4 в приоритете, IPv6 в госте не работает ----------------
LINE='precedence ::ffff:0:0/96  100'
if [ -f "$GAI" ] && grep -qxF "$LINE" "$GAI"; then
  echo "gai-ok: приоритет IPv4 уже есть"
else
  [ -f "$GAI" ] && cp "$GAI" "$GAI.bak.$STAMP"
  {
    echo ''
    echo '# jobhunt: IPv6 в госте не работает (нет маршрута), но DNS отдаёт AAAA.'
    echo '# Без приоритета IPv4 каждый запрос висит на IPv6 ~5-10 с, а повтор по IPv4'
    echo '# даёт 409 Conflict от Telegram. См. docs/ANDROID_SERVER.md.'
    echo "$LINE"
  } >> "$GAI" || { echo "FAIL: запись $GAI"; exit 1; }
  echo "gai-fixed: приоритет IPv4 записан"
fi

# --- 3. проверка: резолв и живой запрос --------------------------------------
HOST=$(grep -E '^TELEGRAM_PROXY=' "$ENV_FILE" 2>/dev/null | head -1 | cut -d= -f2- | tr -d '\r')
HOST="${HOST%/}"; HOST="${HOST#http://}"; HOST="${HOST#https://}"
if [ -n "$HOST" ]; then
  ms_of guest "getent ahosts $HOST"
  echo "getent ahosts: ${MS} мс (было ~5200 мс), первый адрес: $(printf '%s' "$OUT" | head -1 | cut -d' ' -f1)"
  ms_of guest "curl -s -m 15 -o /dev/null -w '%{http_code}' 'https://$HOST/'"
  echo "curl к прокси: ${MS} мс http=${OUT:-000}"
else
  echo "TELEGRAM_PROXY в .env нет — проверяю на нейтральном хосте"
  ms_of guest "curl -s -m 15 -o /dev/null -w '%{http_code}' 'https://api.superjob.ru/'"
  echo "curl api.superjob.ru: ${MS} мс http=${OUT:-000}"
fi
echo DONE