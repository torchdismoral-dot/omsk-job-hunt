#!/data/data/com.termux/files/usr/bin/bash
# Провижининг Termux под бота jobhunt. Запускается ОДНОЙ строкой из provision.ps1:
#   pkg i -y curl; curl -s http://127.0.0.1:8765/b.sh -o b.sh; bash b.sh
# Идемпотентный: повторный запуск продолжает с места, где остановился.
set -u
BASE=http://127.0.0.1:8765
APP="$HOME/jobhunt-app"

# curl с ретраями: adb reverse может мигнуть, идемпотентность важнее скорости
fetch() { # fetch <url> <file>
  local i
  for i in 1 2 3 4 5 6; do
    curl -sf "$1" -o "$2" && return 0
    sleep 5
  done
  return 1
}
log() {
  local i
  for i in 1 2 3; do curl -s "$BASE/log/$1" >/dev/null 2>&1 && return 0; sleep 3; done
  echo "[termux] log-missed: $1"
}
die() { log "FAIL:$1"; exit 1; }

log step-00-bootstrap-start
export DEBIAN_FRONTEND=noninteractive

pkg update -y >/dev/null 2>&1
pkg install -y curl proot-distro tar gzip >/dev/null 2>&1 || die pkg-install
log step-01-pkg-installed

mkdir -p "$APP/data"
fetch "$BASE/app.tar.gz" "$APP/app.tar.gz" || die app-download
fetch "$BASE/setup-container.sh" "$APP/setup-container.sh" || die download-setup
fetch "$BASE/start-bot.sh" "$APP/start-bot.sh" || die download-start
fetch "$BASE/backup.sh" "$APP/backup.sh" || die download-backup
fetch "$BASE/env" "$APP/env" || die download-env
fetch "$BASE/jobhunt.db" "$APP/data/jobhunt.db" || die download-jobhunt-db
fetch "$BASE/fsm.db" "$APP/data/fsm.db" || die download-fsm-db
chmod +x "$APP"/*.sh
log step-02-artifacts-downloaded

if ! proot-distro list 2>/dev/null | grep -q 'debian.*installed'; then
  proot-distro install debian >/dev/null || die debian-install
fi
log step-03-debian-installed

# $HOME из Termux виден в Debian как /root (стандартный бинд proot-distro)
proot-distro login debian -- bash /root/jobhunt-app/setup-container.sh || die container-setup
log step-04-container-ready

# сеть гостя: без single-request-reopen и приоритета IPv4 каждый запрос бота
# висит 5-10 с, а повторные getUpdates дают 409 (см. docs/ANDROID_SERVER.md)
fetch "$BASE/fix-guest-network.sh" "$APP/fix-guest-network.sh" || die download-fix-net
bash "$APP/fix-guest-network.sh" || die fix-guest-network
log step-04b-guest-network-fixed

mkdir -p "$HOME/.termux/boot"
cp "$APP/start-bot.sh" "$HOME/.termux/boot/start-bot.sh"
chmod +x "$HOME/.termux/boot/start-bot.sh"
log step-05-boot-script-installed

termux-wake-lock >/dev/null 2>&1 || true
bash "$APP/start-bot.sh" || die start-bot
log step-06-bot-started

log DONE
