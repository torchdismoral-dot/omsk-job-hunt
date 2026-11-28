#!/data/data/com.termux/files/usr/bin/bash
# Провижининг бота jobhunt через Debian в proot (нативный rust-путь умер на
# python 3.14 + PyO3). Rootfs лежит на /sdcard (залит с ПК по USB), всё остальное
# тянем с локального сервера артефактов через adb reverse.
# Запускается одной строкой: curl -s http://127.0.0.1:8765/d.sh -o d.sh; bash d.sh
# Идемпотентный: повторный запуск продолжает с места остановки.
set -u
# у Android umask 077: без этого tar распачкает rootfs с правами 700/600
umask 022
BASE=http://127.0.0.1:8765
APP="$HOME/jobhunt-app"

fetch() {
  local i
  for i in 1 2 3 4 5 6; do curl -sf "$1" -o "$2" && return 0; sleep 5; done
  return 1
}
log() {
  local i
  for i in 1 2 3; do curl -s "$BASE/log/$1" >/dev/null 2>&1 && return 0; sleep 3; done
  echo "[termux] log-missed: $1"
}
die() { log "FAIL:$1"; exit 1; }

log d-00-start
# proot мог быть поставлен ранее: pkg иногда падает на сетевых проверках,
# а бинарник уже на месте
pkg install -y proot >/dev/null 2>&1 || command -v proot >/dev/null 2>&1 || die pkg-proot

ROOT="$HOME/debian-rootfs"
if [ ! -f "$ROOT/.unpacked" ]; then
  [ -f /sdcard/Download/debian-rootfs.tar.gz ] || die no-rootfs-on-sdcard
  rm -rf "$ROOT" "$HOME/dr"
  mkdir -p "$ROOT"
  # Android отдаёт EPERM на link(), а GNU tar на ошибке hardlink прерывается,
  # оставляя rootfs недо распакованным. Две hardlink-записи (perl5.36.0,
  # uncompress) боту не нужны — исключаем их из распаковки
  tar xzf /sdcard/Download/debian-rootfs.tar.gz \
    --exclude='usr/bin/perl5.36.0' --exclude='usr/bin/uncompress' \
    -C "$ROOT" >"$HOME/tar-warn.log" 2>&1 || die untar-rootfs
  [ -x "$ROOT/bin/bash" ] && [ -x "$ROOT/usr/bin/dpkg" ] || die untar-rootfs
  touch "$ROOT/.unpacked"
fi
log d-01-rootfs-ready

mkdir -p "$APP"
fetch "$BASE/enter-debian.sh" "$HOME/enter-debian.sh" || die fetch-enter
fetch "$BASE/setup-container.sh" "$HOME/setup-container.sh" || die fetch-setup
fetch "$BASE/start-bot-debian.sh" "$APP/start-bot-debian.sh" || die fetch-start
chmod +x "$HOME/enter-debian.sh" "$APP/start-bot-debian.sh"
log d-02-scripts-ready

"$HOME/enter-debian.sh" /host/setup-container.sh || die debian-setup
log d-03-setup-done

mkdir -p "$HOME/.termux/boot"
cp "$APP/start-bot-debian.sh" "$HOME/.termux/boot/start-bot-debian.sh"
chmod +x "$HOME/.termux/boot/start-bot-debian.sh"
log d-04-boot-installed

termux-wake-lock >/dev/null 2>&1 || true
bash "$APP/start-bot-debian.sh" || die start-bot
log d-05-bot-started

log DONE
