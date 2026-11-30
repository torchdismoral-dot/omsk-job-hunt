#!/data/data/com.termux/files/usr/bin/bash
# set-env-var.sh — идемпотентно прописывает KEY=VALUE в .env Debian-гостя.
# Бэкап делается один раз и только после валидации всех аргументов. Бота НЕ
# перезапускает — это делает deploy.ps1 следующим шагом.
# Запуск через очередь jhq:
#   bash /sdcard/Download/set-env-var.sh TELEGRAM_PROXY=https://x.workers.dev TELEGRAM_POLLING_TIMEOUT=0
set -u

ENV_FILE="$HOME/debian-rootfs/root/jobhunt/.env"

fail() { echo "FAIL: $1"; exit 1; }

[ -f "$ENV_FILE" ] || fail "нет $ENV_FILE"
[ "$#" -ge 1 ] || fail "нужен хотя бы один аргумент KEY=VALUE"
# страховка: без BOT_TOKEN это не тот файл — править его нельзя
grep -q '^BOT_TOKEN=' "$ENV_FILE" || fail "в $ENV_FILE нет BOT_TOKEN — не трогаю"

# --- валидация всех пар до правки файла ---------------------------------------
for pair in "$@"; do
  key="${pair%%=*}"
  value="${pair#*=}"
  [ "$key" != "$pair" ] || fail "аргумент '$pair' не в формате KEY=VALUE"
  case "$key" in
    [A-Z_][A-Z_0-9]*) ;;
    *) fail "имя переменной '$key' должно быть ВЕРХНЕМ_РЕГИСТРОМ" ;;
  esac
  # .env читается построчно: перевод строки в значении сломал бы остальные ключи
  case "$value" in
    *$'\n'*|*$'\r'*) fail "значение '$key' содержит перевод строки" ;;
  esac
done

cp "$ENV_FILE" "$ENV_FILE.bak.$(date +%s)" || fail "бэкап .env"

# --- правка: старое значение ключа убираем целиком, дописываем новое ----------
for pair in "$@"; do
  key="${pair%%=*}"
  value="${pair#*=}"
  grep -v "^$key=" "$ENV_FILE" > "$ENV_FILE.tmp" || true
  mv "$ENV_FILE.tmp" "$ENV_FILE" || fail "перезапись .env"
  printf '%s=%s\n' "$key" "$value" >> "$ENV_FILE" || fail "запись $key"
  echo "env-set $key=$value"
done
chmod 600 "$ENV_FILE" || fail "chmod .env"

# BOT_TOKEN в вывод не попадает: печатаем только счётчики и путь к бэкапу
grep -q '^BOT_TOKEN=' "$ENV_FILE" || fail "после правки пропал BOT_TOKEN"
echo "env-keys=$(grep -c '^[A-Z_][A-Z_0-9]*=' "$ENV_FILE")"
echo "env-backup=$(ls -1t "$ENV_FILE".bak.* 2>/dev/null | head -1)"
echo DONE