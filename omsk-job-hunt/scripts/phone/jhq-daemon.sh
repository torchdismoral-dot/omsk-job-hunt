#!/data/data/com.termux/files/usr/bin/bash
# jhq-daemon.sh (M12.1) — очередь команд для автоматизации с ПК.
#
# ПК кладёт скрипт через `adb push` в /sdcard/Download/jhq/incoming/, демон
# забирает его, исполняет и пишет код выхода в done/<имя>.rc. Так обходим
# `input text`: не нужны IME, фокус Termux и разблокированный экран.
# RUN_COMMAND-intent не годится: adb-shell (uid 2000) не может получить
# dangerous-разрешение com.termux.permission.RUN_COMMAND без root/APK-помощника.
#
# Запуск: ~/.termux/boot/30-jhq-daemon.sh (после ребута) и install-queue.sh.
set -u
umask 022

Q=/sdcard/Download/jhq
IN="$Q/incoming"
RUN="$Q/running"
DONE="$Q/done"
LOGS="$Q/logs"
HB="$Q/heartbeat"
PIDF="$Q/daemon.pid"
DLOG="$Q/daemon.log"
POLL=2
KEEP_DAYS=7

mkdir -p "$IN" "$RUN" "$DONE" "$LOGS"

log() { echo "$(date -u +%FT%TZ) $*" >> "$DLOG"; }

trim() {  # лог сам себя режет, как watchdog: 512 КБ -> 256 КБ
    local f=$1 sz
    sz=$(stat -c%s "$f" 2>/dev/null || echo 0)
    if [ "$sz" -gt 524288 ]; then
        tail -c 262144 "$f" > "$f.tmp" 2>/dev/null && mv "$f.tmp" "$f"
    fi
}

# один экземпляр: pid-файл + проверка живости процесса. Совпадение с $$ — это
# самоперезапуск через exec (метка restart ниже), а не второй экземпляр.
if [ -f "$PIDF" ]; then
    old=$(cat "$PIDF" 2>/dev/null || echo "")
    if [ -n "$old" ] && [ "$old" != "$$" ] && kill -0 "$old" 2>/dev/null; then
        echo "jhq-daemon уже запущен (pid $old)"
        exit 0
    fi
    if [ "$old" = "$$" ]; then log "self-restart pid=$$"; else log "stale-pid $old"; fi
fi
echo $$ > "$PIDF"
termux-wake-lock >/dev/null 2>&1 || true
log "daemon-start pid=$$"
# TERM/INT обязаны именно завершать демона: без exit bash продолжает цикл после
# ловушки — так появлялся сирота без pid-файла, которого нельзя было отличить
# от живого демона (и второй экземпляр встал бы рядом)
# pid-файл стираем, только если он всё ещё наш: bash откладывает ловушку, пока
# не завершится дочерняя задача, поэтому умирающий экземпляр успевает удалить
# pid уже стартовавшего нового демона (так ПК терял PidAlive при обновлении).
cleanup() {
    log "daemon-stop pid=$$"
    if [ "$(cat "$PIDF" 2>/dev/null || echo "")" = "$$" ]; then rm -f "$PIDF"; fi
    return 0
}
trap cleanup EXIT
trap 'exit 143' INT TERM

# Задачи, оставшиеся в running/ от прошлого (убитого) демона, НЕ перезапускаем:
# повтор деплоя или pytest может быть небезопасен. Уносим тело в logs/ и пишем
# rc=137, чтобы ПК не ждал результата до таймаута.
for f in "$RUN"/*.sh; do
    [ -e "$f" ] || continue
    name=$(basename "$f"); base=${name%.sh}
    mv "$f" "$LOGS/$base.aborted.sh" 2>/dev/null
    echo 137 > "$DONE/$base.rc"
    log "stale-running $name -> aborted (прошлый демон умер)"
done

while true; do
    date +%s > "$HB" 2>/dev/null
    trim "$DLOG"

    # Обновление кода демона без гонки «старый убивает новый»: ПК кладёт метку
    # restart, демон сам делает exec — pid и pid-файл сохраняются.
    if [ -f "$Q/restart" ]; then
        rm -f "$Q/restart"
        log "restart-requested pid=$$ -> exec"
        exec "$HOME/jhq-daemon.sh"
    fi

    for f in "$IN"/*.sh; do
        [ -e "$f" ] || continue
        name=$(basename "$f")
        base=${name%.sh}

        # adb push пишет не атомарно: ждём, пока размер перестанет меняться
        s1=$(stat -c%s "$f" 2>/dev/null || echo 0)
        sleep 1
        s2=$(stat -c%s "$f" 2>/dev/null || echo 0)
        if [ "$s1" != "$s2" ]; then
            log "skip-unstable $name ($s1 -> $s2)"
            continue
        fi

        # mv внутри одной ФС атомарен: дальше файл наш
        if ! mv "$f" "$RUN/$name" 2>/dev/null; then
            log "mv-fail $name"
            continue
        fi

        log "run $name"
        out="$LOGS/$base.log"
        bash "$RUN/$name" > "$out" 2>&1
        code=$?
        echo "$code" > "$DONE/$base.rc"
        log "done $name code=$code"
        rm -f "$RUN/$name"

        find "$DONE" -type f -mtime +$KEEP_DAYS -delete 2>/dev/null
        find "$LOGS" -type f -mtime +$KEEP_DAYS -delete 2>/dev/null
    done

    sleep "$POLL"
done
