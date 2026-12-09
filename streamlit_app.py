"""Streamlit conversation UI for the fridge agents and inventory workflow."""
from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import pandas as pd
import streamlit as st
from dotenv import load_dotenv

from kitchen import DATA, ROOT, Kitchen, KitchenError, demo_receipt, normalize_row
from maf_app import dinner_agent, provider, remote_search, run_plan, web_recipe_search
from shopping_card import shopping_png
from talk import kitchen_summary, plan_summary, recognize_options
from web_demo import preview_bytes


logger = logging.getLogger(__name__)
RECEIPT_COLUMNS = ("name", "quantity", "unit", "expiry", "location")


def initialize() -> Kitchen:
    state = st.session_state
    if "kitchen" not in state:
        load_dotenv(ROOT / ".env")
        demo = os.getenv("PANTRY_DEMO") == "1"
        database = None
        if demo:
            state.demo_directory = TemporaryDirectory(prefix="fridge-streamlit-")
            database = Path(state.demo_directory.name) / "demo.sqlite3"
        kitchen = Kitchen(database)
        kitchen.setup(seed=demo)
        state.kitchen = kitchen
        state.messages = []
        state.options = {"excludes": kitchen.state()["excludes"]}
        state.cooking_undos = {}
    return state.kitchen


def say(text: str, *, role: str = "assistant") -> None:
    st.session_state.messages.append((role, text))
    with st.chat_message(role):
        render_message(role, text)


def render_message(role: str, text: str) -> None:
    if role == "user":
        st.text(text)
    else:
        st.markdown(text)


def plan_dinner(kitchen: Kitchen, options: dict) -> None:
    with st.spinner("正在依庫存規劃晚餐…"):
        plan = asyncio.run(run_plan(kitchen, options))
    st.session_state.options = plan["options"]
    st.session_state.plan = plan
    st.session_state.plan_key = uuid4().hex
    say(plan_summary(plan))


async def stream_advisor(kitchen: Kitchen, text: str) -> None:
    # Each turn runs in its own event loop. Only the MAF conversation session
    # persists across turns; an async model client belongs to a single loop.
    state = st.session_state
    client = provider()
    if client is None:
        raise KitchenError("請在 .env 啟用 Azure 或 Ollama 模型後使用 /聊。")
    answer = ""
    async with dinner_agent(kitchen, client=client) as agent:
        if state.get("advisor_session") is None:
            state.advisor_session = agent.create_session()
        with st.chat_message("assistant"):
            output = st.empty()
            async with asyncio.timeout(90):
                async for update in agent.run(text, stream=True, session=state.advisor_session):
                    if update.text:
                        answer += update.text
                        output.markdown(answer)
    if not answer.strip():
        raise KitchenError("晚餐助理這次沒有回覆，請重試。")
    state.messages.append(("assistant", answer))


def show_preview(preview: dict, photo: bytes | None = None) -> None:
    st.session_state.receipt = {**preview, "photo": photo}


def correct_receipt(argument: str) -> None:
    preview = st.session_state.get("receipt")
    fields = argument.split()
    if not preview or len(fields) not in (4, 5) or not fields[0].isascii() or not fields[0].isdigit():
        raise KitchenError("請先匯入收據，再輸入 /修正 1 嫩豆腐 300 g。")
    index = int(fields[0]) - 1
    rows = list(preview["rows"])
    if not 0 <= index < len(rows):
        raise KitchenError("請輸入預覽清單中的序號。")
    row = {**rows[index], "name": fields[1], "quantity": fields[2], "unit": fields[3]}
    if len(fields) == 5:
        row["expiry"] = fields[4]
    normalize_row(row)
    rows[index] = row
    show_preview({**preview, "rows": rows, "preview_id": uuid4().hex}, preview["photo"])


def handle_message(kitchen: Kitchen, text: str, upload=None) -> None:
    if upload is not None:
        data = upload.getvalue()
        with st.spinner("正在讀取上傳的收據或清單…"):
            preview = preview_bytes(upload.name, data)
        show_preview(preview, data if preview.get("receipt_flow") else None)
        return

    command, _, argument = text.partition(" ")
    argument = argument.strip()
    if text == "/示範收據":
        show_preview(demo_receipt(), (DATA / "demo_receipt.png").read_bytes())
    elif text in {"/庫存", "查看冰箱庫存", "冰箱有什麼"}:
        say(kitchen_summary(kitchen))
    elif command == "/修正":
        correct_receipt(argument)
    elif command == "/聊":
        if not argument:
            raise KitchenError("請在 /聊 後面輸入想問助理的內容。")
        asyncio.run(stream_advisor(kitchen, argument))
    elif command in {"/食譜", "/網搜"}:
        if not argument:
            raise KitchenError("請在指令後面輸入食材名稱，例如 /食譜 豆腐。")
        with st.spinner("正在查找食譜…"):
            if command == "/網搜":
                say(asyncio.run(web_recipe_search(argument)))
            else:
                result = asyncio.run(remote_search(argument))
                lines = [f"**食譜來源 · {result['source']}**"]
                if result.get("message"):
                    lines.append(result["message"])
                lines.extend(f"- [{item['name']}]({item['url']})" if item.get("url") else f"- {item['name']}"
                             for item in result["results"])
                say("\n\n".join(lines))
    else:
        plan_dinner(kitchen, recognize_options(text, st.session_state.options))


def refresh_after_inventory_change(kitchen: Kitchen, title: str) -> None:
    st.session_state.pop("plan", None)
    say(title)
    try:
        plan_dinner(kitchen, st.session_state.options)
    except Exception as error:
        logger.warning("Streamlit dinner refresh failed: %s", type(error).__name__)
        say("庫存已更新。晚餐規劃暫時無法完成，可再送出一則晚餐需求重試。")
    st.rerun()


def receipt_editor(kitchen: Kitchen, preview: dict) -> None:
    st.subheader(preview["source"])
    if preview["photo"] is not None:
        with st.expander("查看原圖"):
            st.image(preview["photo"])
    if not preview["rows"]:
        st.info("助理沒有讀到食材名稱。可查看原圖並補登食材。")
    st.caption("請核對食材、數量與單位。有效日期以包裝標示為準。")
    table = pd.DataFrame(preview["rows"], columns=RECEIPT_COLUMNS).astype("string")
    table["quantity"] = pd.to_numeric(table["quantity"], errors="coerce").astype("Float64")
    with st.form("receipt-form"):
        edited = st.data_editor(
            table, hide_index=True, num_rows="dynamic", key=f"receipt-{preview['preview_id']}",
            column_config={
                "name": st.column_config.TextColumn("食材", required=True, max_chars=35),
                "quantity": st.column_config.NumberColumn("數量", required=True, min_value=0.001),
                "unit": st.column_config.SelectboxColumn("單位", required=True, options=["g", "kg", "mL", "L", "顆"]),
                "expiry": st.column_config.TextColumn("有效日期", help="YYYY-MM-DD"),
                "location": st.column_config.SelectboxColumn("位置", options=["冷藏", "冷凍", "常溫"], default="冷藏"),
            },
        )
        confirm = st.form_submit_button("確認入庫並規劃晚餐", type="primary")
    if confirm:
        rows = edited.astype(object).where(edited.notna(), None).to_dict("records")
        try:
            result = kitchen.add(rows, action_id=preview["preview_id"], fingerprint=preview["fingerprint"])
        except KitchenError as error:
            st.error(str(error))
        else:
            st.session_state.pop("receipt")
            refresh_after_inventory_change(kitchen, result["title"] + "。")


def plan_actions(kitchen: Kitchen, plan: dict) -> None:
    state = st.session_state
    menus = plan["matched"][:3] or ([plan["closest"]] if plan["closest"] else [])
    for menu in menus:
        key = f"{state.plan_key}-{menu['id']}"
        with st.expander(f"{menu['name']} · 查看做法"):
            st.markdown("\n".join(f"- {row['name']} {row['quantity']:g} {row['unit']}" for row in menu["needed"]))
            st.markdown("\n".join(f"{index}. {step}" for index, step in enumerate(menu["steps"], 1)))
            if menu["missing"]:
                card = shopping_png(menu)
                st.image(card, width="stretch")
                st.download_button("下載採買圖片", card, "shopping-list.png", "image/png",
                                   key=f"shopping-{key}", on_click="ignore")
            elif st.button("確認煮完，扣庫存", key=f"cook-{key}"):
                try:
                    result = kitchen.cook(menu["id"], plan["options"], action_id=f"{state.plan_key}-{menu['id']}")
                except KitchenError as error:
                    st.error(str(error))
                else:
                    state.cooking_undos[result["id"]] = (uuid4().hex, menu["name"])
                    refresh_after_inventory_change(kitchen, result["title"] + "。")
    with st.expander("查看規劃依據"):
        for step in plan["trace"]:
            st.text(step)


def undo_actions(kitchen: Kitchen, actions: dict) -> None:
    with st.expander("撤銷烹煮"):
        for event_id, (action_id, name) in reversed(actions.items()):
            if st.button(f"撤銷 {name} 的扣庫存", key=f"undo-{action_id}"):
                try:
                    result = kitchen.undo_cook(event_id, action_id=action_id)
                except KitchenError as error:
                    st.error(str(error))
                else:
                    del actions[event_id]
                    refresh_after_inventory_change(kitchen, result["title"] + "。")


def main() -> None:
    st.set_page_config(page_title="冰箱開飯", page_icon="🥬")
    kitchen = initialize()
    state = st.session_state
    st.title("冰箱開飯")
    if not state.messages:
        st.write("告訴助理今晚幾個人吃、想用哪些食材，或附上一張收據照片來登記食材。")
    starter = ""
    with st.sidebar:
        if os.getenv("PANTRY_DEMO") == "1":
            st.caption("示範庫存")
        if st.button("查看庫存"):
            starter = "/庫存"
        if st.button("試用示範收據"):
            starter = "/示範收據"
        with st.expander("聊天指令"):
            st.markdown("`/聊 冰箱有什麼？`\n\n`/食譜 豆腐`\n\n`/網搜 番茄`")

    for role, text in state.messages:
        with st.chat_message(role):
            render_message(role, text)
    prompt = st.chat_input("例如：兩人份，想用豆腐", max_chars=400, accept_file=True,
                           file_type=["png", "jpg", "jpeg", "csv"], max_upload_size=4)
    if prompt or starter:
        text = (prompt.text if prompt else starter).strip()
        upload = next(iter(prompt.files), None) if prompt else None
        say(f"{text}\n上傳 {upload.name}".strip() if upload else text, role="user")
        try:
            handle_message(kitchen, text, upload)
        except KitchenError as error:
            say(str(error))
        except TimeoutError:
            say("助理回應逾時，請再試一次。")
        except Exception as error:
            logger.warning("Streamlit request failed: %s", type(error).__name__)
            say("這次操作暫時無法完成，請重試。若使用模型，請檢查設定與連線。")

    if receipt := state.get("receipt"):
        receipt_editor(kitchen, receipt)
    if plan := state.get("plan"):
        plan_actions(kitchen, plan)
    if state.cooking_undos:
        undo_actions(kitchen, state.cooking_undos)


if __name__ == "__main__":
    main()
