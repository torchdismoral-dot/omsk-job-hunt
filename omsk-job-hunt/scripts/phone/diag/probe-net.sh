#!/data/data/com.termux/files/usr/bin/bash
# probe-net.sh — общая доступность сети с телефона: воркер, нейтральные сайты,
# хост (Termux) против гостя (Debian proot).
set -u
ENV_FILE="$HOME/debian-rootfs/root/jobhunt/.env"
envval() { grep -E "^$1=" "$ENV_FILE" 2>/dev/null | head -1 | cut -d= -f2- | tr -d '\r'; }
WORKER="$(envval TELEGRAM_PROXY)"; WORKER="${WORKER%/}"
TOKEN=$(envval BOT_TOKEN)
MS=0
OUT=""
ms_of() { local s e; s=$(date +%s%N); OUT=$("$@" 2>/dev/null); e=$(date +%s%N); MS=$(( (e - s) / 1000000 )); }
guest() { "$HOME/enter-debian.sh" -c "$1"; }

check() {  # $1 — подпись, $2 — host|guest, $3 — URL
  if [ "$2" = guest ]; then
    ms_of guest "curl -s -m 15 -o /dev/null -w '%{http_code}' '$3'"
  else
    ms_of curl -s -m 15 -o /dev/null -w '%{http_code}' "$3"
  fi
  printf '%-22s %-6s http=%-4s %s мс\n' "$1" "$2" "${OUT:-000}" "$MS"
}

echo "== время: $(date '+%F %T') =="
check "worker getMe" host "$WORKER/bot${TOKEN}/getMe"
check "worker root" host "$WORKER/"
check "cloudflare.com" host "https://cloudflare.com/"
check "api.superjob.ru" host "https://api.superjob.ru/"
check "worker getMe" guest "$WORKER/bot${TOKEN}/getMe"
check "cloudflare.com" guest "https://cloudflare.com/"
check "api.superjob.ru" guest "https://api.superjob.ru/"
echo "== сеть телефона =="
echo "ipv6-маршрут=$(ip -6 route show default 2>/dev/null | head -1)"
echo "ipv4-маршрут=$(ip -4 route show default 2>/dev/null | head -1)"
echo DONE