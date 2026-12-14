import asyncio
import unittest
from datetime import date
from unittest.mock import AsyncMock, patch
from kitchen import plan_options, plan_menus, match_recipe
from dinner_discovery import add_public_options
from talk import wants_more_recipes, new_dinner_fallback, classify_dinner_turn

class MoreRecipesTests(unittest.TestCase):
    def setUp(self):
        self.day = date(2026,12,11)
        self.stock = [{'id':'lot', 'name':'豆腐', 'quantity':900000, 'unit':'g', 'expiry':None}]
        self.base = {'focus':'豆腐','servings':3,'max_buy':0,'excludes':['牛奶']}
    def test_followup_is_not_new_conversation(self):
        for text in ['還有其他料理嗎','還有嗎','再推薦三道','這些我都不喜歡']:
            self.assertTrue(wants_more_recipes(text))
            self.assertFalse(new_dinner_fallback(text,self.base))
            self.assertFalse(asyncio.run(classify_dinner_turn(text,self.base,[])))
        self.assertFalse(wants_more_recipes('接下來我想用巧克力'))
    def test_private_pagination_and_exhaustion(self):
        catalog=[{'id':f'local-{i}', 'name':f'豆腐{i}', 'ingredients':{'豆腐':100}, 'units':{'豆腐':'g'}, 'servings':1,'minutes':10,'steps':['cook']} for i in range(8)]
        opts=plan_options({**self.base,'recipe_source':'private'})
        first=plan_menus(self.stock,opts,self.day,catalog)
        self.assertEqual(len(first['matched']),5)
        seen=['private:'+r['id'] for r in first['matched']]
        second=plan_menus(self.stock,plan_options({**opts,'more_recipes':True,'recommended_ids':seen}),self.day,catalog)
        self.assertEqual(len(second['matched']),3)
        self.assertFalse(set(seen)&{'private:'+r['id'] for r in second['matched']})
        seen.extend('private:'+r['id'] for r in second['matched'])
        end=plan_menus(self.stock,plan_options({**opts,'more_recipes':True,'recommended_ids':seen}),self.day,catalog)
        self.assertEqual(end['matched'],[]); self.assertIsNone(end['closest']); self.assertFalse(end['needs_discovery'])
    def test_public_pagination_skips_seen_and_excluded_and_over_budget(self):
        ids=[str(i) for i in range(1,17)]
        summaries=[{'id':i,'name':'Tofu '+i} for i in ids]
        search=AsyncMock(return_value={'live':True,'results':summaries[:12],'additional_results':summaries[12:],'total':16,'search_term':'tofu'})
        async def lookup(i):
            ingredients=[{'name':'Tofu','measure':'100g'}]
            if i=='13': ingredients.append({'name':'Milk','measure':'100ml'})
            if i=='14': ingredients.append({'name':'Beef','measure':'100g'})
            return {'live':True,'name':'Tofu '+i,'ingredients':ingredients}
        details=AsyncMock(side_effect=lookup)
        opts=plan_options({**self.base,'recipe_source':'public','more_recipes':True,'recommended_ids':['public:'+i for i in ids[:12]]})
        plan=plan_menus(self.stock,opts,self.day,[]); plan['trace']=[]
        with patch('dinner_discovery.translate_public_suggestions',new_callable=AsyncMock) as translate:
            asyncio.run(add_public_options(plan,self.stock,search,details))
            translate.assert_awaited_once()
        self.assertEqual([r['id'] for r in plan['public_suggestions']],['15','16'])
        self.assertEqual([c.args[0] for c in details.await_args_list],ids[12:])
        opts['recommended_ids']+=['public:15','public:16']
        plan=plan_menus(self.stock,opts,self.day,[]); plan['trace']=[]
        asyncio.run(add_public_options(plan,self.stock,search,details))
        self.assertFalse(plan.get('public_suggestions')); self.assertIn('沒有其他',plan['public_search_note'])

    def test_slow_detail_does_not_discard_completed_recipes(self):
        summaries=[{'id':str(i),'name':'Tofu '+str(i)} for i in range(1,4)]
        search=AsyncMock(return_value={'live':True,'results':summaries,'total':3,'search_term':'tofu'})
        async def lookup(i):
            if i=='2':
                await asyncio.sleep(0.2)
            return {'live':True,'name':'Tofu '+i,'ingredients':[{'name':'Tofu','measure':'100g'}]}
        opts=plan_options({**self.base,'recipe_source':'public','more_recipes':True,'recommended_ids':['public:1']})
        plan=plan_menus(self.stock,opts,self.day,[]); plan['trace']=[]
        with patch('dinner_discovery.MORE_SEARCH_TIMEOUT',0.05), patch('dinner_discovery.translate_public_suggestions',new_callable=AsyncMock):
            asyncio.run(add_public_options(plan,self.stock,search,lookup))
        self.assertEqual([r['id'] for r in plan['public_suggestions']],['3'])
        self.assertIn('部分',plan['public_search_note'])

    def test_more_has_independent_timeout_and_reports_incomplete(self):
        search=AsyncMock(return_value={'live':True,'results':[{'id':'1','name':'Tofu'}],'total':1,'search_term':'tofu'})
        async def lookup(i):
            await asyncio.sleep(0.03)
            return {'live':True,'name':'Tofu','ingredients':[{'name':'Tofu','measure':'100g'}]}
        opts=plan_options({**self.base,'recipe_source':'public','more_recipes':True})
        plan=plan_menus(self.stock,opts,self.day,[]); plan['trace']=[]
        with patch('dinner_discovery.INITIAL_SEARCH_TIMEOUT',0.01), patch('dinner_discovery.MORE_SEARCH_TIMEOUT',0.2), patch('dinner_discovery.MORE_DETAIL_TIMEOUT',0.1), patch('dinner_discovery.translate_public_suggestions',new_callable=AsyncMock):
            asyncio.run(add_public_options(plan,self.stock,search,lookup))
        self.assertEqual([r['id'] for r in plan['public_suggestions']],['1'])
        plan=plan_menus(self.stock,opts,self.day,[]); plan['trace']=[]
        with patch('dinner_discovery.MORE_DETAIL_TIMEOUT',0.01):
            asyncio.run(add_public_options(plan,self.stock,search,lookup))
        self.assertFalse(plan.get('public_suggestions'))
        self.assertIn('尚未完整取得',plan['public_search_note'])

if __name__=='__main__': unittest.main()
