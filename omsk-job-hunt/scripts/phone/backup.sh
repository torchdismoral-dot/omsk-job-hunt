#!/data/data/com.termux/files/usr/bin/bash
# Бэкап баз: копия в ~/backup + выгрузка на ПК (если поднят serve.py и adb reverse).
# Запуск в Termux:  bash ~/jobhunt-app/backup.sh
set -u
BASE=http://127.0.0.1:8765
DATA="$HOME/jobhunt-data"
DEST="$HOME/backup"
ts=$(date +%Y%m%d-%H%M%S)

mkdir -p "$DEST"
for db in jobhunt fsm; do
  src="$DATA/$db.db"
  [ -f "$src" ] || { echo "[backup] нет $src — пропускаю"; continue; }
  cp "$src" "$DEST/$db-$ts.db"
  if curl -sf -T "$src" "$BASE/upload/$db-$ts.db" >/dev/null 2>&1; then
    echo "[backup] $db-$ts.db -> ПК ($BASE/upload/)"
  else
    echo "[backup] $db-$ts.db только локально (ПК-сервер недоступен)"
  fi
done
echo "[backup] готово, файлы в $DEST"
