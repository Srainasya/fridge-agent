import asyncio
from datetime import date
import unittest
from unittest.mock import AsyncMock
from kitchen import plan_options, plan_menus, family_recipes
from talk import recognize_options, plan_summary
from dinner_discovery import add_public_options

class DinnerSourceTests(unittest.TestCase):
    def setUp(self):
        self.day = date(2026, 12, 10)
        self.lots = [{'id': '1', 'name': '豆腐', 'quantity': 600000, 'unit': 'g', 'expiry': None}]

    def test_default_and_followup(self):
        self.assertEqual(recognize_options('我要用豆腐')['servings'], 1)
        self.assertEqual(plan_options({})['servings'], 1)
        first = recognize_options('兩人份，想用豆腐，只看私房食譜')
        self.assertEqual(first['recipe_source'], 'private')
        second = recognize_options('改成公開食譜', first)
        self.assertEqual(second['recipe_source'], 'public')
        self.assertEqual(second['servings'], 2)
        self.assertEqual(second['focus'], '豆腐')
        self.assertNotIn('recipe_source', recognize_options('不限來源', second))
        self.assertEqual(recognize_options('不要公開食譜')['recipe_source'], 'private')
        self.assertEqual(recognize_options('不要私房食譜')['excludes'], [])

    def test_private_never_discovers_or_uses_simple_recipes(self):
        opts = plan_options(recognize_options('我要用豆腐，只要私房食譜'))
        plan = plan_menus(self.lots, opts, self.day, family_recipes())
        self.assertFalse(plan['needs_discovery'])
        self.assertTrue(plan['matched'] or plan['closest'])
        for menu in plan['matched'] + plan['alternatives'] + ([plan['closest']] if plan['closest'] else []):
            self.assertEqual(menu['source'], '我家的私房菜')
        search = AsyncMock()
        asyncio.run(add_public_options(plan, self.lots, search, AsyncMock()))
        search.assert_not_called()

    def test_public_never_uses_private_and_searches_even_when_local_ready(self):
        opts = plan_options(recognize_options('我要用豆腐，只要公開食譜'))
        plan = plan_menus(self.lots, opts, self.day, family_recipes())
        self.assertTrue(plan['needs_discovery'])
        self.assertEqual(plan['matched'], [])
        self.assertIsNone(plan['closest'])
        self.assertEqual(plan['alternatives'], [])
        search = AsyncMock(return_value={'live': True, 'results': [{'id':'123', 'name':'Tofu dish', 'source':'TheMealDB'}]})
        details = AsyncMock(return_value={'live':True, 'name':'Tofu dish', 'ingredients':[{'name':'Tofu', 'measure':'100g'}]})
        plan["trace"] = []
        asyncio.run(add_public_options(plan, self.lots, search, details))
        self.assertEqual(len(plan['public_suggestions']), 1)
        self.assertIn('Tofu dish', plan_summary(plan))
        self.assertNotIn('最接近的是', plan_summary(plan))

if __name__ == '__main__':
    unittest.main()
