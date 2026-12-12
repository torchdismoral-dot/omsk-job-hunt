from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "src" / "jobhunt" / "web" / "static"
HTML = (STATIC / "index.html").read_text(encoding="utf-8")
CSS = (STATIC / "styles.css").read_text(encoding="utf-8")


def test_mobile_card_places_actions_below_full_width_summary():
    assert '<div class="vacancy-heading">' in HTML
    assert ".vacancy-heading {\n  display: grid;\n  grid-template-columns: minmax(0, 1fr);" in CSS
    assert "@media (min-width: 480px)" in CSS
    assert "grid-template-columns: minmax(0, 1fr) auto;" in CSS
    assert ".vacancy-summary {\n  display: block;\n  width: 100%;" in CSS


def test_card_titles_and_salary_do_not_break_every_few_characters():
    assert '<h3 data-field="title" class="mt-3 text-lg font-bold leading-snug tracking-tight"></h3>' in HTML
    assert ".vacancy-summary [data-field=\"title\"]" in CSS
    assert "word-break: normal;" in CSS
    assert ".salary-value {\n  max-width: 100%;\n  overflow-wrap: normal;\n  word-break: keep-all;" in CSS


def test_card_surface_and_text_colors_are_explicit_for_both_themes():
    assert ".vacancy-card {\n  border-color: var(--card-line);\n  background: var(--card-bg);\n  color: var(--card-ink);" in CSS
    assert ":root.dark {" in CSS
    assert "--card-bg: #18181b;" in CSS
    assert "--card-bg: #ffffff;" in CSS
    assert ":root:not(.dark) .theme-option.is-active" in CSS
    assert ".dark .theme-option.is-active" in CSS
    assert ".vacancy-summary [data-field=\"salary\"] {\n  color: var(--card-salary);" in CSS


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
