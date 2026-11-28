#!/data/data/com.termux/files/usr/bin/bash
# Нативный (без proot) провижининг Termux под бота jobhunt.
# Запускается одной строкой: curl -s http://127.0.0.1:8765/n.sh -o n.sh; bash n.sh
# Идемпотентный: повторный запуск продолжает с места остановки.
set -u
BASE=http://127.0.0.1:8765
APP="$HOME/jobhunt-app"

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

log n-00-native-start
export DEBIAN_FRONTEND=noninteractive

mkdir -p "$APP/data"
fetch "$BASE/app.tar.gz" "$APP/app.tar.gz" || die app-download
fetch "$BASE/setup-termux-native.sh" "$APP/setup-termux-native.sh" || die download-setup
fetch "$BASE/start-bot.sh" "$APP/start-bot.sh" || die download-start
fetch "$BASE/backup.sh" "$APP/backup.sh" || die download-backup
fetch "$BASE/env" "$APP/env" || die download-env
fetch "$BASE/jobhunt.db" "$APP/data/jobhunt.db" || die download-jobhunt-db
fetch "$BASE/fsm.db" "$APP/data/fsm.db" || die download-fsm-db
chmod +x "$APP"/*.sh
log n-01-artifacts-downloaded

bash "$APP/setup-termux-native.sh" || die native-setup
log n-02-setup-done

mkdir -p "$HOME/.termux/boot"
cp "$APP/start-bot.sh" "$HOME/.termux/boot/start-bot.sh"
chmod +x "$HOME/.termux/boot/start-bot.sh"
log n-03-boot-script-installed

termux-wake-lock >/dev/null 2>&1 || true
bash "$APP/start-bot.sh" || die start-bot
log n-04-bot-started

log DONE
