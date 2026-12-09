import unittest
from datetime import date

from kitchen import INGREDIENTS, RECIPES, match_recipe
from simple_meals import SIMPLE_RECIPES


class FamilyRecipeTests(unittest.TestCase):
    def test_existing_ids_keep_quantified_inventory_contract(self):
        expected = {
            "tomato-tofu": {"豆腐": 300, "番茄": 200, "青蔥": 10, "醬油": 15, "食用油": 8},
            "scallion-tofu": {"豆腐": 300, "青蔥": 15, "醬油": 15, "食用油": 12},
            "tomato-eggs": {"雞蛋": 3, "番茄": 200, "青蔥": 10, "食用油": 12},
            "egg-rice": {"雞蛋": 2, "白飯": 300, "紅蘿蔔": 60, "青蔥": 10, "食用油": 10, "醬油": 10},
            "carrot-rice": {"白飯": 300, "紅蘿蔔": 120, "青蔥": 10, "食用油": 8, "醬油": 10},
            "sesame-chicken-rice": {"雞胸肉": 180, "白飯": 300, "青蔥": 15, "食用油": 12, "醬油": 12},
            "tomato-chicken-rice": {"雞胸肉": 180, "番茄": 160, "白飯": 300, "青蔥": 10, "食用油": 12, "醬油": 12},
            "cabbage-tofu": {"豆腐": 260, "高麗菜": 200, "白飯": 300, "食用油": 8, "醬油": 15},
        }
        catalog = {recipe["id"]: recipe for recipe in RECIPES}
        for recipe_id, ingredients in expected.items():
            with self.subTest(recipe_id=recipe_id):
                self.assertEqual(catalog[recipe_id]["ingredients"], ingredients)
                self.assertEqual(catalog[recipe_id]["servings"], 2)

    def test_private_catalog_names_sources_and_character_are_distinct(self):
        catalog = [*RECIPES, *SIMPLE_RECIPES]
        self.assertEqual(len({recipe["id"] for recipe in catalog}), len(catalog))
        self.assertEqual(len({recipe["name"] for recipe in catalog}), len(catalog))
        for recipe in catalog:
            with self.subTest(recipe=recipe["name"]):
                self.assertIn(recipe["source"], {"我家的私房菜", "我家的隨手菜"})
                if not recipe["id"].startswith("family-user-"):
                    self.assertTrue(recipe["family_note"])
                    self.assertGreaterEqual(len(recipe["steps"]), 3)
                self.assertNotIn("TheMealDB", recipe["source"])

    def test_new_family_dishes_are_quantified_for_matching(self):
        for recipe in RECIPES:
            with self.subTest(recipe=recipe["id"]):
                self.assertTrue(set(recipe["ingredients"]) <= set(INGREDIENTS) | set(recipe.get("units", {})))
                menu = match_recipe(recipe, [], 3, date(2026, 12, 2))
                self.assertEqual(menu["servings"], 3)
                self.assertEqual(len(menu["missing"]), len(recipe["ingredients"]))
                self.assertTrue(all(row["quantity"] > 0 for row in menu["missing"]))

    def test_surf_land_air_uses_all_three_proteins_and_vegetables(self):
        recipe = next(recipe for recipe in RECIPES if recipe["id"] == "family-surf-land-air")
        self.assertEqual(recipe["name"], "海陸空全餐")
        self.assertTrue({"蝦仁", "牛肉", "雞胸肉", "高麗菜"} <= set(recipe["ingredients"]))
        self.assertTrue(all(recipe["ingredients"][name] > 0 for name in recipe["ingredients"]))


if __name__ == "__main__":
    unittest.main()
