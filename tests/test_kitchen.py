import concurrent.futures
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch
from urllib.error import URLError

import recipe_api
from kitchen import DATA, Kitchen, KitchenError, demo_receipt, normalize_row, receipt_hash, rows_from_csv, shopping_csv
from talk import recognize_options
from web_demo import preview_bytes


class FridgeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.day = date(2026, 12, 1)
        self.fridge = Kitchen(Path(self.tmp.name) / "test.sqlite3")
        self.fridge.setup(seed=True, today=self.day)
        self.options = {"servings": 2, "max_buy": 0, "excludes": ["雞蛋"], "focus": "豆腐"}

    def add_sample(self):
        preview = demo_receipt()
        return self.fridge.add(preview["rows"], action_id="receipt-1", fingerprint=preview["fingerprint"])

    def total_tofu(self):
        return sum(row["quantity"] for row in self.fridge.state(today=self.day)["lots"]
                   if row["name"] == "豆腐" and (row["days"] is None or row["days"] >= 0))

    def test_labeled_expired_lot_is_excluded(self):
        plan = self.fridge.plan({**self.options, "focus": "豆腐", "max_buy": 2}, self.day)
        match = next(dish for dish in plan["matched"] if dish["id"] == "tomato-tofu")
        self.assertEqual(match["missing"], [
            {"name": "豆腐", "quantity": 180, "unit": "g"},
            {"name": "番茄", "quantity": 200, "unit": "g"},
        ])

    def test_preview_is_read_only_and_import_changes_menu(self):
        image = (DATA / "demo_receipt.png").read_bytes()
        with patch("receipt_flow.recognize_photo", return_value=demo_receipt()["rows"]) as recognize:
            preview = preview_bytes("demo_receipt.png", image)
        recognize.assert_awaited_once_with(image, "image/png")
        self.assertEqual(self.total_tofu(), 120)
        self.assertEqual(len(preview["rows"]), 2)
        self.assertEqual(preview["fingerprint"], receipt_hash(image))
        self.fridge.add(preview["rows"], action_id="receipt-1", fingerprint=preview["fingerprint"])
        self.assertEqual(self.total_tofu(), 420)
        self.assertEqual(self.fridge.plan(self.options, self.day)["matched"][0]["id"], "tomato-tofu")

    def test_duplicate_receipt_and_idempotent_confirmation(self):
        original = self.add_sample()
        self.assertTrue(self.add_sample()["replayed"])
        self.assertEqual(original["id"], "receipt-1")
        sample = demo_receipt()
        with self.assertRaisesRegex(KitchenError, "已入庫"):
            self.fridge.add(sample["rows"], action_id="receipt-2", fingerprint=sample["fingerprint"])
        self.assertEqual(self.total_tofu(), 420)

    def test_earliest_lot_cooking_and_undo(self):
        self.add_sample()
        cooked = self.fridge.cook("tomato-tofu", self.options, action_id="cook-1", today=self.day)
        tofu = [row for row in cooked["lots"] if row["name"] == "豆腐"]
        self.assertEqual([row["quantity"] for row in tofu], [120, 180])
        self.assertEqual(self.total_tofu(), 120)
        self.assertTrue(self.fridge.cook("tomato-tofu", self.options, action_id="cook-1", today=self.day)["replayed"])
        self.fridge.undo_cook(cooked["id"], action_id="undo-1")
        self.assertEqual(self.total_tofu(), 420)
        with self.assertRaises(KitchenError):
            self.fridge.undo_cook(cooked["id"], action_id="undo-2")

    def test_concurrent_confirmation_allocates_stock_once(self):
        self.add_sample()
        def confirm(number):
            try:
                self.fridge.cook("tomato-tofu", self.options, action_id=f"cook-{number}", today=self.day)
                return True
            except KitchenError:
                return False
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as tasks:
            self.assertEqual(sum(tasks.map(confirm, [1, 2])), 1)
        self.assertEqual(self.total_tofu(), 120)

    def test_unknown_units_and_failed_cook_preserve_stock(self):
        with self.assertRaises(KitchenError):
            normalize_row({"name": "豆腐", "quantity": 1, "unit": "盒"})
        with self.assertRaises(KitchenError):
            self.fridge.cook("tomato-tofu", self.options, action_id="cook-1", today=self.day)
        self.assertEqual(self.total_tofu(), 120)
        self.assertEqual(self.fridge.state(today=self.day)["history"], [])

    def test_scaled_servings_preferences_and_follow_up(self):
        self.add_sample()
        initial = recognize_options("兩人份，不吃蛋，想用豆腐，最多補買兩種")
        new = recognize_options("改成三人份，不買", initial)
        self.assertEqual(new, {"servings": 3, "max_buy": 0, "excludes": ["雞蛋"], "focus": "豆腐"})
        menu = self.fridge.plan(new, self.day)["closest"]
        self.assertEqual(menu["needed"][0]["quantity"], 450)
        candidates = self.fridge.plan({**new, "max_buy": 2, "focus": ""}, self.day)["matched"]
        self.assertFalse(any(item["name"] == "雞蛋" for recipe in candidates for item in recipe["needed"]))

    def test_exact_family_recipe_has_its_own_quantities_and_no_alternatives(self):
        selection = {**self.options, "focus": "牛肉", "recipe_id": "tomato-tofu", "servings": 3}
        plan = self.fridge.plan(selection, self.day)
        self.assertEqual(plan["options"]["recipe_id"], "tomato-tofu")
        self.assertEqual(plan["options"]["focus"], "")
        self.assertEqual(plan["matched"], [])
        self.assertEqual(plan["alternatives"], [])
        self.assertFalse(plan["needs_discovery"])
        self.assertEqual(plan["closest"]["id"], "tomato-tofu")
        self.assertEqual(plan["closest"]["needed"][0]["quantity"], 450)
        self.add_sample()
        ready = self.fridge.plan({**selection, "servings": 2}, self.day)
        self.assertEqual([recipe["id"] for recipe in ready["matched"]], ["tomato-tofu"])

    def test_exact_family_recipe_is_checked_against_exclusions_and_whitelist(self):
        plan = self.fridge.plan({**self.options, "recipe_id": "tomato-eggs"}, self.day)
        self.assertEqual(plan["matched"], [])
        self.assertIsNone(plan["closest"])
        self.assertEqual(plan["alternatives"], [])
        self.assertIn("雞蛋", plan["message"])
        with self.assertRaisesRegex(KitchenError, "家庭食譜本"):
            self.fridge.plan({**self.options, "recipe_id": "simple-egg"}, self.day)
        with self.assertRaisesRegex(KitchenError, "這次選定"):
            self.fridge.cook("scallion-tofu", {**self.options, "recipe_id": "tomato-tofu"},
                             action_id="cook-wrong-selected-recipe", today=self.day)

    def test_normalize_csv_and_excel_output(self):
        rows = rows_from_csv("食材,數量,單位\n板豆腐,0.3,kg\n".encode("utf-8-sig"))
        self.assertEqual(normalize_row(rows[0])["units"], 300_000)
        self.assertIn("番茄,200,g", shopping_csv([
            {"name": "番茄", "quantity": 200, "unit": "g"}
        ]).decode("utf-8-sig"))

    @patch("recipe_api.fetch")
    def test_public_api_search_filters_results_and_formats_source(self, fetch):
        fetch.return_value = {"meals": [{"idMeal": "52772", "strMeal": "Recipe fixture"}]}
        result = recipe_api.search("chicken breast", "themealdb")
        fetch.assert_called_once_with("filter", i="chicken_breast")
        self.assertTrue(result["live"])
        self.assertEqual(result["results"][0]["url"], "https://www.themealdb.com/meal/52772")

    @patch("recipe_api.fetch", side_effect=URLError("offline fixture"))
    def test_public_recipe_fallback_retains_provenance(self, fetch):
        result = recipe_api.search("豆腐", "themealdb")
        self.assertFalse(result["live"])
        self.assertEqual(result["source"], "TheMealDB")
        self.assertEqual(result["results"], [])
        self.assertIn("私房菜", result["message"])

    def test_saved_household_preferences_reopen(self):
        self.fridge.save_excludes(["蛋", "花生", "雞蛋"])
        reopened = Kitchen(self.fridge.path)
        self.assertEqual(reopened.state(today=self.day)["excludes"], ["雞蛋", "花生"])


if __name__ == "__main__":
    unittest.main()
