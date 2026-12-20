from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "src" / "jobhunt" / "web" / "static"
HTML = (STATIC / "index.html").read_text(encoding="utf-8")
CSS = (STATIC / "styles.css").read_text(encoding="utf-8")


def test_card_keeps_actions_separate_from_full_width_summary():
    card = HTML.split('<template id="card-template">')[1].split('</template>')[0]
    assert '<div class="vacancy-summary">' in card
    assert card.index('data-field="title"') < card.index('class="vacancy-actions"')
    assert '<button type="button" data-toggle aria-expanded="false"' in card
    assert 'grid-template-columns: minmax(0, 1fr)' in CSS
    assert 'overflow-wrap: anywhere' in CSS
    assert 'font-variant-numeric: tabular-nums' in CSS


def test_card_theme_and_dock_match_markup():
    assert 'background: var(--card-bg)' in CSS
    for theme in (':root {', ':root.dark {'):
        tokens = CSS.split(theme, 1)[1].split('}', 1)[0]
        for token in ('--card-bg:', '--card-muted:', '--card-salary:', '--card-line:'):
            assert token in tokens
    dock = HTML.split('<nav id="tabs"', 1)[1].split('</nav>', 1)[0]
    assert dock.count('data-tab=') == 6
    assert 'grid-template-columns: repeat(6, minmax(0, 1fr))' in CSS
    assert 'calc(var(--bottom-safe) + .5rem)' in CSS


def test_tailwind_config_runs_after_tailwind_is_available():
    tailwind = '<script src="https://cdn.tailwindcss.com"></script>'
    config = '<script src="tailwind-config.js"></script>'
    assert tailwind in HTML and config in HTML
    assert HTML.index(tailwind) < HTML.index(config)
    assert 'src="https://cdn.tailwindcss.com" defer' not in HTML


def test_theme_bootstrap_and_switch_remain_connected():
    config = (STATIC / "tailwind-config.js").read_text(encoding="utf-8")
    APP = (STATIC / "app.js").read_text(encoding="utf-8")
    assert "darkMode: 'class'" in config
    assert "document.documentElement.classList.toggle('dark', dark)" in config
    assert "applyScheme();" in config
    assert "function setTheme(mode)" in APP
    assert "applyScheme();\n  syncThemeSwitch();" in APP
    assert "data-theme=\"light\"" in HTML
    assert "data-theme=\"dark\"" in HTML
    assert "data-theme=\"system\"" in HTML


def test_generated_dist_matches_mobile_card_source():
    dist = ROOT / "webapp-dist"
    for name in ("index.html", "styles.css"):
        assert (dist / name).read_bytes() == (STATIC / name).read_bytes(), (
            f"webapp-dist/{name} устарел; запусти scripts/build_webapp_dist.py"
        )
