#!/data/data/com.termux/files/usr/bin/bash
# install-queue.sh (M12.1) — ставит демон очереди команд: каталоги, копия в
# $HOME, автозапуск через Termux:Boot, немедленный старт. Идемпотентный.
# ПК пушит этот скрипт и jhq-daemon.sh, затем запускает его ОДИН раз старым
# способом (input text) — дальше инжект не нужен.
set -u
umask 022

Q=/sdcard/Download/jhq
SRC=/sdcard/Download/jhq-daemon.sh
BOOT_DIR="$HOME/.termux/boot"
OUT=/sdcard/Download/jhq-install.txt
: > "$OUT"

mkdir -p "$Q/incoming" "$Q/running" "$Q/done" "$Q/logs" "$BOOT_DIR"

if [ ! -f "$SRC" ]; then
    echo "FAIL: нет $SRC" | tee -a "$OUT"
    exit 1
fi

# демона кладём в $HOME, а не держим на /sdcard: mv поверх живого процесса
# безопаснее, и путь не зависит от состояния хранилища
cp "$SRC" "$HOME/jhq-daemon.sh.tmp" && chmod +x "$HOME/jhq-daemon.sh.tmp" \
    && mv "$HOME/jhq-daemon.sh.tmp" "$HOME/jhq-daemon.sh" \
    || { echo "FAIL: copy-daemon" | tee -a "$OUT"; exit 1; }

cat > "$BOOT_DIR/30-jhq-daemon.sh" <<'EOF'
#!/data/data/com.termux/files/usr/bin/bash
termux-wake-lock >/dev/null 2>&1 || true
nohup "$HOME/jhq-daemon.sh" >>/sdcard/Download/jhq/daemon.log 2>&1 &
EOF
chmod +x "$BOOT_DIR/30-jhq-daemon.sh"

if [ -f "$Q/daemon.pid" ] && kill -0 "$(cat "$Q/daemon.pid" 2>/dev/null)" 2>/dev/null; then
    echo "queue-ok already-running pid=$(cat "$Q/daemon.pid")" | tee -a "$OUT"
else
    nohup "$HOME/jhq-daemon.sh" >>"$Q/daemon.log" 2>&1 &
    sleep 3
    if [ -f "$Q/heartbeat" ]; then
        echo "queue-ok started pid=$(cat "$Q/daemon.pid" 2>/dev/null) hb=$(cat "$Q/heartbeat")" | tee -a "$OUT"
    else
        echo "FAIL: daemon не оставил heartbeat, см. $Q/daemon.log" | tee -a "$OUT"
        tail -n 5 "$Q/daemon.log" >> "$OUT" 2>/dev/null
        exit 1
    fi
fi

{
    echo "--- каталоги:"
    ls -1 "$Q"
    echo "--- boot:"
    ls -1 "$BOOT_DIR"
} >> "$OUT" 2>&1
exit 0
