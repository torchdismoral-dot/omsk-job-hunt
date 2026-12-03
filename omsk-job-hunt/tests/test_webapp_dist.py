"""Свежесть webapp-dist/: статик-хостинг не должен отставать от исходников.

Папка закоммичена в репозиторий (Netlify раздаёт её без сборки), поэтому
после правки шторки или SECURITY_HEADERS нужно запустить
scripts/build_webapp_dist.py. Эти тесты краснеют, если забыть.
"""

from __future__ import annotations

from pathlib import Path

from jobhunt.web.server import PUBLIC_FILES, SECURITY_HEADERS

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "webapp-dist"
STATIC = ROOT / "src" / "jobhunt" / "web" / "static"
EXTRA_FILES = {"_headers"}
REBUILD = "перегенерируй: python scripts/build_webapp_dist.py"


def test_dist_exists_with_expected_files():
    names = {path.name for path in DIST.iterdir()} if DIST.is_dir() else set()
    assert names == set(PUBLIC_FILES) | EXTRA_FILES, (
        f"неожиданный состав webapp-dist/: {sorted(names)}; {REBUILD}"
    )


def test_dist_static_matches_source():
    for name in sorted(PUBLIC_FILES):
        assert (DIST / name).read_bytes() == (STATIC / name).read_bytes(), (
            f"webapp-dist/{name} старше исходника; {REBUILD}"
        )


def test_dist_headers_repeat_server_security_headers():
    content = (DIST / "_headers").read_text(encoding="utf-8")
    assert content.startswith("/*\n"), "_headers начинается не с пути /*"
    for name, value in SECURITY_HEADERS.items():
        assert f"  {name}: {value}\n" in content, f"в webapp-dist/_headers нет {name}"
