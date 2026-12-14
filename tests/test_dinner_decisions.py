import unittest
from datetime import date
from talk import prepare_dinner_request
from kitchen import plan_options, plan_menus
from dinner_discovery import candidate_queries, public_suggestion

class DecisionTests(unittest.TestCase):
    def setUp(self):
        self.day = date(2026,12,11)
        self.lots = [{'name':'雞蛋','quantity':2,'unit':'顆','expiry':None}]
    def ask(self,text,prev=None,lots=None):
        return prepare_dinner_request(text,prev,self.lots if lots is None else lots,[],self.day.isoformat())
    def test_missing_first_then_confirm(self):
        first = self.ask('接下來我想用巧克力')
        self.assertEqual(first['focus'],'巧克力')
        self.assertEqual(first['awaiting'],'missing')
        result = plan_menus(self.lots,plan_options(first),self.day,[])
        self.assertFalse(result['needs_discovery'])
        self.assertIn('私房食譜也沒有',result['message'])
        self.assertEqual(result['matched'],[])
        second = self.ask('我就想用巧克力',first)
        self.assertEqual(second['recipe_source'],'public')
        self.assertNotIn('awaiting',second)
        self.assertTrue(second['confirm_missing'])
        self.assertTrue(plan_menus(self.lots,plan_options(second),self.day,[])['needs_discovery'])
    def test_source_choice_and_stock(self):
        first=self.ask('想用巧克力',lots=[{'name':'巧克力','quantity':100,'unit':'g','expiry':None}])
        self.assertEqual(first['awaiting'],'source')
        public=self.ask('改成公開食譜，仍想用巧克力',first)
        self.assertEqual(public['recipe_source'],'public')
        self.assertNotIn('awaiting',public)
        stock=self.ask('依現有食材做私房食譜',first)
        self.assertEqual(stock['focus'],'')
        self.assertEqual(stock['recipe_source'],'private')
        self.assertEqual(stock['max_buy'],0)
    def test_public_unknown_term(self):
        self.assertEqual(candidate_queries({'focus':'巧克力','excludes':[]},[]),['巧克力'])
        plan={'options':{'focus':'巧克力','excludes':[],'max_buy':1},'today':self.day.isoformat(),'discovery':{'search_term':'chocolate'}}
        summary={'id':'123','name':'Chocolate cake'}
        detail={'live':True,'name':'Chocolate cake','ingredients':[{'name':'Dark Chocolate','measure':'100g'}]}
        self.assertIsNotNone(public_suggestion(summary,detail,[],plan))
        detail['ingredients']=[{'name':'Chicken','measure':'100g'}]
        self.assertIsNone(public_suggestion(summary,detail,[],plan))
