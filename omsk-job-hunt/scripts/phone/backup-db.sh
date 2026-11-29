#!/data/data/com.termux/files/usr/bin/bash
# backup-db.sh — бэкап баз из гостя через sqlite backup API: снимок
# консистентен даже при WAL и работающем боте. Кладёт копии в
# /sdcard/Download/backup/, держит последние KEEP штук на префикс.
set -euo pipefail

APP="$HOME/jobhunt-app"
DEBIAN="$HOME/enter-debian.sh"
DEST=/sdcard/Download/backup
KEEP=7
STAMP=$(date +%Y%m%d)

mkdir -p "$DEST"
# enter-debian.sh запускает гостя через env -i: переменные окружения не
# проходят, передаём штамп аргументом (sys.argv[1])
"$DEBIAN" -c "cd /root/jobhunt && venv/bin/python - $STAMP <<'PY'
import pathlib, sqlite3, sys
stamp = sys.argv[1]
for src in ('/root/jobhunt-data/jobhunt.db', '/root/jobhunt-data/fsm.db'):
    if not pathlib.Path(src).exists():
        print('skip', src)
        continue
    name = pathlib.Path(src).stem
    dst = f'/sdcard/Download/backup/{name}-{stamp}.db'
    con = sqlite3.connect(src)
    bak = sqlite3.connect(dst)
    try:
        con.backup(bak)
        ok = bak.execute('PRAGMA integrity_check').fetchone()[0]
        print(dst, 'integrity:', ok)
        if ok != 'ok':
            raise SystemExit(1)
    finally:
        bak.close()
        con.close()
PY"

# ротация: имена с датой сортируются лексикографически
for prefix in jobhunt fsm; do
  ls -1 "$DEST/$prefix-"*.db 2>/dev/null | sort | head -n -"$KEEP" | xargs -r rm -f
done
echo "backup ok: $DEST (stamp $STAMP)"
