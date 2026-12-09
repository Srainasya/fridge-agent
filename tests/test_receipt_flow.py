"""Verify receipt handoffs around the explicit inventory confirmation."""

import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

from kitchen import Kitchen, KitchenError, receipt_hash
from receipt_flow import plan_receipt_meal, recognize_photo
from web_demo import DemoServer, preview_bytes


IMAGE = b"\x89PNG\r\n\x1a\n" + b"receipt-fixture"
ROWS = [{"name": "豆腐", "quantity": 500, "unit": "g"}]


def mock_framework(calls):
    framework = ModuleType("agent_framework")
    framework.tool = lambda **_: lambda function: function

    class MainAgent:
        def __init__(self, *, tools, **_):
            self.step, = tools

        async def run(self, message, *, options):
            result = await self.step()
            calls.append((self.step.__name__, message, options["tool_choice"], result))

    framework.Agent = MainAgent
    return framework


def mock_maf():
    maf = ModuleType("maf_app")
    maf.provider = Mock(return_value=object())
    maf.model_run_options = lambda _max_tokens, **options: options
    return maf


class ReceiptFlowTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.kitchen = Kitchen(Path(temp.name) / "receipt.sqlite3")
        self.kitchen.setup()
        self.server = SimpleNamespace(kitchen=self.kitchen, use_maf=False)
        self.server.plan = lambda options: DemoServer.plan(self.server, options)

    def test_agent_preview_stays_read_only_until_confirmation(self):
        with patch("receipt_flow.recognize_photo", return_value=ROWS) as recognize:
            preview = preview_bytes("new-receipt.png", IMAGE)

        recognize.assert_awaited_once_with(IMAGE, "image/png")
        self.assertTrue(preview["receipt_flow"])
        self.assertEqual(preview["source"], "收據辨識助理")
        self.assertEqual(self.kitchen.snapshot(), [])
        with self.assertRaisesRegex(KitchenError, "已確認的收據"):
            DemoServer.receipt_plan(self.server, preview["preview_id"], {})
        manual = self.kitchen.add(ROWS, action_id=uuid4().hex)
        with self.assertRaisesRegex(KitchenError, "已確認的收據"):
            DemoServer.receipt_plan(self.server, manual["id"], {})

    def test_an_empty_handwritten_photo_opens_an_editable_preview(self):
        image = b"\xff\xd8\xff" + b"handwritten-fixture"
        with patch("receipt_flow.recognize_photo", return_value=[]) as recognize:
            preview = preview_bytes("handwritten.jpg", image)

        recognize.assert_awaited_once_with(image, "image/jpeg")
        self.assertEqual(preview["rows"], [])
        self.assertEqual(preview["source"], "收據辨識助理")
        self.assertTrue(preview["receipt_flow"])
        self.assertEqual(self.kitchen.snapshot(), [])

    def test_vision_failure_reaches_upload_client_even_with_old_ocr_setting(self):
        with (patch.dict(os.environ, {"PANTRY_LLM": "azure", "PANTRY_RECEIPT_ENGINE": "rapidocr"}),
              patch("receipt_flow.recognize_photo", side_effect=KitchenError("影像模型設定尚未完成")) as recognize,
              patch.dict(sys.modules, {"receipt_ocr": None})):
            with self.assertRaisesRegex(KitchenError, "影像模型設定尚未完成"):
                preview_bytes("receipt.png", IMAGE)
        recognize.assert_awaited_once_with(IMAGE, "image/png")

    def test_main_agent_delegates_dinner_after_committed_receipt(self):
        event = self.kitchen.add(ROWS, action_id=uuid4().hex, fingerprint=receipt_hash(IMAGE))
        calls = []
        maf = mock_maf()
        maf.run_plan = AsyncMock(side_effect=lambda kitchen, options: {**kitchen.plan(options), "trace": ["庫存試算"]})
        assistant = SimpleNamespace(run=AsyncMock(return_value=SimpleNamespace(text="可以先用豆腐。")))
        maf.dinner_agent = Mock(return_value=assistant)
        options = {"focus": "豆腐", "servings": 2, "max_buy": 1, "excludes": []}
        with (patch.dict(sys.modules, {"agent_framework": mock_framework(calls), "maf_app": maf}),
              patch.dict(os.environ, {"PANTRY_LLM": "ollama"})):
            plan = DemoServer.receipt_plan(self.server, event["id"], options)

        self.assertEqual([(name, mode) for name, _, mode, _ in calls],
                         [("plan_dinner_from_confirmed_stock", "required")])
        maf.run_plan.assert_awaited_once_with(self.kitchen, options)
        assistant.run.assert_awaited_once()
        self.assertEqual(plan["advisor_note"], "可以先用豆腐。")
        self.assertEqual(plan["trace"][:2], ["使用者已確認收據入庫", "主助理委派晚餐助理解讀試算"])
        self.assertEqual(len(self.kitchen.state()["history"]), 1)


class ReceiptRecognitionHandoffTests(unittest.IsolatedAsyncioTestCase):
    async def test_coordinator_delegates_a_choice_from_the_validated_meals(self):
        with TemporaryDirectory() as directory:
            kitchen = Kitchen(Path(directory) / "receipt.sqlite3")
            kitchen.setup()
            event = kitchen.add([*ROWS, {"name": "米", "quantity": 200, "unit": "g"}],
                                action_id=uuid4().hex, fingerprint=receipt_hash(IMAGE))
            common = {"servings": 2, "minutes": 10, "steps": ["試算做法"]}
            recipes = [
                {**common, "id": "rice", "name": "白飯", "ingredients": {"米": 160}},
                {**common, "id": "side-one", "name": "蒸豆腐", "ingredients": {"豆腐": 240}},
                {**common, "id": "side-two", "name": "豆腐小盤", "ingredients": {"豆腐": 250}},
            ]
            calls = []
            maf = mock_maf()
            assistant = SimpleNamespace(run=AsyncMock(return_value=SimpleNamespace(text="2")))
            maf.dinner_agent = Mock(return_value=assistant)
            with (patch.dict(sys.modules, {"agent_framework": mock_framework(calls), "maf_app": maf}),
                  patch("receipt_flow.fallback_catalog", return_value=recipes)):
                result = await plan_receipt_meal(kitchen, event["id"], {}, use_agent=True)
            self.assertEqual(calls[0][0], "arrange_main_and_side")
            assistant.run.assert_awaited_once()
            self.assertEqual(result["meal"]["side"]["id"], "side-two")
            self.assertEqual(result["meal"]["missing"], [])
            self.assertIn("主助理委派晚餐助理選擇整餐搭配", result["trace"])

    async def test_vision_agent_reads_photo_even_with_legacy_ocr_setting(self):
        maf = mock_maf()
        maf.read_receipt = AsyncMock(return_value=ROWS)
        with (patch.dict(sys.modules, {"maf_app": maf, "receipt_ocr": None}),
              patch.dict(os.environ, {"PANTRY_RECEIPT_ENGINE": "windows"})):
            preview = await recognize_photo(IMAGE, "image/png")

        maf.provider.assert_not_called()
        maf.read_receipt.assert_awaited_once_with(IMAGE, "image/png")
        self.assertEqual(preview, ROWS)
