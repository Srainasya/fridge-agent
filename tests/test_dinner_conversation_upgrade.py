import asyncio
import unittest
from unittest.mock import AsyncMock, patch
from talk import new_dinner_fallback, recognize_options
from recipe_translation import translate_public_suggestions

class UpgradeTests(unittest.TestCase):
    def test_new_vs_followup(self):
        previous = recognize_options('三人份，想用豆腐，只要私房食譜')
        self.assertTrue(new_dinner_fallback('我想吃牛肉', previous))
        self.assertTrue(new_dinner_fallback('下一道菜', previous))
        self.assertFalse(new_dinner_fallback('改成公開食譜', previous))
        self.assertFalse(new_dinner_fallback('不要加雞蛋', previous))
        self.assertFalse(new_dinner_fallback('改用牛肉', previous))
        self.assertEqual(recognize_options('我想吃牛肉')['servings'], 1)

    def test_batch_translation_preserves_calculation(self):
        row = {'name':'Cornmeal','measure':'1 1/4 cup','status':'missing','missing':3,'unit':'g'}
        recipe = {'name':'Cheese Bread','report':{'name':'Cheese Bread','rows':[row]}}
        with patch('recipe_translation.translate_with_ai', new=AsyncMock(return_value='["起司麵包", "玉米粉", "1 1/4 杯"]')):
            asyncio.run(translate_public_suggestions([recipe]))
        self.assertEqual(recipe['name_zh'], '起司麵包')
        self.assertEqual(row['name_zh'], '玉米粉')
        self.assertEqual(row['measure_zh'], '1 1/4 杯')
        self.assertEqual(row['missing'], 3)
        self.assertEqual(row['name'], 'Cornmeal')
        self.assertFalse(recipe['translation_partial'])

    def test_reject_changed_quantity(self):
        row = {'name':'Butter','measure':'2 tsp'}
        recipe = {'report':{'name':'Cake','rows':[row]}}
        with patch('recipe_translation.translate_with_ai', new=AsyncMock(return_value='["蛋糕", "奶油", "3 茶匙"]')):
            asyncio.run(translate_public_suggestions([recipe]))
        self.assertNotIn('measure_zh', row)
        self.assertTrue(recipe['translation_partial'])

if __name__ == '__main__': unittest.main()
