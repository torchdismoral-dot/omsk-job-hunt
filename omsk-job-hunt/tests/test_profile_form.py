import re
from pathlib import Path

STATIC = Path(__file__).resolve().parent.parent / "src" / "jobhunt" / "web" / "static"
HTML = (STATIC / "index.html").read_text(encoding="utf-8")
JS = (STATIC / "app.js").read_text(encoding="utf-8")


def test_profile_form_has_three_fields_and_save_button():
    for field, name in (
        ("profile-skills", "skills"),
        ("profile-experience", "experience"),
        ("profile-education", "education"),
    ):
        assert re.search(rf'<textarea id="{field}" name="{name}"', HTML)
    assert re.search(r'<form id="profile-form"', HTML)
    assert re.search(r'<button id="profile-save" type="submit"[^>]*>Сохранить профиль</button>', HTML)


def test_profile_form_sends_fields_to_api_profile():
    assert "call('/api/profile', body, 'POST')" in JS
    assert "body[field] = $('profile-' + field).value.trim()" in JS
    assert "PROFILE_FIELDS = ['skills', 'experience', 'education']" in JS
    assert "showToast('Профиль сохранен')" in JS
    assert "$('profile-form').addEventListener('submit', saveCandidate)" in JS


def test_letter_without_profile_opens_profile_modal_before_request():
    guard = "if (text.hidden && !profileFilled()) return openProfileModal(action);"
    request = "call('/api/generate_cover_letter'"
    assert guard in JS
    assert JS.index(guard) < JS.index(request)


def test_profile_modal_has_go_to_profile_button_and_copy():
    assert 'id="profile-modal-go"' in HTML
    assert "Заполни профиль, и ИИ напишет письмо на основе твоего опыта." in HTML
    assert "$('profile-modal-go').addEventListener('click', goToProfileFromModal)" in JS


def test_webapp_dist_is_rebuilt_from_static():
    dist = STATIC.parent.parent.parent.parent / "webapp-dist"
    assert (dist / "index.html").read_text(encoding="utf-8") == HTML
    assert (dist / "app.js").read_text(encoding="utf-8") == JS


def test_profile_improve_button_and_undo_are_wired():
    assert re.search(r'<button id="profile-improve" type="button"[^>]*>✨ Улучшить с ИИ</button>', HTML)
    assert 'id="profile-improve-review"' in HTML and 'id="profile-improve-undo"' in HTML
    assert "call('/api/profile/improve', body, 'POST', LETTER_TIMEOUT_MS)" in JS
    assert "$('profile-improve').addEventListener('click', improveCandidate)" in JS
    assert "failure.timedOut = error && error.name === 'TimeoutError'" in JS
    assert "Запрос занял слишком много времени" in JS
    assert "$('profile-improve-undo').addEventListener('click', undoImprove)" in JS


def test_loading_skeleton_and_swipe_controls_are_present():
    assert 'class="feed-skeleton"' in HTML
    assert 'id="feed-gesture-hint"' in HTML
    assert 'id="undo-skip"' in HTML
    assert 'id="undo-skip-wrap"' in HTML
    assert 'data-skip aria-label="Пропустить вакансию"' in HTML
    assert "skip.addEventListener('click', () => skipVacancy(item, card))" in JS
    assert 'surface.setPointerCapture(event.pointerId)' in JS
    assert 'function undoSkip()' in JS
    assert "data-detail=\"salary\"" in HTML and "data-detail=\"city\"" in HTML
    assert "hideImproveReview();\n    haptic();\n    showToast('Профиль сохранен')" in JS
