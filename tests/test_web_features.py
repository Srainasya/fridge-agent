"""HTTP checks for the new stock, calendar and PNG download flows."""
import io
import json
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4
from unittest.mock import patch

from PIL import Image

from execution_trace import trace_call
from kitchen import Kitchen, today_local
import kitchen
from web_demo import DemoServer
from recipe_api import PublicRecipeConnectionError


class WebFeatureTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.fridge = Kitchen(Path(self.tmp.name) / "web.sqlite3")
        self.fridge.setup()
        self.fridge.add([{"name": "豆腐", "quantity": 100, "unit": "g"}], action_id=uuid4().hex)
        self.server = DemoServer(0, self.fridge, False)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)
        self.tmp.cleanup()

    def request(self, path, body=None):
        encoded = json.dumps(body).encode() if body is not None else None
        return urlopen(Request(self.base + path, encoded,
                              headers={"Content-Type": "application/json"}), timeout=10)

    def payload(self, path, body=None):
        with self.request(path, body) as response:
            return json.loads(response.read())

    def test_recipe_translation_accepts_a_bounded_batch_and_keeps_legacy_text_input(self):
        with patch("recipe_translation.translate_with_ai", return_value='["牛肉", "慢煮15分鐘"]') as model:
            result = self.payload("/api/recipe-translate", {"texts": ["Beef", "Simmer for 15 minutes"]})
        self.assertEqual(result, {"translations": ["牛肉", "慢煮15分鐘"]})
        model.assert_awaited_once()
        with patch("recipe_translation.translate_with_ai", return_value="牛肉"):
            self.assertEqual(self.payload("/api/recipe-translate", {"text": "Beef"}), {"translated": "牛肉"})
        for invalid in ([], ["é" * 241], ["Beef"] * 33, ["Beef", 1]):
            with self.subTest(invalid=type(invalid).__name__), self.assertRaises(HTTPError) as raised:
                self.payload("/api/recipe-translate", {"texts": invalid})
            self.assertEqual(raised.exception.code, 400)

    def test_web_listener_rejects_a_second_instance_on_the_same_port(self):
        with self.assertRaises(OSError):
            with DemoServer(self.server.server_port, self.fridge, False):
                self.fail("A duplicate web listener was created.")

    def test_public_recipe_browser_recovery_contract_and_assets(self):
        with patch('recipe_api.lookup', side_effect=PublicRecipeConnectionError('temporary fixture', '53329')):
            result = self.payload('/api/details', {'meal_id': '53329'})
        self.assertFalse(result['live'])
        self.assertEqual(result['source'], 'TheMealDB')
        self.assertEqual(result['browser_fallback'], {'meal_id': '53329', 'key': '1'})
        with self.request('/recipe_browser.js') as response:
            policy = response.headers['Content-Security-Policy']
            self.assertIn("connect-src 'self' https://www.themealdb.com https://api.mymemory.translated.net;", policy)
            self.assertNotIn('connect-src *', policy)
            self.assertIn('javascript', response.headers['Content-Type'])

    def test_stock_edit_remove_restore_and_calendar_end_to_end(self):
        lot = self.payload("/api/state")["lots"][0]
        edited = self.payload("/api/stock/edit", {
            "lot_id": lot["id"], "expected_revision": lot["revision"],
            "row": {"name": "豆腐", "quantity": 250, "unit": "g", "location": "冷凍"}})
        self.assertEqual(edited["lot"]["quantity"], 250)
        removed = self.payload("/api/stock/delete", {
            "lot_id": lot["id"], "expected_revision": edited["lot"]["revision"]})
        self.assertEqual(self.payload("/api/state")["lots"], [])
        self.payload("/api/stock/restore", {"event_id": removed["id"]})
        restored = self.payload("/api/state")["lots"][0]
        self.assertEqual((restored["quantity"], restored["location"]), (250, "冷凍"))
        day = today_local().isoformat()
        calendar = self.payload(f"/api/calendar?month={day[:7]}&day={day}")
        self.assertEqual(calendar["timezone"], "Asia/Taipei")
        self.assertEqual({event["kind"] for event in calendar["events"]},
                         {"add", "edit", "delete", "restore"})

    def test_bulk_expired_cleanup_uses_individually_restorable_delete_events(self):
        self.fridge.add([
            {"name": "豆腐", "quantity": 100, "unit": "g", "expiry": "2020-01-01"},
            {"name": "番茄", "quantity": 200, "unit": "g", "expiry": "2020-01-02"},
            {"name": "牛肉", "quantity": 300, "unit": "g", "expiry": "2099-01-01"},
        ], action_id=uuid4().hex)
        expired = [lot for lot in self.payload("/api/state")["lots"]
                   if lot["days"] is not None and lot["days"] < 0]
        result = self.payload("/api/stock/delete-expired", {
            "action_id": uuid4().hex,
            "items": [{"lot_id": lot["id"], "expected_revision": lot["revision"]} for lot in expired],
        })
        self.assertEqual(len(result["items"]), 2)
        self.assertEqual({lot["name"] for lot in self.payload("/api/state")["lots"]}, {"豆腐", "牛肉"})
        tofu_event = next(item for item in result["items"] if item["items"][0]["name"] == "豆腐")
        self.payload("/api/stock/restore", {"event_id": tofu_event["id"]})
        self.assertEqual(len([lot for lot in self.payload("/api/state")["lots"]
                              if lot["expiry"] in {"2020-01-01", "2020-01-02"}]), 1)

    def test_staple_settings_api_returns_restock_shortfall(self):
        saved = self.payload("/api/staples", {"staples": [
            {"name": "白飯", "quantity": 500, "unit": "g"},
            {"name": "雞蛋", "quantity": 6, "unit": "顆"},
            {"name": "食用油", "quantity": 500, "unit": "mL"},
        ]})
        self.assertEqual(saved["staples"], [
            {"name": "白飯", "quantity": 500, "unit": "g"},
            {"name": "雞蛋", "quantity": 6, "unit": "顆"},
            {"name": "食用油", "quantity": 500, "unit": "mL"},
        ])
        state = self.payload("/api/state")
        self.assertEqual(state["staples"], [
            {"name": "白飯", "quantity": 500, "unit": "g", "stock_quantity": 0, "needed": 500},
            {"name": "雞蛋", "quantity": 6, "unit": "顆", "stock_quantity": 0, "needed": 6},
            {"name": "食用油", "quantity": 500, "unit": "mL", "stock_quantity": 0, "needed": 500},
        ])

    def test_calendar_chat_pins_the_queried_receipt_across_followups(self):
        def add(quantity, stamp, fingerprint=None):
            action_id = uuid4().hex
            with patch("kitchen.timestamp", return_value=stamp):
                return self.fridge.add([{"name": "香腸", "quantity": quantity, "unit": "g"}],
                                       action_id=action_id, fingerprint=fingerprint)["id"]

        older = add(100, "2026-12-08T08:00:00+08:00")
        matching = add(200, "2026-12-08T17:15:00+00:00", "f" * 64)
        undone = add(999, "2026-12-09T07:00:00+08:00", "e" * 64)
        self.fridge.undo_import(undone, action_id=uuid4().hex)
        base = {"conversation_id": uuid4().hex, "day": "2026-12-09"}
        with patch("web_demo.today_local", return_value=kitchen.date(2026, 12, 9)):
            first = self.payload("/api/calendar/ask", {**base, "message": "我上次買香腸是什麼時候？"})
            self.assertIn("2026/12/09 01:15", first["answer"])
            self.assertEqual(first["references"], [{"date": "2026-12-09", "target": "event", "event_id": matching}])
            self.assertEqual(first["execution"]["calls"][0]["tool"], "find_inventory_events")
            add(300, "2026-12-09T08:00:00+08:00")
            before = self.fridge.state()
            same = self.payload("/api/calendar/ask", {**base, "message": "那次有多少？"})
            self.assertIn("200 g", same["answer"])
            self.assertEqual(same["context"]["event_id"], matching)
            previous = self.payload("/api/calendar/ask", {**base, "message": "再前一次呢？"})
            self.assertEqual(previous["context"]["event_id"], older)
            self.assertEqual(self.fridge.state(), before)

    def test_receipt_meal_combines_shared_ingredients_without_mutating_stock(self):
        event_id = uuid4().hex
        request = {"event_id": event_id, "options": {"servings": 2, "max_buy": 1}}
        with self.assertRaises(HTTPError) as missing_receipt:
            self.payload("/api/receipt/meal", request)
        self.assertEqual(missing_receipt.exception.code, 400)
        saved = self.payload("/api/add", {"action_id": event_id, "fingerprint": "f" * 64, "rows": [
            {"name": "米", "quantity": 160, "unit": "g"},
            {"name": "紅蘿蔔", "quantity": 200, "unit": "g"},
        ]})
        self.assertEqual(saved["execution"]["calls"][0]["tool"], "確認食材入庫")
        self.assertNotIn("f" * 64, json.dumps(saved["execution"]))
        self.fridge.add([{"name": "紅蘿蔔", "quantity": 500, "unit": "g", "expiry": "2020-01-01"}],
                        action_id=uuid4().hex)
        before = self.fridge.state()
        common = {"servings": 2, "minutes": 20, "steps": ["測試做法"]}
        recipes = [{**common, "id": "rice", "name": "炊飯", "ingredients": {"米": 160, "紅蘿蔔": 100}},
                   {**common, "id": "carrot", "name": "蒸紅蘿蔔", "ingredients": {"紅蘿蔔": 240}}]
        with patch("receipt_flow.fallback_catalog", return_value=recipes):
            plan = self.payload("/api/receipt/meal", request)
            meal = plan["meal"]
            calls = plan["execution"]["calls"]
            self.assertEqual([call["tool"] for call in calls], ["核對收據入庫紀錄", "合併試算主食與配菜"])
            self.assertEqual(calls[-1]["arguments"]["max_buy"], 1)
            self.assertEqual(calls[-1]["result"]["可比較的最佳搭配"][0]["缺料"], meal["missing"])
            self.assertTrue(all(call["elapsed_ms"] >= 0 for call in calls))
            self.assertEqual((meal["main"]["id"], meal["side"]["id"]), ("rice", "carrot"))
            self.assertEqual(meal["missing"], [{"name": "紅蘿蔔", "quantity": 140, "unit": "g"}])
            self.assertEqual(meal["needed"][-1], {"name": "紅蘿蔔", "quantity": 340, "unit": "g"})
            self.assertEqual(meal["receipt_used"], ["米", "紅蘿蔔"])
            self.assertFalse(meal["over_limit"])
            limit = self.payload("/api/receipt/meal", {**request, "options": {"servings": 2, "max_buy": 0}, "refresh": True})
            self.assertTrue(limit["meal"]["over_limit"])
            excluded = self.payload("/api/receipt/meal", {**request, "options": {"servings": 2, "excludes": ["紅蘿蔔"]}})
            self.assertIsNone(excluded["meal"])
        self.assertEqual(self.fridge.state(), before)
        self.payload("/api/stock/undo-import", {"event_id": event_id})
        with self.assertRaises(HTTPError) as removed:
            self.payload("/api/receipt/meal", request)
        self.assertEqual(removed.exception.code, 400)

    def test_public_recipe_plan_counts_usable_stock_and_keeps_unmatched_measures(self):
        self.fridge.add([
            {"name": "豆腐", "quantity": 800, "unit": "g", "expiry": "2020-01-01"},
            {"name": "高麗菜", "quantity": 350, "unit": "g"},
            {"name": "牛奶", "quantity": 100, "unit": "mL"},
        ], action_id=uuid4().hex)
        recipe = {"id": "52773", "name": "高麗菜湯", "ingredients": [
            {"name": "Tofu", "label": "豆腐", "measure": "50g"},
            {"name": "Tofu", "label": "豆腐", "measure": "¼ kg"},
            {"name": "Cabbage", "label": "高麗菜", "measure": "1 medium", "display_measure": "1 中等大小"},
            {"name": "Onion", "label": "洋蔥", "measure": "1 large", "display_measure": "1 大個"},
            {"name": "Milk", "label": "牛奶", "measure": "½ litre"},
            {"name": "Dill", "label": "蒔蘿", "measure": "Garnish"},
        ]}
        before = self.fridge.state()
        plan = self.payload("/api/public-recipe/plan", {"recipe": recipe})
        self.assertEqual([row["status"] for row in plan["rows"]],
                         ["available", "missing", "check", "missing", "missing", "optional"])
        self.assertEqual(plan["rows"][1]["missing"], 200)
        self.assertEqual(plan["rows"][2]["stock"], [{"quantity": 350, "unit": "g"}])
        self.assertNotIn("missing", plan["rows"][2])
        self.assertEqual(plan["rows"][3]["measure"], "1 大個")
        self.assertEqual((plan["rows"][4]["missing"], plan["rows"][4]["unit"]), (400, "mL"))
        followup = self.payload("/api/public-recipe/plan", {"recipe": recipe, "message": "還缺多少？"})
        followup_execution = followup.pop("execution")
        plan_execution = plan.pop("execution")
        self.assertEqual(followup, plan)
        self.assertEqual(followup_execution["calls"][0]["result"], plan_execution["calls"][0]["result"])
        self.assertEqual(self.fridge.state(), before)

    def test_chat_transmits_first_fragment_before_completion_and_keeps_session(self):
        release = threading.Event()
        memos = []

        def reply(message, previous, *, history, emit, memo):
            memos.append((memo, history))
            with trace_call("確認庫存", {}) as entry:
                emit("先顯示這一句。")
                release.wait(5)
                emit("接續下一句。")
                entry["result"] = {"可用": True}
            return {"assistant_reply": "先顯示這一句。接續下一句。"}

        payload = {"message": "我只有電鍋", "conversation_id": uuid4().hex,
                   "history": [{"role": "user", "text": "想用豆腐。"}]}
        with patch.object(self.server, "ask", side_effect=reply):
            with self.request("/api/ask/stream", payload) as response:
                try:
                    self.assertEqual(response.headers.get_content_type(), "application/x-ndjson")
                    self.assertEqual(json.loads(response.readline())["type"], "start")
                    self.assertEqual(json.loads(response.readline()), {"type": "text", "text": "先顯示這一句。"})
                finally:
                    release.set()
                self.assertEqual(json.loads(response.readline())["type"], "text")
                completed = json.loads(response.readline())
                self.assertEqual(completed["type"], "done")
                calls = completed["result"]["execution"]["calls"]
                self.assertEqual(len(calls), 1)
                self.assertEqual(calls[0]["tool"], "確認庫存")
                self.assertTrue(calls[0]["result"]["可用"])
            with self.request("/api/ask/stream", {**payload, "message": "剛才那道要怎麼做？"}) as response:
                response.read()
        self.assertIs(memos[0][0], memos[1][0])
        self.assertEqual(memos[1][1], payload["history"])

    def test_shortage_download_is_png_even_for_closest_dish(self):
        options = {"focus": "豆腐", "servings": 2, "max_buy": 0, "excludes": []}
        plan = self.payload("/api/plan", options)
        self.assertFalse(plan["matched"])
        self.assertTrue(plan["closest"]["missing"])
        with self.request("/api/shopping", {"options": options,
                                             "recipe_id": plan["closest"]["id"]}) as response:
            self.assertEqual(response.headers.get_content_type(), "image/png")
            self.assertIn("shopping-list.png", response.headers["Content-Disposition"])
            content = response.read()
        image = Image.open(io.BytesIO(content))
        self.assertEqual(image.format, "PNG")
        self.assertEqual(image.width, 1080)

    def test_dinner_searches_the_pantry_when_local_recipes_are_insufficient(self):
        self.fridge.add([{"name": "鮭魚", "quantity": 320, "unit": "g"}], action_id=uuid4().hex)
        salmon = {"name": "Salmon", "measure": "250g"}
        examples = {"1": [salmon], "2": [{"name": "Potato", "measure": "100g"}],
                    "3": [salmon, {"name": "Egg white", "measure": "1 piece"}],
                    "4": [salmon, {"name": "Onion", "measure": "100g"}]}

        def search(name):
            ids = ("1", "2", "3") if name == "鮭魚" else ("4",)
            return {"live": True, "query": name, "results": [{"id": key, "name": f"公開食譜 {key}"} for key in ids]}

        def details(meal_id):
            return {"live": True, "name": f"公開食譜 {meal_id}", "ingredients": examples[meal_id]}

        with (patch("recipe_api.cached_search", side_effect=search) as find,
              patch("recipe_api.lookup", side_effect=details)):
            plan = self.payload("/api/ask", {"message": "只用現有的食材，不吃雞蛋"})
        self.assertEqual(plan["options"]["max_buy"], 0)
        self.assertEqual(plan["matched"], [])
        self.assertEqual([recipe["id"] for recipe in plan["public_suggestions"]], ["1"])
        self.assertEqual(plan["public_suggestions"][0]["stock_used"], ["鮭魚"])
        self.assertCountEqual([call.args[0] for call in find.call_args_list], ["鮭魚", "豆腐"])

        with (patch("recipe_api.cached_search", return_value={"live": True, "results": [{"id": "4", "name": "備選"}]}),
              patch("recipe_api.lookup", side_effect=details)):
            plan = self.payload("/api/ask", {"message": "只用現有的食材"})
        self.assertEqual(plan["matched"], [])
        self.assertTrue(plan["public_suggestions"][0]["over_limit"])

    def test_family_book_and_invalid_calendar(self):
        recipes = self.payload("/api/family-recipes")["recipes"]
        special = next(recipe for recipe in recipes if recipe["name"] == "海陸空全餐")
        self.assertEqual(special["source"], "我家的私房菜")
        self.assertTrue(special["family_note"])
        self.assertTrue(special["units"])
        with self.assertRaises(HTTPError) as caught:
            self.payload("/api/calendar?month=2026-99")
        self.assertEqual(caught.exception.code, 400)

    def test_save_family_recipe_persists_units_and_can_be_planned_without_restart(self):
        original = kitchen.RECIPE_FILE.read_text(encoding="utf-8")
        fixture = Path(self.tmp.name) / "recipes.json"
        fixture.write_text(original, encoding="utf-8")
        self.fridge.add([{"name": "檸檬皮", "unit": "g", "quantity": 10}], action_id=uuid4().hex)
        request = {"action_id": uuid4().hex, "name": "測試檸檬豆腐", "minutes": 15, "servings": 2,
                   "ingredients": [{"name": "嫩豆腐", "quantity": "0.1", "unit": "kg"},
                                   {"name": "檸檬皮", "quantity": "2.5", "unit": "g"}],
                   "steps": ["豆腐切塊。", "加檸檬皮。"]}
        with patch.object(kitchen, "RECIPE_FILE", fixture):
            before_stock = self.fridge.snapshot()
            saved = self.payload("/api/family-recipes", request)["recipe"]
            self.assertEqual(saved["ingredients"], {"豆腐": 100, "檸檬皮": 2.5})
            self.assertEqual(saved["units"], {"豆腐": "g", "檸檬皮": "g"})
            self.assertEqual(saved, self.payload("/api/family-recipes", request)["recipe"])
            recipes = json.loads(fixture.read_text(encoding="utf-8"))
            self.assertEqual(recipes[:-1], json.loads(original))
            self.assertEqual(recipes[-1], saved)
            self.assertEqual(self.payload("/api/family-recipes")["recipes"][-1], saved)
            self.assertEqual(self.fridge.snapshot(), before_stock)

            result = self.payload("/api/plan", {"recipe_id": saved["id"], "servings": 2, "max_buy": 0})
            menu, = result["matched"]
            self.assertEqual(menu["missing"], [])
            self.assertEqual(menu["needed"], [{"name": "豆腐", "quantity": 100, "unit": "g"},
                                             {"name": "檸檬皮", "quantity": 2.5, "unit": "g"}])
            day = today_local().isoformat()
            event = self.payload("/api/calendar/dinner", {"day": day, "recipe_id": saved["id"]})
            self.assertEqual(event["planned_dinner"]["name"], saved["name"])

    def test_concurrent_family_recipe_saves_preserve_both_and_reject_invalid_rows(self):
        fixture = Path(self.tmp.name) / "recipes.json"
        fixture.write_text("[]\n", encoding="utf-8")
        base = {"minutes": 12, "servings": 3, "steps": ["煮熟食材。"],
                "ingredients": [{"name": "豆腐", "quantity": "100", "unit": "g"}]}

        def save(name):
            return self.payload("/api/family-recipes", {**base, "name": name, "action_id": uuid4().hex})["recipe"]

        with patch.object(kitchen, "RECIPE_FILE", fixture):
            with ThreadPoolExecutor(max_workers=2) as pool:
                saved = list(pool.map(save, ["測試甲", "測試乙"]))
            self.assertCountEqual(json.loads(fixture.read_text(encoding="utf-8")), saved)
            before = fixture.read_bytes()
            with self.assertRaises(HTTPError) as caught:
                save("測試甲")
            self.assertEqual(caught.exception.code, 400)
            with self.assertRaises(HTTPError) as caught:
                self.payload("/api/family-recipes", {**base, "name": "重複食材", "ingredients": [
                    *base["ingredients"], {"name": "嫩豆腐", "unit": "g", "quantity": 20},
                ]})
            self.assertEqual(caught.exception.code, 400)
            self.assertEqual(fixture.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
