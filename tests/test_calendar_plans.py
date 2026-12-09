import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from calendar_records import answer_record_question, recognize_record_question
from kitchen import Kitchen, KitchenError, RECIPES


class CalendarPlanTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.database = Path(directory.name) / "kitchen.sqlite3"
        self.kitchen = Kitchen(self.database)
        self.kitchen.setup()
        clock = patch("kitchen.today_local", return_value=date(2026, 12, 8))
        clock.start()
        self.addCleanup(clock.stop)

    def test_dinner_can_be_scheduled_replaced_and_cleared_without_stock_or_journal_changes(self):
        day = "2026-12-08"
        first, replacement = RECIPES[:2]
        expected = {"recipe_id": first["id"], "name": first["name"]}
        before = self.kitchen.state()
        self.assertEqual(self.kitchen.set_calendar_dinner(day, first["id"]),
                         {"date": day, "planned_dinner": expected})

        reopened = Kitchen(self.database)
        stored = reopened.calendar()
        self.assertEqual(stored["planned_dinner"], expected)
        self.assertEqual(stored["days"][7]["dinner_count"], 1)
        self.assertEqual(stored["events"], [])
        self.assertEqual(reopened.state(), before)

        self.kitchen.set_calendar_dinner(day, replacement["id"])
        self.kitchen.set_calendar_dinner("2027-01-01", first["id"])
        self.assertEqual(reopened.calendar()["planned_dinner"]["recipe_id"], replacement["id"])
        self.assertEqual(reopened.calendar("2027-01", "2027-01-01")["planned_dinner"], expected)
        self.assertEqual(self.kitchen.set_calendar_dinner(day, ""), {"date": day, "planned_dinner": None})
        self.assertIsNone(reopened.calendar()["planned_dinner"])
        self.assertEqual(reopened.calendar()["days"][7]["dinner_count"], 0)
        self.assertEqual(reopened.state(), before)

    def test_dinner_rejects_previous_or_malformed_dates_and_unavailable_recipe_ids(self):
        recipe = RECIPES[0]["id"]
        for day, recipe_id in (("2026-12-07", recipe), ("2026-12-07", ""), ("20261209", recipe),
                               ("2026-12-32", recipe), (None, recipe), ("2026-12-09", "external-meal"),
                               ("2026-12-09", None)):
            with self.subTest(day=day, recipe_id=recipe_id), self.assertRaises(KitchenError):
                self.kitchen.set_calendar_dinner(day, recipe_id)
        self.assertFalse(any(day["dinner_count"] for day in self.kitchen.calendar()["days"]))

    def test_only_remaining_dated_lots_are_shown_and_counted_in_the_right_month(self):
        until = "2026-12-09"
        self.kitchen.add([
            {"name": "豆腐", "quantity": "0.125", "unit": "kg", "location": "冷藏", "expiry": until},
            {"name": "番茄", "quantity": 100, "unit": "g", "expiry": until},
            {"name": "牛肉", "quantity": 300, "unit": "g", "expiry": until},
            {"name": "雞蛋", "quantity": 3, "unit": "顆", "expiry": "2027-01-01"},
            {"name": "白飯", "quantity": 100, "unit": "g"},
        ], action_id="fixture-stock")
        tomato = next(lot for lot in self.kitchen.snapshot() if lot["name"] == "番茄")
        self.kitchen.delete_lot(tomato["id"], action_id="remove-tomato")
        self.kitchen.cook("simple-beef", {"servings": 2}, action_id="cook-beef")
        calendar = self.kitchen.calendar("2026-12", until)
        self.assertEqual(calendar["expiring_lots"], [
            {"name": "豆腐", "quantity": 125, "unit": "g", "location": "冷藏", "expiry": until},
        ])
        self.assertEqual(calendar["days"][8]["expiry_count"], 1)
        january = self.kitchen.calendar("2027-01", "2027-01-01")
        self.assertEqual(january["expiring_lots"][0]["name"], "雞蛋")
        self.assertEqual(january["days"][0]["expiry_count"], 1)

    def test_calendar_assistant_resolves_expiry_and_planned_dinner_separately(self):
        today = date(2026, 12, 8)
        self.kitchen.add([
            {"name": "豆腐", "quantity": 125, "unit": "g", "expiry": "2026-12-10"},
            {"name": "雞蛋", "quantity": 2, "unit": "顆"},
        ], action_id="calendar-expiry-fixture")
        self.kitchen.set_calendar_dinner("2026-12-11", RECIPES[0]["id"])
        expiry = recognize_record_question("這三天有哪些食材到期？", {}, today, "2026-12-06")
        self.assertEqual((expiry["start"], expiry["end"]), ("2026-12-08", "2026-12-10"))
        report = answer_record_question(self.kitchen, expiry, {}, today, "")
        self.assertIn("豆腐 125 g", report["answer"])
        self.assertIn("未填日期，包含 雞蛋", report["answer"])
        self.assertEqual(report["references"][0]["target"], "expiry")
        planned = recognize_record_question("週五排了什麼？", {}, today, "")
        scheduled = answer_record_question(self.kitchen, planned, {}, today, "")
        self.assertIn(RECIPES[0]["name"], scheduled["answer"])
        self.assertEqual(scheduled["references"], [{"date": "2026-12-11", "target": "dinner", "event_id": ""}])
        cooked = recognize_record_question("上週有煮過這道嗎？", scheduled["context"], today, "")
        self.assertIn("沒有符合條件的烹煮紀錄",
                      answer_record_question(self.kitchen, cooked, scheduled["context"], today, "")["answer"])
