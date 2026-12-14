"""Local browser demo. Run with --maf to use the Agent Framework workflow."""
from __future__ import annotations

import argparse
import asyncio
import base64
import binascii
from collections import OrderedDict
from contextlib import ExitStack, contextmanager
from datetime import date
from importlib.util import find_spec
import json
import logging
import os
import re
import socket
import tempfile
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock, Timer
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import recipe_api
import receipt_flow
from calendar_records import answer_record_question, recognize_record_question
from dinner_discovery import add_public_options
from execution_trace import dinner_result, execution_trace, trace_call
from family_recipe_book import save_family_recipe
from kitchen import (DATA, INGREDIENTS, ROOT, Kitchen, KitchenError, demo_receipt, family_recipes,
                     plan_menus, plan_options, receipt_hash, recipe_units, rows_from_csv, today_local)
from public_recipe_plan import plan_public_recipe
from talk import menu_by_id, recognize_options
from weather_service import WeatherError, weather_food

PUBLIC = ROOT / "web"
FILES = {
    "/": (PUBLIC / "index.html", "text/html; charset=utf-8"),
    "/style.css": (PUBLIC / "style.css", "text/css; charset=utf-8"),
    "/app.js": (PUBLIC / "app.js", "text/javascript; charset=utf-8"),
    "/recipe_browser.js": (PUBLIC / "recipe_browser.js", "text/javascript; charset=utf-8"),
    "/recipe_locale.js": (PUBLIC / "recipe_locale.js", "text/javascript; charset=utf-8"),
    "/food_decider.js": (PUBLIC / "food_decider.js", "text/javascript; charset=utf-8"),
    "/recipe-zh.json": (DATA / "recipe_zh.json", "application/json; charset=utf-8"),
    "/demo-receipt.png": (DATA / "demo_receipt.png", "image/png"),
    "/demo-receipt.csv": (DATA / "demo_receipt.csv", "text/csv; charset=utf-8"),
}
logger = logging.getLogger(__name__)
TRACED_ACTIONS = {"/api/demo-receipt", "/api/receipt", "/api/add", "/api/receipt/plan", "/api/receipt/meal",
                  "/api/ask", "/api/plan", "/api/public-recipe/plan", "/api/calendar/ask"}


class DemoServer(ThreadingHTTPServer):
    allow_reuse_address = not hasattr(socket, "SO_EXCLUSIVEADDRUSE")

    def server_bind(self) -> None:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def __init__(self, port: int, kitchen: Kitchen, use_maf: bool, demo: bool = False):
        self.kitchen = kitchen
        self.use_maf = use_maf
        self.demo = demo
        self.devui = None
        self.conversations = OrderedDict()
        self.conversation_lock = Lock()
        super().__init__(("127.0.0.1", port), Handler)

    @contextmanager
    def conversation(self, key: tuple | None):
        if key is None:
            yield None
            return
        with self.conversation_lock:
            if key not in self.conversations:
                if len(self.conversations) >= 32:
                    oldest = next((item for item, (lock, _) in self.conversations.items() if not lock.locked()), None)
                    if oldest is None:
                        raise KitchenError("本機助理正在處理多個對話，請稍後再送出。")
                    self.conversations.pop(oldest)
                self.conversations[key] = (Lock(), {})
            lock, memo = self.conversations[key]
            if not lock.acquire(blocking=False):
                raise KitchenError("這個對話還在回覆上一則訊息，請稍後再送出。")
            self.conversations.move_to_end(key)
        try:
            yield memo
        finally:
            lock.release()

    def plan(self, options: dict) -> dict:
        if self.use_maf:
            from maf_app import run_plan
            return asyncio.run(run_plan(self.kitchen, options))
        selected = plan_options(options)
        with trace_call("本機晚餐試算", selected) as entry:
            lots = self.kitchen.snapshot()
            plan = plan_menus(lots, selected, today_local(), family_recipes())
            entry["result"] = {"庫存批次": len(lots), **dinner_result(plan)}
        plan["trace"] = ["讀取冰箱庫存", "依份數與忌口比對家傳私房菜與家庭隨手菜", "計算採買缺口"]
        if plan["needs_discovery"]:
            async def search(name: str) -> dict:
                return await asyncio.to_thread(recipe_api.cached_search, name)

            async def details(meal_id: str) -> dict:
                return await asyncio.to_thread(recipe_api.lookup, meal_id)

            asyncio.run(add_public_options(plan, lots, search, details))
        return plan

    def receipt_plan(self, event_id: object, options: object) -> dict:
        with trace_call("核對收據入庫紀錄", {}) as entry:
            receipt_flow.confirmed_receipt(self.kitchen, event_id)
            entry["result"] = {"已確認入庫": True}
        if not isinstance(options, dict):
            raise KitchenError("請重新確認晚餐條件。")
        plan = None
        if receipt_flow.model_enabled():
            try:
                plan = asyncio.run(receipt_flow.plan_confirmed_receipt(self.kitchen, options))
            except Exception as error:
                logger.warning("Receipt plan agent unavailable: %s", type(error).__name__)
        if plan is None:
            plan = self.plan(options)
        plan["trace"] = ["使用者已確認收據入庫", *plan["trace"]]
        return plan

    def ask(self, message: str, previous: dict | None, *, history=None, emit=None, memo=None) -> dict:
        from talk import prepare_dinner_request, wants_more_recipes
        previous = previous or {}
        more = bool(previous and not previous.get("awaiting") and wants_more_recipes(message))
        if more:
            options = {**previous, "more_recipes": True}
            options.pop("recipe_id", None)
        else:
            options = prepare_dinner_request(message, previous, self.kitchen.snapshot(), family_recipes(), today_local().isoformat())
            options.pop("more_recipes", None)
            if options.get("focus") != previous.get("focus"):
                options.pop("recommended_ids", None)
        if more or options.get("awaiting"):
            plan = self.plan(options)
        elif self.use_maf and receipt_flow.model_enabled():
            from maf_app import chat_dinner
            plan = asyncio.run(chat_dinner(self.kitchen, message, options, history=history, emit=emit, memo=memo))
        else:
            plan = self.plan(options)
        if more:
            plan["more_recipes"] = True
            plan["options"].pop("more_recipes", None)
        shown = ["private:" + str(menu["id"]) for menu in plan.get("matched", [])]
        if not plan.get("matched") and plan.get("closest") and plan["options"].get("recipe_source") != "public":
            shown.append("private:" + str(plan["closest"]["id"]))
        shown.extend("public:" + str(recipe["id"]) for recipe in plan.get("public_suggestions", []))
        seen = list(dict.fromkeys([*plan["options"].get("recommended_ids", []), *shown]))[-1000:]
        if seen:
            plan["options"]["recommended_ids"] = seen
        return plan

    def ask_calendar(self, request: dict) -> dict:
        message = request.get("message")
        if not isinstance(message, str) or not 1 <= len(message.strip()) <= 400:
            raise KitchenError("請輸入 1 到 400 字的廚房紀錄問題。")
        conversation_id = request.get("conversation_id")
        if conversation_id is not None and (not isinstance(conversation_id, str)
                                            or not re.fullmatch(r"[a-zA-Z0-9-]{12,64}", conversation_id)):
            raise KitchenError("請重新開啟紀錄對話。")
        selected = request.get("day") or ""
        if selected:
            try:
                if date.fromisoformat(selected).isoformat() != selected:
                    raise ValueError
            except (TypeError, ValueError) as error:
                raise KitchenError("請先選擇有效的日曆日期。") from error
        browser_context = request.get("previous")
        previous = {}
        if isinstance(browser_context, dict) and browser_context.get("kind") in ("inventory", "expiry", "planned", "cooked"):
            previous = {key: browser_context[key] for key in ("kind", "name", "event_id")
                        if isinstance(browser_context.get(key), str) and len(browser_context[key]) <= 64}
            if previous.get("kind") == "inventory" and not previous.get("name"):
                previous = {}
        today = today_local()
        key = (conversation_id, "calendar") if conversation_id else None
        with self.conversation(key) as memo:
            if memo is None:
                memo = {}
            previous = memo.get("record_context") or previous
            query = recognize_record_question(message.strip(), previous, today, selected)
            result = None
            if self.use_maf and receipt_flow.model_enabled():
                from calendar_agent import ask_calendar_agent

                result = asyncio.run(ask_calendar_agent(
                    self.kitchen, message.strip(), previous, query, today, selected, request.get("history"), memo))
            if result is None:
                result = answer_record_question(self.kitchen, query, previous, today, selected)
            if result.get("context"):
                memo["record_context"] = result["context"]
            return result

    def public_recipe_plan(self, request: dict, *, emit=None, memo=None) -> dict:
        message = request.get("message", "")
        if not isinstance(message, str) or len(message) > 400:
            raise KitchenError("請輸入 1 到 400 字的食譜問題。")
        recipe = request.get("recipe")
        with trace_call("比對網路食譜與庫存", {"食譜編號": recipe.get("id") if isinstance(recipe, dict) else None}) as entry:
            report = plan_public_recipe(recipe, self.kitchen.snapshot(), today_local().isoformat())
            entry["result"] = {"食譜": report["name"], "食材": [
                {key: row[key] for key in ("name", "status", "needed", "unit", "missing") if key in row}
                for row in report["rows"]]}
        if message.strip() and self.use_maf and receipt_flow.model_enabled():
            from maf_app import discuss_public_recipe
            report["assistant_reply"] = asyncio.run(discuss_public_recipe(report, message.strip(), self.kitchen.state()["excludes"],
                                                                          request.get("history"), emit=emit, memo=memo))
        return report


class Handler(BaseHTTPRequestHandler):
    server: DemoServer

    def response(self, data: bytes, mime: str, status: int = 200, filename: str = "") -> None:
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; script-src 'self'; style-src 'self'; "
                         "connect-src 'self' https://www.themealdb.com https://api.mymemory.translated.net; "
                         "img-src 'self' data: blob:; frame-ancestors 'none'; base-uri 'none'; "
                         "form-action 'self'; object-src 'none'")
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.end_headers()
        self.wfile.write(data)

    def json_response(self, payload: dict, status: int = 200) -> None:
        self.response(json.dumps(payload, ensure_ascii=False).encode(),
                      "application/json; charset=utf-8", status)

    def stream_conversation(self, request: dict) -> None:
        message = request.get("message")
        previous = request.get("previous")
        if not isinstance(message, str) or not 1 <= len(message.strip()) <= 400:
            raise KitchenError("請輸入 1 到 400 字的晚餐問題。")
        if previous is not None and not isinstance(previous, dict):
            raise KitchenError("請重新確認晚餐條件後再送出。")
        conversation_id = request.get("conversation_id")
        if conversation_id is not None and (not isinstance(conversation_id, str)
                                            or not re.fullmatch(r"[a-zA-Z0-9-]{12,64}", conversation_id)):
            raise KitchenError("這個對話識別資料有誤，請重新整理頁面後再試。")
        recipe = request.get("recipe")
        if recipe is not None and (not isinstance(recipe, dict) or not re.fullmatch(r"[0-9]{1,10}", str(recipe.get("id", "")))):
            raise KitchenError("請重新開啟要討論的網路食譜。")
        key = (conversation_id, "public", str(recipe["id"])) if recipe is not None else (conversation_id, "dinner")

        self.close_connection = True
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Connection", "close")
        self.end_headers()

        def send_event(event: dict) -> None:
            try:
                self.wfile.write((json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8"))
                self.wfile.flush()
            except ConnectionError as error:
                raise asyncio.CancelledError from error

        def emit(text: str) -> None:
            send_event({"type": "text", "text": text})

        try:
            # Send a line immediately so the browser can start reading while
            # the agent obtains the current inventory and computes the plan.
            send_event({"type": "start"})
            try:
                with execution_trace() as execution, self.server.conversation(key if conversation_id else None) as memo:
                    if recipe is not None:
                        result = self.server.public_recipe_plan(request, emit=emit, memo=memo)
                    else:
                        result = self.server.ask(message.strip(), previous, history=request.get("history"), emit=emit, memo=memo)
            except KitchenError as error:
                send_event({"type": "error", "error": str(error), "execution": execution})
            except Exception as error:
                logger.warning("Web chat unavailable: %s", type(error).__name__)
                send_event({"type": "error", "error": "晚餐助理暫時無法完成這次回覆，請再試一次。",
                            "execution": execution})
            else:
                send_event({"type": "done", "result": {**result, "execution": execution}})
        except asyncio.CancelledError:
            pass

    def allowed_origin(self) -> bool:
        port = self.server.server_port
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        origin = self.headers.get("Origin")
        return self.headers.get("Host") in hosts and (not origin or origin in {"http://" + h for h in hosts})

    def do_GET(self) -> None:
        if not self.allowed_origin():
            self.json_response({"error": "請從本機 Demo 網址開啟。"}, HTTPStatus.FORBIDDEN)
            return
        path = urlsplit(self.path).path
        if path == "/devui":
            if self.server.devui is None:
                self.response("DevUI 尚未就緒。請確認已安裝 requirements-maf.txt，再重啟冰箱開飯。".encode(),
                              "text/plain; charset=utf-8", HTTPStatus.SERVICE_UNAVAILABLE)
            else:
                self.send_response(HTTPStatus.SEE_OTHER)
                self.send_header("Location", self.server.devui)
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
        elif path in FILES:
            location, mime = FILES[path]
            self.response(location.read_bytes(), mime)
        elif path == "/api/state":
            self.json_response({**self.server.kitchen.state(), "mode": "MAF Workflow" if self.server.use_maf
                                else "本機試用", "demo": self.server.demo,
                                "ingredients": list(INGREDIENTS)})
        elif path == "/api/calendar":
            query = parse_qs(urlsplit(self.path).query)
            try:
                calendar = self.server.kitchen.calendar(
                    month=query.get("month", [None])[0], day=query.get("day", [None])[0])
                calendar["dinner_recipes"] = [{"id": recipe["id"], "name": recipe["name"]} for recipe in family_recipes()]
                self.json_response(calendar)
            except KitchenError as error:
                self.json_response({"error": str(error)}, HTTPStatus.BAD_REQUEST)
        elif path == "/api/family-recipes":
            self.json_response({"recipes": [
                {**recipe, "units": recipe_units(recipe)} for recipe in family_recipes()]})
        elif path == "/api/recipe-status":
            self.json_response({**recipe_api.provider_status(), **recipe_agent_status()})
        else:
            self.json_response({"error": "找不到這個頁面。"}, HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:
        if not self.allowed_origin():
            self.json_response({"error": "請從本機 Demo 網址操作。"}, HTTPStatus.FORBIDDEN)
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if self.headers.get_content_type() != "application/json" or not 1 <= size <= 6_000_000:
                raise KitchenError("請提供 4 MB 以內的 JPG、PNG 或食材 CSV。")
            request = json.loads(self.rfile.read(size))
            if not isinstance(request, dict):
                raise KitchenError("請重新填寫資料後送出。")
            path = urlsplit(self.path).path
            if path == "/api/ask/stream":
                self.stream_conversation(request)
            elif path == "/api/weather-food":
                self.json_response(weather_food(request.get("location"), request.get("category")))
            else:
                self.handle_action(path, request)
        except WeatherError as error:
            self.json_response({"error": str(error)}, error.status)
        except (KitchenError, ValueError, TypeError, AttributeError) as error:
            message = str(error) if isinstance(error, KitchenError) else "資料格式有誤，請重新確認。"
            self.json_response({"error": message}, HTTPStatus.BAD_REQUEST)
        except (OSError, RuntimeError) as error:
            self.log_error("%s: %s", type(error).__name__, error)
            self.json_response({"error": "這次操作暫時無法完成，請重試。"}, HTTPStatus.SERVICE_UNAVAILABLE)

    def handle_action(self, path: str, request: dict) -> None:
        kitchen = self.server.kitchen
        action_id = str(request.get("action_id") or uuid4().hex)
        if not re.fullmatch(r"[a-zA-Z0-9-]{12,64}", action_id):
            raise KitchenError("請重新開啟操作後確認。")
        if path in TRACED_ACTIONS:
            try:
                with execution_trace() as execution:
                    result = self.run_traced_action(path, request, action_id)
            except KitchenError as error:
                self.json_response({"error": str(error), "execution": execution}, HTTPStatus.BAD_REQUEST)
                return
            result = {**result, "execution": execution}
        elif path == "/api/family-recipes":
            saved = save_family_recipe(request, action_id)
            result = {"recipe": saved["recipe"], "recipes": [
                {**recipe, "units": recipe_units(recipe)} for recipe in saved["recipes"]]}
        elif path == "/api/stock/edit":
            result = kitchen.update_lot(request.get("lot_id"), request.get("row", {}),
                                        action_id=action_id, expected_revision=request.get("expected_revision"))
        elif path == "/api/stock/delete":
            result = kitchen.delete_lot(request.get("lot_id"), action_id=action_id,
                                        expected_revision=request.get("expected_revision"))
        elif path == "/api/stock/delete-expired":
            result = kitchen.delete_expired_lots(request.get("items", []), action_id=action_id)
        elif path == "/api/stock/restore":
            result = kitchen.undo_inventory(request.get("event_id", ""), action_id=action_id)
        elif path == "/api/stock/undo-import":
            result = kitchen.undo_import(request.get("event_id", ""), action_id=action_id)
        elif path == "/api/preferences":
            result = {"excludes": kitchen.save_excludes(request.get("excludes", []))}
        elif path == "/api/staples":
            result = {"staples": kitchen.save_staples(request.get("staples", []))}
        elif path == "/api/calendar/dinner":
            result = kitchen.set_calendar_dinner(request.get("day"), request.get("recipe_id"))
        elif path == "/api/cook":
            result = kitchen.cook(request.get("recipe_id"), request.get("options", {}), action_id=action_id)
        elif path == "/api/undo":
            result = kitchen.undo_cook(request.get("event_id", ""), action_id=action_id)

        elif path == "/api/dinner-intent":
            from talk import classify_dinner_turn
            message = request.get("message", "")
            previous = request.get("previous")
            if not isinstance(message, str) or not 1 <= len(message.strip()) <= 400 or (previous is not None and not isinstance(previous, dict)):
                raise KitchenError("請確認晚餐訊息及條件。")
            result = {"new_topic": asyncio.run(classify_dinner_turn(message, previous, request.get("history"), request.get("active_recipe") is True))}
        elif path == "/api/recipe-translate":
            from recipe_translation import translate_recipe_batch, translate_recipe_text

            if "texts" in request:
                texts = request["texts"]
                if (not isinstance(texts, list) or not 1 <= len(texts) <= 32
                        or any(not isinstance(text, str) or not text.strip()
                               or len(text.encode("utf-8", errors="replace")) > 480 for text in texts)):
                    raise KitchenError("翻譯內容格式有誤")
                result = {"translations": asyncio.run(translate_recipe_batch(texts))}
            else:
                text = request.get("text", "")
                if not isinstance(text, str) or len(text) > 12000:
                    raise KitchenError("翻譯內容格式有誤")
                result = {"translated": asyncio.run(translate_recipe_text(text))}

        elif path == "/api/discover":
            selected = request.get("ingredient", "豆腐")
            provider = request.get("provider")
            recipe_api.active_provider(provider)
            if self.server.use_maf:
                from maf_app import remote_search
                result = asyncio.run(remote_search(selected, provider))
            else:
                result = recipe_api.cached_search(selected, provider)
        elif path == "/api/agent/recipes":
            status = recipe_agent_status()
            if not status["agent_mcp"]:
                raise KitchenError(status["agent_mcp_message"])
            message = request.get("message", "")
            if not isinstance(message, str):
                raise KitchenError("請輸入想找的公開食譜。")
            from maf_app import ask_recipe_agent
            result = asyncio.run(ask_recipe_agent(message))
        elif path == "/api/details":
            try:
                if self.server.use_maf:
                    from maf_app import remote_details
                    result = asyncio.run(remote_details(request.get("meal_id", "")))
                else:
                    result = recipe_api.lookup(request.get("meal_id", ""))
            except recipe_api.PublicRecipeConnectionError as error:
                result = {"live": False, "source": "TheMealDB", "message": str(error),
                          "browser_fallback": error.browser_fallback}
        elif path == "/api/shopping":
            menu = menu_by_id(kitchen.plan(request.get("options", {})), request.get("recipe_id", ""))
            from shopping_card import shopping_png
            self.response(shopping_png(menu), "image/png", filename="shopping-list.png")
            return
        else:
            self.json_response({"error": "找不到這個操作。"}, HTTPStatus.NOT_FOUND)
            return
        self.json_response(result)

    def run_traced_action(self, path: str, request: dict, action_id: str) -> dict:
        if path == "/api/calendar/ask":
            return self.server.ask_calendar(request)
        if path == "/api/demo-receipt":
            with trace_call("載入示範收據", {}) as entry:
                result = {**demo_receipt(), "receipt_flow": True}
                entry["result"] = {"食材列數": len(result["rows"])}
                return result
        if path == "/api/receipt":
            return preview_receipt(request)
        if path == "/api/add":
            rows = request.get("rows", [])
            with trace_call("確認食材入庫", {"食材列數": len(rows) if isinstance(rows, list) else None}) as entry:
                result = self.server.kitchen.add(rows, action_id=action_id, fingerprint=request.get("fingerprint"))
                entry["result"] = {"已入庫食材": result["items"], "沿用已確認紀錄": result.get("replayed", False)}
                return result
        if path == "/api/receipt/plan":
            return self.server.receipt_plan(request.get("event_id"), request.get("options", {}))
        if path == "/api/receipt/meal":
            return asyncio.run(receipt_flow.plan_receipt_meal(
                self.server.kitchen, request.get("event_id"), request.get("options", {}),
                use_agent=self.server.use_maf and receipt_flow.model_enabled() and request.get("refresh") is not True,
                preferred=request.get("pair"),
            ))
        if path == "/api/public-recipe/plan":
            return self.server.public_recipe_plan(request)
        if path == "/api/ask":
            message = str(request.get("message", "")).strip()[:400]
            if not message:
                raise KitchenError("輸入人數、要用的食材或補買上限。")
            return self.server.ask(message, request.get("previous"), history=request.get("history"))
        return self.server.plan(request)


def preview_receipt(request: dict) -> dict:
    name = str(request.get("name", ""))
    try:
        data = base64.b64decode(request.get("base64", ""), validate=True)
    except (ValueError, binascii.Error) as error:
        raise KitchenError("檔案讀取失敗，請重新選擇。") from error
    return preview_bytes(name, data)


def preview_bytes(name: str, data: bytes) -> dict:
    fingerprint = receipt_hash(data)
    if name.lower().endswith(".csv"):
        with trace_call("讀取食材 CSV", {"大小（位元組）": len(data)}) as entry:
            rows = rows_from_csv(data)
            entry["result"] = {"食材列數": len(rows)}
            return {"rows": rows, "fingerprint": fingerprint, "source": "CSV 食材清單", "preview_id": uuid4().hex}
    if not 1 <= len(data) <= 4 * 1024 * 1024:
        raise KitchenError("圖片需要小於或等於 4 MB。")
    is_png = data.startswith(b"\x89PNG\r\n\x1a\n")
    is_jpeg = data.startswith(b"\xff\xd8\xff")
    if not (is_png or is_jpeg):
        raise KitchenError("請選擇 PNG、JPG 或食材 CSV。")
    media_type = "image/png" if is_png else "image/jpeg"
    with trace_call("收據辨識 Agent", {"格式": media_type, "大小（位元組）": len(data)}) as entry:
        rows = asyncio.run(receipt_flow.recognize_photo(data, media_type))
        entry["result"] = {"辨識列數": len(rows)}
    return {"rows": rows, "fingerprint": fingerprint, "source": "收據辨識助理",
            "preview_id": uuid4().hex, "receipt_flow": True}


def recipe_agent_status() -> dict:
    if not receipt_flow.model_enabled():
        message = "啟用 Azure 或 Ollama 後，食譜助理可選用 MCP 工具。"
    elif find_spec("agent_framework") is None or find_spec("mcp") is None:
        message = "請先安裝 MAF 與 MCP 套件。"
    elif os.getenv("PANTRY_LLM", "").lower() == "azure" and not all(os.getenv(name) for name in (
            "AZURE_OPENAI_ENDPOINT", "AZURE_OPENAI_DEPLOYMENT", "AZURE_OPENAI_API_KEY")):
        message = "請先設定 Azure 端點、模型部署名稱與金鑰。"
    elif not (os.getenv("PANTRY_AGENT_MCP_URL", "").strip() or os.getenv("PANTRY_RECIPE_MCP_URL", "").strip()):
        message = "請先設定食譜助理的 MCP 服務網址。"
    else:
        return {"agent_mcp": True, "agent_mcp_message": "食譜助理會依問題選用 MCP 工具。"}
    return {"agent_mcp": False, "agent_mcp_message": message}


def main() -> None:
    try:
        from dotenv import load_dotenv
        load_dotenv(ROOT / ".env")
    except ImportError:
        pass
    parser = argparse.ArgumentParser(description="冰箱開飯本機展示")
    parser.add_argument("--demo", action="store_true", help="使用隔離的示範庫存")
    parser.add_argument("--maf", action="store_true", help="晚餐規劃走 MAF Workflow")
    parser.add_argument("--browser", action="store_true", help="啟動後開啟瀏覽器")
    parser.add_argument("--port", type=int, default=8760)
    args = parser.parse_args()
    if args.maf:
        try:
            import maf_app
        except ImportError as error:
            parser.error(f"請先安裝 MAF 套件（{error}）")
    if args.demo:
        temporary = tempfile.TemporaryDirectory(prefix="fridge-demo-")
        kitchen = Kitchen(Path(temporary.name) / "demo.sqlite3")
    else:
        temporary = None
        kitchen = Kitchen()
    kitchen.setup(seed=args.demo)
    url = f"http://127.0.0.1:{args.port}"
    try:
        try:
            server = DemoServer(args.port, kitchen, args.maf, args.demo)
        except OSError as error:
            parser.exit(1, f"無法啟動 {url}（{error}）。如果冰箱開飯已在執行，可直接使用該網址。\n")
        with server, ExitStack() as services:
            if args.maf:
                try:
                    from devui_demo import local_devui
                    server.devui = services.enter_context(local_devui(kitchen))
                except (ImportError, OSError, RuntimeError, ValueError) as error:
                    logger.warning("DevUI unavailable: %s", type(error).__name__)
            print(f"冰箱開飯 {url}", flush=True)
            if server.devui:
                print(f"DevUI {server.devui}", flush=True)
            if args.browser:
                Timer(0.4, webbrowser.open, args=(url,)).start()
            server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if temporary:
            temporary.cleanup()


if __name__ == "__main__":
    main()
