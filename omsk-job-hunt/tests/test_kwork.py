"""Тесты коллектора Kwork: разбор JSON-острова, нормализация, категории."""

from __future__ import annotations

import unittest

from jobhunt.collectors import kwork
from jobhunt.collectors.kwork import (
    CATEGORY_KEYS,
    KworkError,
    category_for_source,
    collect_category,
    iter_ids,
    parse_state,
    to_vacancy,
)


def _state(items: list[dict]) -> dict:
    return {"wantsListData": {"pagination": {"data": items}}}


def _item(item_id: int = 1, **overrides) -> dict:
    base = {
        "id": item_id,
        "status": "active",
        "name": "&laquo;Сделать бота",
        "description": "Нужен телеграм-бот  для приёма заявок",
        "priceLimit": "5000.00",
        "date_create": "2026-12-19 13:59:24",
        "category_id": 41,
        "user": {"username": "customer1"},
    }
    base.update(overrides)
    return base


class ToVacancyTests(unittest.TestCase):
    def test_normalizes_html_escapes_and_price(self):
        vacancy = to_vacancy(_item())
        self.assertIsNotNone(vacancy)
        assert vacancy is not None
        self.assertEqual(vacancy.key, "kwork:41/1")
        self.assertEqual(vacancy.source, "kwork")
        self.assertIn("«Сделать бота", vacancy.title)
        self.assertEqual(vacancy.salary_from, 5000)
        self.assertEqual(vacancy.url, "https://kwork.ru/projects/view/1")
        self.assertEqual(vacancy.company, "@customer1")

    def test_skips_missing_id_and_closed_status(self):
        self.assertIsNone(to_vacancy({"id": None}))
        self.assertIsNone(to_vacancy(_item(status="archive")))
        self.assertIsNone(to_vacancy(_item(name="   ")))

    def test_zero_or_bad_price_stays_none(self):
        vacancy = to_vacancy(_item(priceLimit="0"))
        assert vacancy is not None
        self.assertIsNone(vacancy.salary_from)
        vacancy = to_vacancy(_item(priceLimit="договорная"))
        assert vacancy is not None
        self.assertIsNone(vacancy.salary_from)

    def test_unknown_category_lands_in_other(self):
        vacancy = to_vacancy(_item(category_id=999))
        assert vacancy is not None
        self.assertEqual(category_for_source(vacancy.source_id), "other")


class ParseStateTests(unittest.TestCase):
    def test_parses_valid_items_and_drops_garbage(self):
        vacancies = parse_state(_state([_item(1), {"no": "id"}, _item(2)]))
        self.assertEqual([v.source_id for v in vacancies], ["41/1", "41/2"])

    def test_empty_page_returns_nothing(self):
        self.assertEqual(parse_state(_state([])), [])
        self.assertEqual(parse_state({"wantsListData": {}}), [])


class StateDataTests(unittest.TestCase):
    def _blob(self) -> str:
        head = '<script>window.A="x";window.stateData='
        return (
            head
            + '{"wantsListData":{"pagination":{"data":[{"id":5}]}}};window.B="y"</script>'
        )

    def test_extracts_statedata_from_script_blob(self):
        data = kwork._state_data(self._blob())
        self.assertEqual(data["wantsListData"]["pagination"]["data"][0]["id"], 5)

    def test_raises_when_no_wants_marker(self):
        with self.assertRaisesRegex(KworkError, "нет данных"):
            kwork._state_data("<html><body>пусто</body></html>")

    def test_raises_on_broken_json(self):
        page = '<script>window.stateData={"wantsListData":</script>'
        with self.assertRaises(KworkError):
            kwork._state_data(page)


class CategoryTests(unittest.TestCase):
    def test_iter_ids_expands_known_keys_without_duplicates(self):
        ids = iter_ids(("texts", "texts"))
        expected = set(CATEGORY_KEYS["texts"])
        self.assertEqual(set(ids), expected)
        self.assertEqual(len(ids), len(expected))

    def test_category_for_source_maps_all_known_categories(self):
        for key, ids in CATEGORY_KEYS.items():
            if not ids:
                continue
            self.assertEqual(category_for_source(f"{ids[0]}/77"), key)
        self.assertEqual(category_for_source("999/77"), "other")
        self.assertEqual(category_for_source("junk"), "other")


class CollectCategoryTests(unittest.TestCase):
    def test_collects_single_page_via_fake_opener(self):
        import json

        payload = _state([_item(1), _item(2)])

        def opener(url: str) -> str:
            return "<script>window.stateData=" + json.dumps(payload) + "</script>"

        vacancies = collect_category(41, pages=1, opener=opener)
        self.assertEqual(len(vacancies), 2)

    def test_second_identical_page_stops_collection(self):
        import json

        payload = _state([_item(1)])

        def opener(url: str) -> str:
            return "<script>window.stateData=" + json.dumps(payload) + "</script>"

        # Обе страницы отдают те же заказы — вторая не должна ничего добавить.
        vacancies = collect_category(41, pages=3, opener=opener)
        self.assertEqual(len(vacancies), 1)

    def test_kwork_error_breaks_page_loop_and_keeps_first(self):
        import json

        calls = []

        def opener(url: str) -> str:
            calls.append(url)
            if "page=1" in url or "page" not in url:
                return "<script>window.stateData=" + json.dumps(_state([_item(7)])) + "</script>"
            raise KworkError("сеть недоступна")

        vacancies = collect_category(41, pages=2, opener=opener)
        self.assertEqual([v.source_id for v in vacancies], ["41/7"])


if __name__ == "__main__":
    unittest.main()
