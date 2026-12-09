"""Exercise the Streamlit upload and conversation widget flows."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from kitchen import DATA, ROOT, Kitchen

try:
    from streamlit.testing.v1 import AppTest
except ImportError:
    AppTest = None


@unittest.skipIf(AppTest is None, "Streamlit is an optional frontend in the test environment")
class StreamlitAppTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.database = Path(directory.name) / "streamlit.sqlite3"
        env = patch.dict(os.environ, {"PANTRY_DB": str(self.database), "PANTRY_DEMO": "0", "PANTRY_LLM": "demo"})
        env.start()
        self.addCleanup(env.stop)
        self.app = AppTest.from_file(str(ROOT / "streamlit_app.py"), default_timeout=25)

    def test_photo_passes_original_bytes_to_agent_and_requires_edited_confirmation(self):
        photo = (DATA / "demo_receipt.png").read_bytes()
        rows = [{"name": "豆腐", "quantity": None, "unit": "g", "expiry": "", "location": "冷藏"}]

        async def plan(kitchen, options):
            return {**kitchen.plan(options), "trace": ["讀取庫存批次"]}

        with (patch("receipt_flow.recognize_photo", return_value=rows) as recognize,
              patch("maf_app.run_plan", side_effect=plan)):
            self.app.run()
            self.assertFalse(self.app.exception)
            self.app.chat_input[0].upload("receipt.png", photo, "image/png").run()
            self.assertFalse(self.app.exception)
            recognize.assert_awaited_once_with(photo, "image/png")
            self.assertEqual(Kitchen(self.database).snapshot(), [])

            preview_id = self.app.session_state["receipt"]["preview_id"]
            self.app.session_state[f"receipt-{preview_id}"] = {
                "edited_rows": {0: {"quantity": 350}}, "added_rows": [], "deleted_rows": [],
            }
            submit = next(button for button in self.app.button if button.label == "確認入庫並規劃晚餐")
            submit.click().run()
            self.assertFalse(self.app.exception)
            self.assertNotIn("receipt", self.app.session_state)
            lots = Kitchen(self.database).state()["lots"]
            self.assertEqual([(lot["name"], lot["quantity"]) for lot in lots], [("豆腐", 350)])

            self.app.run()
            recognize.assert_awaited_once()
            self.assertEqual(len(Kitchen(self.database).state()["history"]), 1)

    def test_streamed_reply_reuses_the_maf_session_across_widget_reruns(self):
        calls = []
        session = object()
        test = self

        class Agent:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *_):
                pass

            def create_session(self):
                return session

            async def run(self, text, *, stream, session):
                test.assertTrue(stream)
                calls.append((text, session))
                yield SimpleNamespace(text="先核對")
                yield SimpleNamespace(text="冰箱庫存。")

        with (patch("maf_app.provider", side_effect=object) as client,
              patch("maf_app.dinner_agent", side_effect=lambda *_args, **_kwargs: Agent())):
            self.app.run()
            for text in ("可以煮什麼？", "剛才說的食材是什麼？"):
                self.app.chat_input[0].set_value(f"/聊 {text}").run()
                self.assertFalse(self.app.exception)
                self.assertEqual(self.app.session_state["messages"][-1], ("assistant", "先核對冰箱庫存。"))

        self.assertEqual(calls, [("可以煮什麼？", session), ("剛才說的食材是什麼？", session)])
        self.assertEqual(client.call_count, 2)
