#!/data/data/com.termux/files/usr/bin/bash
# Прогон тестов проекта ВНУТРИ гостя (python 3.11 + тот же aiogram, что в проде):
# на ПК часть колёс под py3.11 не собирается, а телефон — целевая среда.
# Тесты и src кладёт test-on-phone.ps1 в /sdcard/jhtests. Маркеры t-*.
set -u
BASE=http://127.0.0.1:8765
log() { local i; for i in 1 2 3; do curl -s "$BASE/log/$1" >/dev/null 2>&1 && return 0; sleep 3; done; echo "[termux] log-missed: $1"; }

log t-00-start
[ -d /sdcard/jhtests/tests ] || { log "FAIL:no-tests-on-sdcard"; exit 1; }
F=""
[ -f /sdcard/Download/test-filter ] && F="-k $(cat /sdcard/Download/test-filter)"
OUT=/sdcard/Download/tests.log
~/enter-debian.sh -c "/root/jobhunt/venv/bin/pip install -q pytest >/dev/null 2>&1; cd /sdcard/jhtests && PYTHONPATH=/sdcard/jhtests/src /root/jobhunt/venv/bin/python -m pytest -q -p no:cacheprovider $F tests" > "$OUT" 2>&1
code=$?
tail -n 3 "$OUT"
if [ "$code" -eq 0 ]; then log t-DONE; else log "FAIL:pytest-exit-$code"; fi
exit "$code"