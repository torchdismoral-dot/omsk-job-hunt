#!/bin/bash
# Выполняется ВНУТРИ Debian (proot). Ставит Python, venv, зависимости бота,
# раскладывает код, базы и .env. Идемпотентный: повторный запуск безопасен.
set -u
BASE=http://127.0.0.1:8765
DEST=/root/jobhunt
DATA=/root/jobhunt-data

log() { curl -s "$BASE/log/$1" >/dev/null 2>&1 || true; echo "[debian] $1"; }
die() { log "FAIL:$1"; exit 1; }
fetch() {
  local i
  for i in 1 2 3 4 5 6; do curl -sf "$1" -o "$2" && return 0; sleep 5; done
  return 1
}

log step-10-apt-start
export DEBIAN_FRONTEND=noninteractive
# RU-зеркало: deb.debian.org из сотовой сети может быть медленным/недоступным
rm -f /etc/apt/sources.list.d/debian.sources
echo "deb http://mirror.mephi.ru/debian bookworm main" > /etc/apt/sources.list
apt-get update -qq >/dev/null 2>&1 || die apt-update
apt-get install -y -qq python3 python3-venv ca-certificates curl util-linux >/dev/null 2>&1 || die apt-install
log step-11-apt-done

mkdir -p "$DEST" "$DATA" /tmp/jh
fetch "$BASE/app.tar.gz" /tmp/jh/app.tar.gz || die fetch-app
tar xzf /tmp/jh/app.tar.gz -C "$DEST" || die untar
log step-12-app-unpacked

if [ ! -x "$DEST/venv/bin/python" ]; then
  python3 -m venv "$DEST/venv" || die venv
fi
"$DEST/venv/bin/pip" install --quiet --upgrade pip >/dev/null || die pip-upgrade
# bookworm = python 3.11: под aarch64 есть готовые manylinux-колёса для
# pydantic-core/aiohttp/pyyaml — на телефоне ничего не компилируется
"$DEST/venv/bin/pip" install --quiet -r "$DEST/requirements.txt" || die pip-install
# aiogram 3.x ломается на pydantic 2.12 под python 3.11 (unhashable FailFast)
"$DEST/venv/bin/pip" install --quiet 'pydantic<2.12' >/dev/null 2>&1 || die pip-pydantic-pin
log step-13-pip-done

# Базы копируем только при первом запуске: данные пользователей не перезаписываем
[ -f "$DATA/jobhunt.db" ] || fetch "$BASE/jobhunt.db" "$DATA/jobhunt.db" || die copy-jobhunt-db
[ -f "$DATA/fsm.db" ] || fetch "$BASE/fsm.db" "$DATA/fsm.db" || die copy-fsm-db
fetch "$BASE/env" "$DEST/.env" || die copy-env
# payload/.env собран под нативный Termux; в госте home — это /root
sed -i 's|/data/data/com.termux/files/home/|/root/|g' "$DEST/.env"
chmod 600 "$DEST/.env"

cat > "$DEST/run-bot.sh" <<'EOS'
#!/bin/bash
cd /root/jobhunt || exit 1
# tee на /sdcard: adb shell (uid shell) не может читать home Termux,
# а /sdcard/Download виден и ему — status.ps1 берёт хвост лога оттуда
exec env PYTHONUNBUFFERED=1 /root/jobhunt/venv/bin/python main.py 2>&1 \
  | tee -a /root/jobhunt/bot.log /sdcard/Download/jobhunt-bot.log
EOS
chmod +x "$DEST/run-bot.sh"
log step-14-data-ready
