#!/data/data/com.termux/files/usr/bin/bash
# Нативная установка бота в Termux (без proot/Debian): python + venv + pip.
# C-расширения aiohttp собираются локальным clang — всё из зеркала termux-main.
set -u
BASE=http://127.0.0.1:8765
APP="$HOME/jobhunt-app"
DEST="$HOME/jobhunt"
DATA="$HOME/jobhunt-data"

log() {
  local i
  for i in 1 2 3; do curl -s "$BASE/log/$1" >/dev/null 2>&1 && return 0; sleep 3; done
  echo "[termux] log-missed: $1"
}
die() { log "FAIL:$1"; exit 1; }

log n-10-pkg-start
pkg update -y >/dev/null 2>&1
# clang/make/pkg-config нужны pip для сборки C-расширений (aiohttp, yarl, multidict);
# rust — для pydantic-core (aiogram тянет pydantic; колёс под Android нет,
# собирается через maturin системным rustc)
pkg install -y python clang make pkg-config binutils zlib libffi util-linux rust >/dev/null 2>&1 || die pkg-python
log n-11-pkg-done

mkdir -p "$DEST" "$DATA"
tar xzf "$APP/app.tar.gz" -C "$DEST" || die untar
log n-12-app-unpacked

if [ ! -x "$DEST/venv/bin/python" ]; then
  python -m venv "$DEST/venv" || die venv
fi
# слабый Snapdragon 439: ограничиваем параллельность cargo, чтобы не словить OOM
export CARGO_BUILD_JOBS=2
VENV_PY="$DEST/venv/bin/python"
PIP="$DEST/venv/bin/pip"
"$PIP" install --quiet --upgrade pip setuptools wheel || die pip-bootstrap

# pydantic-core: колёс под Android нет, а pip build-isolation не может собрать
# maturin из sdist. Обходим: системный maturin (пакет termux-main) + системный
# rustc собирают wheel вручную, дальше pip ставит его как обычное колесо.
if ! "$VENV_PY" -c 'import pydantic_core' >/dev/null 2>&1; then
  log n-12a-pydantic-core-build-start
  pkg install -y maturin >/dev/null 2>&1 || die pkg-maturin
  TMPD="$HOME/pdc-build"
  rm -rf "$TMPD"; mkdir -p "$TMPD/src" "$TMPD/wheels"
  "$PIP" download --no-deps --quiet 'pydantic<2.12' -d "$TMPD" || die pdc-pydantic-download
  CORE_VER=$("$VENV_PY" - "$TMPD" <<'PY'
import glob, sys, zipfile, re
whl = glob.glob(sys.argv[1] + '/pydantic-*.whl')[0]
z = zipfile.ZipFile(whl)
md = z.read([n for n in z.namelist() if n.endswith('METADATA')][0]).decode()
m = re.search(r'Requires-Dist: pydantic-core==(\S+)', md)
print(m.group(1))
PY
) || die pdc-version-parse
  [ -n "$CORE_VER" ] || die pdc-version-empty
  # sdist качаем курлом напрямую: pip download стал бы готовить метаданные,
  # а для этого ему снова понадобилось бы собрать maturin в isolation
  CORE_URL=$(curl -s "https://pypi.org/pypi/pydantic-core/$CORE_VER/json" | sed -n 's/.*"url": *"\(https:[^"]*\.tar\.gz\)".*/\1/p' | head -n 1)
  [ -n "$CORE_URL" ] || die pdc-url-parse
  curl -sf "$CORE_URL" -o "$TMPD/src/pdc.tar.gz" || die pdc-sdist-download
  tar xzf "$TMPD/src/pdc.tar.gz" -C "$TMPD/src" || die pdc-untar
  srcdir=$(echo "$TMPD"/src/pydantic_core-*/)
  # build.rs гоняет generate_self_schema.py целевым питоном: нужна typing_extensions
  "$PIP" install --quiet typing-extensions || die pdc-typing-extensions
  # Termux python 3.14 новее, чем максимальная версия PyO3 в pydantic-core;
  # stable ABI (abi3) снимает эту проверку.
  # ld.lld на этом Android сегфолтится — линкуем через bfd из binutils.
  (cd "$srcdir" && PYO3_USE_ABI3_FORWARD_COMPATIBILITY=1 RUSTFLAGS="-C link-arg=-fuse-ld=bfd" maturin build --release --interpreter "$VENV_PY" -o "$TMPD/wheels") >"$TMPD/maturin.log" 2>&1 || { tail -n 30 "$TMPD/maturin.log"; die pdc-maturin-build; }
  "$PIP" install --quiet "$TMPD"/wheels/pydantic_core-*.whl "$TMPD"/pydantic-*.whl || die pdc-install
  log n-12b-pydantic-core-done
fi

"$PIP" install --quiet -r "$DEST/requirements.txt" || die pip-install
log n-13-pip-done

# Базы копируем только при первом запуске: данные пользователей не перезаписываем
[ -f "$DATA/jobhunt.db" ] || cp "$APP/data/jobhunt.db" "$DATA/jobhunt.db" || die copy-jobhunt-db
[ -f "$DATA/fsm.db" ] || cp "$APP/data/fsm.db" "$DATA/fsm.db" || die copy-fsm-db
cp "$APP/env" "$DEST/.env" || die copy-env
chmod 600 "$DEST/.env"
log n-14-data-ready
