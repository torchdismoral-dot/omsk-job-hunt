"""Сборка webapp-dist/ — папки статик-хостинга шторки (Cloudflare Pages / Netlify).

HTTP-серверу шторки (src/jobhunt/web/server.py) нужен публичный HTTPS-адрес.
Когда платформа с доменом недоступна, шторку можно держать чистой статикой:
файлы из PUBLIC_FILES + meta.json + _headers. Бэкенд для сохранения настроек
не нужен: sendData идёт через Telegram прямо в бота.

Запуск: python scripts/build_webapp_dist.py
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from jobhunt.web.meta import build_meta  # noqa: E402
from jobhunt.web.server import PUBLIC_FILES, SECURITY_HEADERS  # noqa: E402

STATIC_DIR = ROOT / "src" / "jobhunt" / "web" / "static"
DIST_DIR = ROOT / "webapp-dist"
META_NAME = "meta.json"
HEADERS_NAME = "_headers"


def build_headers_file() -> str:
    """Те же SECURITY_HEADERS, что у сервера, но в формате статик-хостинга."""
    lines = ["/*"]
    lines += [f"  {name}: {value}" for name, value in SECURITY_HEADERS.items()]
    return "\n".join(lines) + "\n"


def main() -> int:
    DIST_DIR.mkdir(parents=True, exist_ok=True)
    for name in sorted(PUBLIC_FILES):
        shutil.copy2(STATIC_DIR / name, DIST_DIR / name)
    (DIST_DIR / META_NAME).write_text(
        json.dumps(build_meta(), ensure_ascii=False), encoding="utf-8"
    )
    (DIST_DIR / HEADERS_NAME).write_text(build_headers_file(), encoding="utf-8")
    print(f"webapp-dist/: {len(PUBLIC_FILES) + 2} файла")
    for path in sorted(DIST_DIR.iterdir()):
        print(f"  {path.name} ({path.stat().st_size} байт)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
