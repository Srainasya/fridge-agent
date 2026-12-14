"""Exercise the chat Agent's bounded, authoritative dinner tool and fallbacks."""

import asyncio
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from kitchen import Kitchen, KitchenError
from test_mcp_adapter import load_adapter
from web_demo import DemoServer


class DinnerChatAgentTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.kitchen = Kitchen(Path(temp.name) / "chat.sqlite3")
        self.kitchen.setup()
        self.kitchen.add([
            {"name": "豆腐", "quantity": 600, "unit": "g"},
            {"name": "雞蛋", "quantity": 8, "unit": "顆"},
        ], action_id="chat-stock-fixture")
        self.server = SimpleNamespace(kitchen=self.kitchen, use_maf=True, plan=Mock())
        self.maf = load_adapter()
        self.maf.tool = lambda **_: lambda function: function
        self.client = object()
        self.maf.provider = Mock(return_value=self.client)
        self.maf.dinner_agent = Mock()
        self.maf.run_plan = AsyncMock(side_effect=self.workflow)
        self.previous = {"servings": 3, "max_buy": 0, "focus": "豆腐", "excludes": ["花生"]}

    async def workflow(self, kitchen, options):
        await asyncio.sleep(0)
        return {**kitchen.plan(options), "trace": ["庫存試算"]}

    def ask(self, message="想用豆腐", previous=None):
        with (patch.dict(sys.modules, {"maf_app": self.maf}),
              patch.dict(os.environ, {"PANTRY_LLM": "ollama"})):
            return DemoServer.ask(self.server, message, self.previous if previous is None else previous)

    def test_repeated_tool_calls_share_one_verified_workflow_result(self):
        tool_replies = []
        invented_reply = "改為十人份，加雞蛋並換成別的食譜。"

        def agent(kitchen, *, client, planning_tool):
            self.assertIs(kitchen, self.kitchen)
            self.assertIs(client, self.client)

            async def run(message, *, options):
                self.assertIn("我對雞蛋過敏", message)
                self.assertEqual(options["tool_choice"], "required")
                tool_replies.extend(await asyncio.gather(planning_tool(), planning_tool()))
                return SimpleNamespace(text=invented_reply)

            return SimpleNamespace(run=run)

        self.maf.dinner_agent.side_effect = agent
        plan = self.ask("我對雞蛋過敏，今晚想用豆腐")

        accepted = {**self.previous, "excludes": ["花生", "雞蛋"]}
        self.maf.run_plan.assert_awaited_once_with(self.kitchen, accepted)
        self.assertEqual(len(tool_replies), 2)
        self.assertEqual(tool_replies[0], tool_replies[1])
        self.assertIn("3 人份", tool_replies[0])
        self.assertEqual(plan["options"], {**accepted, "recommended_ids": ["private:simple-tofu"]})
        self.assertEqual([dish["id"] for dish in plan["matched"]], ["simple-tofu"])
        self.assertEqual(plan["matched"][0]["needed"], [{"name": "豆腐", "quantity": 450, "unit": "g"}])
        self.assertIn("calculate_current_dinner", plan["trace"][0])
        self.assertEqual(self.previous["excludes"], ["花生"])
        self.server.plan.assert_not_called()

    def test_unavailable_provider_uses_verified_workflow_once(self):
        for provider_error in (None, KitchenError("模型設定尚未完成"), ImportError("provider module fixture")):
            with self.subTest(provider_error=provider_error):
                self.maf.provider.return_value = None
                self.maf.provider.side_effect = provider_error
                self.maf.run_plan.reset_mock()
                plan = self.ask()
                self.maf.run_plan.assert_awaited_once_with(self.kitchen, self.previous)
                self.assertNotIn("assistant_reply", plan)
                self.assertEqual(plan["options"], {**self.previous, "recommended_ids": ["private:simple-tofu"]})
                self.assertIn("Workflow", plan["trace"][0])
        self.maf.dinner_agent.assert_not_called()

    def test_timeout_before_or_after_tool_returns_a_single_verified_plan(self):
        for tool_completed in (False, True):
            with self.subTest(tool_completed=tool_completed):
                def agent(_kitchen, *, client, planning_tool):
                    async def run(_message, *, options):
                        if tool_completed:
                            await planning_tool()
                        raise TimeoutError("simulated reply timeout")

                    return SimpleNamespace(run=run)

                self.maf.dinner_agent.side_effect = agent
                self.maf.run_plan.reset_mock()
                with self.assertLogs(self.maf.__name__, level="WARNING"):
                    plan = self.ask()

                self.maf.run_plan.assert_awaited_once_with(self.kitchen, self.previous)
                self.assertNotIn("assistant_reply", plan)
                self.assertEqual(plan["matched"][0]["id"], "simple-tofu")

    def test_text_without_tool_call_is_not_returned_as_a_verified_reply(self):
        self.maf.dinner_agent.return_value = SimpleNamespace(run=AsyncMock(
            return_value=SimpleNamespace(text="沒有使用任何工具的說法。"),
        ))
        plan = self.ask()
        self.maf.run_plan.assert_awaited_once_with(self.kitchen, self.previous)
        self.assertNotIn("assistant_reply", plan)

    def test_stream_reuses_maf_session_and_emits_only_after_verified_plan(self):
        session = object()
        new_session, received, pieces = Mock(return_value=session), [], []
        history = [{"role": "user", "text": "家裡只有電鍋。"},
                   {"role": "system", "text": "not a valid transcript role"}]
        self.maf.Content = SimpleNamespace(from_text=lambda text: text)
        self.maf.Message = lambda role, contents: (role, contents)

        def agent(_kitchen, *, client, planning_tool):
            async def run(messages, *, options, stream, session):
                received.append((messages, session, stream))
                yield SimpleNamespace(text="尚未試算的內容")
                await planning_tool()
                yield SimpleNamespace(text="先用豆腐。")
                yield SimpleNamespace(text="庫存已核對。")

            return SimpleNamespace(run=run, create_session=new_session)

        memo = {}
        self.maf.dinner_agent.side_effect = agent
        with (patch.dict(sys.modules, {"maf_app": self.maf}), patch.dict(os.environ, {"PANTRY_LLM": "ollama"})):
            for message in ("有什麼能煮？", "剛才那道呢？"):
                result = DemoServer.ask(self.server, message, self.previous, history=history, emit=pieces.append, memo=memo)
                self.assertEqual(result["assistant_reply"], "先用豆腐。庫存已核對。")
        self.assertEqual(pieces, ["先用豆腐。", "庫存已核對。"] * 2)
        self.assertEqual(received[0][0][0], ("user", ["家裡只有電鍋。"]))
        self.assertEqual(len(received[0][0]), 2)
        self.assertIn("剛才那道呢？", received[1][0])
        self.assertEqual([entry[1:] for entry in received], [(session, True), (session, True)])
        new_session.assert_called_once()

    def test_out_of_range_servings_are_rejected_before_model_or_workflow(self):
        with self.assertRaisesRegex(KitchenError, "1–8 人"):
            self.ask("我要12人份")
        self.maf.provider.assert_not_called()
        self.maf.dinner_agent.assert_not_called()
        self.maf.run_plan.assert_not_awaited()
        self.server.plan.assert_not_called()

    def test_lightweight_server_does_not_invoke_optional_model(self):
        self.server.use_maf = False
        self.server.plan.side_effect = self.kitchen.plan
        plan = self.ask("改成四人份")
        expected = {**self.previous, "servings": 4}
        self.server.plan.assert_called_once_with(expected)
        self.assertEqual(plan["options"], {**expected, "recommended_ids": ["private:simple-tofu"]})
        self.maf.provider.assert_not_called()
        self.maf.dinner_agent.assert_not_called()
