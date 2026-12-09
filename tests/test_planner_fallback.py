"""Behaviour checks for useful dinner plans when the usual catalogue misses."""
import tempfile
import unittest
from datetime import date
from pathlib import Path

from kitchen import INGREDIENTS, Kitchen, KitchenError, fallback_catalog, match_recipe
from simple_meals import SIMPLE_RECIPES


class PlannerFallbackTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.day = date(2026, 12, 2)
        self.fridge = Kitchen(Path(self.tmp.name) / "fallback.sqlite3")
        self.fridge.setup()
        self.options = {"servings": 2, "max_buy": 0, "focus": "牛肉", "excludes": []}

    def add(self, name="牛肉", quantity=1000, expiry="2026-12-05"):
        self.fridge.add([{"name": name, "quantity": quantity, "unit": "g", "expiry": expiry}],
                        action_id=f"add-{name}-{quantity}-{expiry}")

    def stock(self):
        return {row["id"]: (row["name"], row["quantity"], row["expiry"])
                for row in self.fridge.state(self.day)["lots"]}

    def test_beef_with_enough_stock_is_ready_without_shopping(self):
        self.add()
        for limit in (0, 1):
            with self.subTest(max_buy=limit):
                plan = self.fridge.plan({**self.options, "max_buy": limit}, self.day)
                ready = [menu for menu in plan["matched"] if not menu["missing"]]
                self.assertTrue(ready)
                self.assertTrue(all(any(item["name"] == "牛肉" for item in menu["needed"])
                                    for menu in ready))
                self.assertEqual(plan["options"]["max_buy"], limit)

    def test_simple_dish_cooks_and_undo_restores_original_lots(self):
        self.add(quantity=120, expiry="2026-12-03")
        self.add(quantity=880, expiry="2026-12-06")
        self.add("高麗菜", 500)
        before = self.stock()
        plan = self.fridge.plan(self.options, self.day)
        menu = next(menu for menu in plan["matched"] if menu["id"] == "simple-beef")
        event = self.fridge.cook(menu["id"], self.options, action_id="cook-beef", today=self.day)
        self.assertEqual([item["quantity"] for item in event["lots"]], [120, 180])
        cabbage_before = {key: value for key, value in before.items() if value[0] == "高麗菜"}
        cabbage_after = {key: value for key, value in self.stock().items() if value[0] == "高麗菜"}
        self.assertEqual(cabbage_before, cabbage_after)
        self.fridge.undo_cook(event["id"], action_id="undo-beef")
        self.assertEqual(self.stock(), before)

    def test_insufficient_beef_reports_shortfall_and_blocks_cooking(self):
        self.add(quantity=100)
        plan = self.fridge.plan(self.options, self.day)
        self.assertEqual(plan["matched"], [])
        self.assertIsNotNone(plan["closest"])
        self.assertTrue(plan["closest"]["missing"])
        allowed = self.fridge.plan({**self.options, "max_buy": 1}, self.day)
        self.assertTrue(allowed["matched"])
        self.assertTrue(all(menu["missing"] for menu in allowed["matched"]))
        simple = next(menu for menu in allowed["matched"] if menu["id"] == "simple-beef")
        self.assertEqual(simple["missing"], [{"name": "牛肉", "quantity": 200, "unit": "g"}])
        before = self.stock()
        with self.assertRaises(KitchenError):
            self.fridge.cook(simple["id"], self.options, action_id="cook-short", today=self.day)
        self.assertEqual(self.stock(), before)

    def test_expired_beef_is_never_allocated(self):
        self.add(expiry="2026-12-01")
        plan = self.fridge.plan({**self.options, "max_buy": 1}, self.day)
        self.assertTrue(plan["matched"])
        for menu in plan["matched"]:
            self.assertTrue(any(item["name"] == "牛肉" for item in menu["missing"]))
            self.assertFalse(any(item["name"] == "牛肉" for item in menu["allocated"]))

    def test_excluding_seasonings_still_allows_plain_beef(self):
        self.add()
        plan = self.fridge.plan({**self.options, "excludes": ["油", "醬油"]}, self.day)
        self.assertTrue(plan["matched"])
        for menu in plan["matched"]:
            self.assertFalse({"食用油", "醬油"}.intersection(item["name"] for item in menu["needed"]))
        self.assertIn("simple-beef", {menu["id"] for menu in plan["matched"]})

    def test_conflicting_focus_and_exclusion_remain_explicit(self):
        self.add()
        plan = self.fridge.plan({**self.options, "excludes": ["牛肉"]}, self.day)
        self.assertEqual(plan["matched"], [])
        self.assertIn("同時", plan["message"])
        self.assertEqual(plan["options"]["focus"], "牛肉")
        self.assertEqual(plan["options"]["excludes"], ["牛肉"])
        self.assertFalse(any(item["name"] == "牛肉"
                             for menu in plan["alternatives"] for item in menu["needed"]))

    def test_simple_recipe_units_and_servings_are_computable(self):
        for recipe in SIMPLE_RECIPES:
            with self.subTest(recipe=recipe["id"]):
                menu = match_recipe(recipe, [], 3, self.day)
                self.assertEqual(menu["servings"], 3)
                self.assertEqual(len(menu["missing"]), len(recipe["ingredients"]))
                for item in menu["needed"]:
                    self.assertEqual(item["unit"], INGREDIENTS[item["name"]]["unit"])
                    self.assertGreater(item["quantity"], 0)
                self.assertTrue(menu["steps"])

    def test_unknown_ingredient_is_not_given_an_invented_cooking_method(self):
        self.add("未知自訂食材", 400)
        plan = self.fridge.plan({**self.options, "focus": "未知自訂食材"}, self.day)
        self.assertEqual(fallback_catalog("未知自訂食材"), [])
        self.assertEqual(plan["matched"], [])
        self.assertIn("沒有", plan["message"])
        self.assertEqual(plan["options"]["focus"], "未知自訂食材")
        self.assertFalse(any(item["name"] == "未知自訂食材"
                             for menu in plan["alternatives"] for item in menu["needed"]))

    def test_pantry_first_ranks_rice_from_raw_stock_and_drops_unrelated_dishes(self):
        self.add("米", 1000)
        self.add("香菇", 200)
        self.add("紅蘿蔔", 200)
        self.add("香腸", 1)
        options = {**self.options, "focus": "", "max_buy": 1}
        plan = self.fridge.plan(options, self.day)
        first = plan["matched"][0]
        self.assertEqual(first["name"], "香菇紅蘿蔔炊飯")
        self.assertEqual(first["missing"], [])
        self.assertEqual({row["name"]: row["quantity"] for row in first["stock_used"]},
                         {"米": 160, "香菇": 100, "紅蘿蔔": 100})
        self.assertNotIn("simple-bok-choy", [meal["id"] for meal in plan["matched"]])
        self.assertNotIn("simple-rice", [meal["id"] for meal in plan["matched"]])
        self.assertFalse(plan["needs_discovery"])

    def test_a_seasoning_alone_does_not_make_an_unrelated_dish_a_match(self):
        self.fridge.add([{"name": "醬油", "quantity": 50, "unit": "mL"}], action_id="seasoning-fixture")
        plan = self.fridge.plan({**self.options, "focus": "", "max_buy": 5}, self.day)
        self.assertEqual(plan["matched"], [])
        self.assertIsNone(plan["closest"])


if __name__ == "__main__":
    unittest.main()
