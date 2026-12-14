from datetime import datetime, timezone
from jobhunt.collectors import telegram_web


def test_parse_messages_extracts_text_date_and_link():
    page = '''
    <div class="tgme_widget_message_wrap js-widget_message_wrap">
      <div class="tgme_widget_message" data-post="omsk_vakansii/10">
        <div class="tgme_widget_message_text js-message_text" dir="auto">Вакансия<br/>Оператор &amp; кассир</div>
        <a class="tgme_widget_message_date" href="https://t.me/omsk_vakansii/10"><time datetime="2026-12-01T09:00:00+00:00"></time></a>
      </div>
    </div></div>
    '''

    messages = telegram_web._parse_messages("omsk_vakansii", page, 30)

    assert len(messages) == 1
    assert messages[0].id == 10
    assert messages[0].text == "Вакансия\nОператор & кассир"
    assert messages[0].url == "https://t.me/omsk_vakansii/10"
    assert messages[0].date == datetime(2026, 12, 1, 9, tzinfo=timezone.utc)


def test_scrape_uses_public_page_and_limit(monkeypatch):
    seen = []
    monkeypatch.setattr(
        telegram_web,
        "_get_page",
        lambda channel: seen.append(channel) or '<div class="tgme_widget_message_wrap"><div class="tgme_widget_message" data-post="channel/1"><div class="tgme_widget_message_text">Работа</div></div></div></div>',
    )

    result = telegram_web.scrape("channel", limit=1)

    assert seen == ["channel"]
    assert len(result) == 1
    assert result[0].text == "Работа"
