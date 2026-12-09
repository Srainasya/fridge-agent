"""Delegate receipt recognition and dinner advice on either side of confirmation."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re

from execution_trace import dinner_result, trace_call
from kitchen import Kitchen, KitchenError, fallback_catalog, plan_options, today_local
from receipt_meal import meal_candidates
from talk import plan_summary

logger = logging.getLogger(__name__)


def model_enabled() -> bool:
    return os.getenv("PANTRY_LLM", "demo").lower() in {"azure", "ollama"}


def confirmed_receipt(kitchen: Kitchen, event_id: object, *, include_stock=False):
    if not isinstance(event_id, str) or not re.fullmatch(r"[a-zA-Z0-9-]{12,64}", event_id):
        raise KitchenError("請先核對收據明細並確認入庫。")
    with kitchen.connect() as conn:
        entry = conn.execute(
            "SELECT detail FROM journal WHERE id=? AND kind='add' AND fingerprint IS NOT NULL AND undone=0",
            (event_id,),
        ).fetchone()
        if entry is None:
            raise KitchenError("找不到已確認的收據入庫紀錄，請先核對收據明細。")
        if include_stock:
            return set(json.loads(entry["detail"]).get("lot_ids", [])), kitchen._lots(conn)


async def _coordinate(client, step, message: str, *,
                      instructions="呼叫唯一可用的晚餐助理工具，只對已確認入庫的食材庫存提供建議。") -> None:
    from agent_framework import Agent
    from maf_app import model_run_options

    coordinator = Agent(
        client=client,
        name="冰箱開飯主助理",
        tools=[step],
        instructions=instructions,
    )
    with trace_call("冰箱開飯主助理", {"可委派工具": getattr(step, "name", "晚餐助理")}) as entry:
        await asyncio.wait_for(
            coordinator.run(message, options=model_run_options(120, tool_choice="required")), timeout=90)
        entry["result"] = {"執行": "主助理完成回合"}


async def recognize_photo(data: bytes, media_type: str) -> list[dict]:
    try:
        from maf_app import read_receipt

        return await read_receipt(data, media_type)
    except ImportError as error:
        raise KitchenError("請先安裝 requirements-maf.txt 的套件，再使用收據辨識助理。") from error


async def plan_confirmed_receipt(kitchen: Kitchen, options: dict) -> dict | None:
    from agent_framework import tool
    from maf_app import dinner_agent, model_run_options, provider, run_plan

    selected = plan_options(options)
    client = provider()
    if client is None:
        return None
    plan = None
    note = ""
    lock = asyncio.Lock()

    @tool(description="委派晚餐助理依已確認的庫存和晚餐條件，核對並解釋今晚能煮的菜色。")
    async def plan_dinner_from_confirmed_stock() -> str:
        nonlocal plan, note
        with trace_call("plan_dinner_from_confirmed_stock", selected) as entry:
            async with lock:
                if plan is None:
                    plan = await run_plan(kitchen, selected)
                    note = (await dinner_agent(kitchen, client=client).run(
                        "用一句話說出用得到哪些庫存和最適合的菜，避免重述人數、補買條件或一般操作說明。"
                        "只能使用以下試算內容，公開食譜的待核對份量仍須確認。\n" + plan_summary(plan),
                        options=model_run_options(220, tool_choice="none"),
                    )).text.strip()[:800]
            entry["result"] = dinner_result(plan)
            return note or "已依最新庫存試算晚餐。"

    try:
        await _coordinate(client, plan_dinner_from_confirmed_stock,
                          "使用者已確認收據入庫。請呼叫 plan_dinner_from_confirmed_stock 委派晚餐助理規劃。")
    except Exception as error:
        logger.warning("Receipt dinner agent unavailable: %s", type(error).__name__)
    if plan is not None and note:
        plan["advisor_note"] = note
        plan["trace"] = ["主助理委派晚餐助理解讀試算", *plan["trace"]]
    elif plan is not None:
        plan["trace"] = ["晚餐助理沒有補充說明，顯示庫存試算結果", *plan["trace"]]
    return plan


async def plan_receipt_meal(kitchen: Kitchen, event_id: object, options: object, *,
                            use_agent: bool, preferred: object = None) -> dict:
    with trace_call("核對收據入庫紀錄", {}) as entry:
        receipt_lots, lots = confirmed_receipt(kitchen, event_id, include_stock=True)
        entry["result"] = {"入庫批次": len(receipt_lots), "庫存批次": len(lots)}
    if not isinstance(options, dict):
        raise KitchenError("請重新確認晚餐條件。")
    selected = plan_options({key: value for key, value in options.items() if key != "recipe_id"})
    with trace_call("合併試算主食與配菜", selected) as entry:
        choices = meal_candidates(fallback_catalog(), lots, receipt_lots, selected, today_local())
        dishes = [{"編號": index, "主食": meal["main"]["name"], "配菜": meal["side"]["name"],
                   "本次新食材": meal["receipt_used"], "缺料": meal["missing"]}
                  for index, meal in enumerate(choices, 1)]
        entry["result"] = {"可比較的最佳搭配": dishes}
    trace = ["確認收據已入庫", "用同一份庫存合併試算主食與配菜"]
    chosen = next((meal for meal in choices if [meal["main"]["id"], meal["side"]["id"]] == preferred),
                  choices[0] if choices else None)
    result = {"event_id": event_id, "options": selected, "meal": chosen, "trace": trace}
    if not choices or not use_agent:
        return result

    try:
        from agent_framework import tool
        from maf_app import dinner_agent, model_run_options, provider

        if (client := provider()) is None:
            return result

        delegated = False
        lock = asyncio.Lock()

        @tool(description="委派晚餐助理從已核對的主食與配菜組合擇一，優先搭配本次入庫食材。")
        async def arrange_main_and_side() -> str:
            nonlocal delegated
            with trace_call("arrange_main_and_side", {"候選搭配": dishes}) as entry:
                async with lock:
                    if not delegated:
                        delegated = True
                        answer = await asyncio.wait_for(dinner_agent(kitchen, client=client).run(
                            "從這些已核對的整餐選項選出搭配最合適的一組，只回覆選項的阿拉伯數字。"
                            "保留每個選項既有的主食、配菜和缺料資料。\n" + json.dumps(dishes, ensure_ascii=False),
                            options=model_run_options(120, tool_choice="none"),
                        ), timeout=25)
                        number = answer.text.strip()
                        if number in [str(index) for index in range(1, len(choices) + 1)]:
                            result["meal"] = choices[int(number) - 1]
                            trace.insert(1, "主助理委派晚餐助理選擇整餐搭配")
                meal = result["meal"]
                entry["result"] = {"主食": meal["main"]["name"], "配菜": meal["side"]["name"],
                                   "整餐缺料": meal["missing"]}
                return f"主食 {meal['main']['name']}、配菜 {meal['side']['name']}，整餐需補買 {meal['missing_count']} 種。"

        await _coordinate(client, arrange_main_and_side, "收據已確認入庫。請委派晚餐助理安排一份主食與一道配菜。",
                          instructions="呼叫安排整餐的工具。採買缺口由工具計算，使用已核對的搭配。")
    except Exception as error:
        logger.warning("Receipt meal coordination unavailable: %s", type(error).__name__)
    return result
