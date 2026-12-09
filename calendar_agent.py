"""MAF tools and skills for the read-only calendar conversation."""
from __future__ import annotations

import asyncio
import json
import logging
from datetime import date
from typing import Literal

from agent_framework import Agent, InlineSkill, SkillFrontmatter, SkillsProvider, tool

from calendar_records import answer_record_question
from execution_trace import trace_call
from kitchen import Kitchen, KitchenError
from maf_app import model_run_options, provider, start_chat_turn

logger = logging.getLogger(__name__)


class CalendarSkill(InlineSkill):
    async def get_content(self) -> str:
        name = self.frontmatter.name
        with trace_call("load_skill", {"skill_name": name}) as entry:
            content = await super().get_content()
            entry["result"] = {"已載入技能": name}
            return content


SKILLS = [
    CalendarSkill(
        frontmatter=SkillFrontmatter(name="inventory-history", description="查詢食材上次入庫、數量和再前一筆紀錄。"),
        instructions=("使用 find_inventory_events 查已確認且未撤銷的入庫紀錄。資料有入庫時間，依工具回覆日期。"
                      "使用者說那次、那筆或當時時用 same；再前一次用 older。"),
    ),
    CalendarSkill(
        frontmatter=SkillFrontmatter(name="inventory-expiry", description="找出期間內即將到期與未填日期的現有食材。"),
        instructions=("使用 find_expiring_food。依台北日期處理相對日期。這三天從今天算起，共三個日期。"
                      "如沒指定期間，預設今天至後天。依工具結果標示未填日期的食材。"),
    ),
    CalendarSkill(
        frontmatter=SkillFrontmatter(name="dinner-history", description="查日曆排了哪一道晚餐，或回查哪天真的煮過某道菜。"),
        instructions=("使用 find_dinner_events。排了什麼用 planned，有煮過用 cooked。"
                      "上週指台北時間上一個週一至週日。這道菜沿用最近談到的菜名，缺菜名時先請使用者補充。"),
    ),
]


async def ask_calendar_agent(kitchen: Kitchen, message: str, previous: dict, suggested: dict, today: date,
                             selected: str, history: object, memo: dict) -> dict | None:
    try:
        client = provider()
        if client is None:
            return None
        result = None

        def lookup(query: dict) -> str:
            nonlocal result
            if suggested.get("kind") == query["kind"]:
                if suggested.get("start") and suggested.get("end"):
                    query.update(start=suggested["start"], end=suggested["end"])
                if not query.get("name") and suggested.get("name"):
                    query["name"] = suggested["name"]
                if mode := suggested.get("mode"):
                    query.update(mode=mode, name=suggested["name"])
            answer = answer_record_question(kitchen, query, previous, today, selected)
            if not suggested or suggested.get("kind") == query["kind"]:
                result = answer
            return answer["answer"]

        @tool(description="查某食材有效的入庫紀錄。latest 查最近，same 查上一則答案指的那筆，older 查再前一筆。日期為 YYYY-MM-DD。")
        def find_inventory_events(ingredient_name: str, mode: Literal["latest", "same", "older"] = "latest",
                                  start_date: str = "", end_date: str = "") -> str:
            return lookup({"kind": "inventory", "name": ingredient_name, "mode": mode,
                           "start": start_date, "end": end_date})

        @tool(description="查現有食材批次在指定期間的登記效期，也列出未填效期的批次。日期為 YYYY-MM-DD。")
        def find_expiring_food(start_date: str = "", end_date: str = "") -> str:
            return lookup({"kind": "expiry", "start": start_date, "end": end_date})

        @tool(description="查晚餐日曆安排 planned 或實際烹煮紀錄 cooked。可用食譜名稱與 YYYY-MM-DD 日期篩選。")
        def find_dinner_events(kind: Literal["planned", "cooked"], start_date: str = "", end_date: str = "",
                               recipe_name: str = "") -> str:
            return lookup({"kind": kind, "name": recipe_name, "start": start_date, "end": end_date})

        agent = Agent(
            client=client, name="廚房紀錄助理",
            tools=[find_inventory_events, find_expiring_food, find_dinner_events],
            context_providers=[SkillsProvider(SKILLS, disable_load_skill_approval=True)],
            instructions=("以繁體中文唯讀查詢廚房紀錄。每輪先用 load_skill 載入對應技能，再呼叫該技能指定的工具。"
                          "只回覆工具提供的內容。食材與菜名須來自問題或前一輪，請勿猜測，不執行入庫、扣庫存或改日曆。"),
        )
        prompt = (f"台北今天 {today}，日曆選取日 {selected or today}。\n"
                  + "前一筆話題 " + json.dumps({key: previous[key] for key in ("kind", "name") if key in previous},
                                                         ensure_ascii=False)
                  + "\n問題 " + message)
        messages, session, count = start_chat_turn(agent, prompt, history, memo)
        with trace_call("廚房紀錄 Agent", {"日曆選取日": selected or str(today)}) as entry:
            options = model_run_options(260, tool_choice={"mode": "required", "required_function_name": "load_skill"})
            await asyncio.wait_for(agent.run(messages, session=session, options=options), timeout=28)
            entry["result"] = {"完成查詢": result is not None}
        if result is not None:
            memo.update(session=session, count=count + 1)
        return result
    except KitchenError:
        raise
    except Exception as error:
        logger.warning("Calendar agent unavailable: %s", type(error).__name__)
        return None
