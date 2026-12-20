"""Тесты коллектора фриланса из Telegram-каналов."""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from jobhunt.collectors.tg_freelance import (
    budget_from_text,
    collect,
    is_order_post,
    replace_source,
)
from jobhunt.normalize import Vacancy


class OrderDetectionTests(unittest.TestCase):
    def test_customer_orders_match(self):
        self.assertTrue(is_order_post("Нужен человек для настройки рекламы. Оплата 3000"))
        self.assertTrue(is_order_post("нужно сделать лендинг за неделю"))
        self.assertTrue(is_order_post("Ищу мастера по перетяжке мебели"))
        self.assertTrue(is_order_post("Работа для студентов: набор текста"))

    def test_job_seeker_posts_do_not_match(self):
        self.assertFalse(is_order_post("Ищу работу в Омске, рассмотрю любые вакансии"))
        self.assertFalse(is_order_post("Приглашаем на работу продавцом"))

    def test_empty_text_is_not_order(self):
        self.assertFalse(is_order_post(""))
        self.assertFalse(is_order_post(None))  # type: ignore[arg-type]


class BudgetTests(unittest.TestCase):
    def test_parses_ruble_amounts(self):
        self.assertEqual(budget_from_text("Бюджет 5000 руб"), 5000)
        self.assertEqual(budget_from_text("оплата 25 000 ₽"), 25000)
        self.assertEqual(budget_from_text("3,5 тыс"), None)  # нет полной цифры — не рискуем

    def test_rejects_dates_and_huge_numbers(self):
        self.assertIsNone(budget_from_text("2026 года выпуска"))
        self.assertIsNone(budget_from_text("номер карты 4276000000000000"))
        self.assertIsNone(budget_from_text(None))


class ReplaceSourceTests(unittest.TestCase):
    def test_keeps_id_but_relabels_source(self):
        base = Vacancy(
            key="telegram_web:ch/1",
            source="telegram_web",
            source_id="ch/1",
            title="Сделать логотип",
            company="@orders",
            url="https://t.me/ch/1",
            description="Бюджет 4000 рублей",
        )
        replaced = replace_source(base)
        self.assertEqual(replaced.key, "tg_freelance:ch/1")
        self.assertEqual(replaced.source, "tg_freelance")
        self.assertEqual(replaced.source_id, "ch/1")
        self.assertEqual(replaced.salary_from, 4000)
        self.assertTrue(replaced.is_remote)


class CollectTests(unittest.TestCase):
    def test_configured_channels_keep_one_off_orders(self):
        from pathlib import Path

        from jobhunt.collectors.kwork import category_for_source
        from jobhunt.config import load_config

        settings = load_config(Path(__file__).resolve().parents[1] / "config.yaml")
        posts = {
            "digitaltender": [
                "Веб-дизайнер\nТип работы: разовая\nЗадача: Разработка дизайна лендинга",
                "Дизайнер\nТип работы: постоянная\nЗадача: Нужно сделать лендинг",
                "Анонс\nТип работы: разовая",
            ],
            "zakaz_design": [
                "Нужен дизайнер на разовый проект: оформить упаковку",
                "Нужен дизайнер на постоянную работу в штат",
                "Открыт к заказам: разовый проект. Предлагаю услуги дизайнера",
            ],
        }

        def scrape(channel, limit):
            return [
                SimpleNamespace(id=i, text=text, url=f"https://t.me/{channel}/{i}", date=None)
                for i, text in enumerate(posts[channel], 1)
            ][:limit]

        self.assertEqual(settings.sources.freelance_channels, tuple(posts))
        found = collect(settings.sources.freelance_channels, scrape)
        self.assertEqual({item.key: category_for_source(item.source_id) for item in found}, {
            "tg_freelance:digitaltender/1": "other", "tg_freelance:zakaz_design/1": "design",
        })

    def test_collect_filters_and_relabels(self):
        messages = [
            SimpleNamespace(
                id=10,
                text="Нужен дизайнер для упаковки чая, бюджет 7000 руб",
                url="https://t.me/ch/10",
                date=None,
            ),
            SimpleNamespace(id=11, text="Весёлый пост без заказов", url="x", date=None),
        ]
        found = collect(["@chan"], lambda channel, limit=30: messages)
        self.assertEqual(len(found), 1)
        vacancy = found[0]
        self.assertEqual(vacancy.source, "tg_freelance")
        self.assertEqual(vacancy.key, "tg_freelance:chan/10")
        self.assertEqual(vacancy.salary_from, 7000)

    def test_scrape_failure_skips_channel(self):
        def broken(channel, limit=30):
            raise RuntimeError("сеть")

        self.assertEqual(collect(["@a"], broken), [])

    def test_multiple_channels_keep_their_names_in_ids(self):
        messages = [SimpleNamespace(id=1, text="нужно сделать сайт", url="u", date=None)]

        def scrape(channel, limit=30):
            return messages

        found = collect(["alpha", "@Beta"], scrape)
        keys = {v.key for v in found}
        self.assertIn("tg_freelance:alpha/1", keys)
        self.assertIn("tg_freelance:beta/1", keys)


if __name__ == "__main__":
    unittest.main()
