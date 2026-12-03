"""Сборка webapp-dist/ — папки статик-хостинга шторки (Netlify).

Источник правды — src/jobhunt/web/static: файлы из PUBLIC_FILES копируются
как есть, _headers строится из SECURITY_HEADERS сервера. Шторка ходит в API
напрямую (см. API_ORIGIN), поэтому сборка не зависит от запущенного бота.

Запуск: python scripts/build_webapp_dist.py
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from jobhunt.web.server import PUBLIC_FILES, SECURITY_HEADERS  # noqa: E402

STATIC_DIR = ROOT / "src" / "jobhunt" / "web" / "static"
DIST_DIR = ROOT / "webapp-dist"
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
    (DIST_DIR / HEADERS_NAME).write_text(build_headers_file(), encoding="utf-8")
    print(f"webapp-dist/: {len(PUBLIC_FILES) + 1} файла")
    for path in sorted(DIST_DIR.iterdir()):
        print(f"  {path.name} ({path.stat().st_size} байт)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
