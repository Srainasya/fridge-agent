"""Read and summarize the kitchen records used by the calendar assistant."""
from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta
from decimal import Decimal

from execution_trace import trace_call
from kitchen import TAIPEI, Kitchen, KitchenError, clean, family_recipes, ingredient, public_amount

CHAT_HINT = "可以問「上次買香腸是什麼時候？」、「這三天哪些食材到期？」或「週五排了什麼晚餐？」"
_DAYS = "一二三四五六日"


def _date_range(text: str, today: date, selected: str) -> tuple[str, str]:
    dates = list(re.finditer(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})|(\d{1,2})月(\d{1,2})[日號]", text))
    if dates:
        try:
            values = []
            for match in dates[:2]:
                year, month, day = match.groups()[:3] if match[1] else (today.year, match[4], match[5])
                values.append(date(int(year), int(month), int(day)).isoformat())
        except ValueError as error:
            raise KitchenError("請輸入有效的日期。") from error
        return values[0], values[-1]
    match = re.search(r"(?:這|未來|接下來)([一二兩三四五六七八九十\d]{1,2})\s*天", text)
    if match:
        token = match[1]
        days = int(token) if token.isdecimal() else "零一二三四五六七八九十".find(token.replace("兩", "二"))
        if days > 0:
            return today.isoformat(), (today + timedelta(days=days - 1)).isoformat()
    if re.search(r"上(?:週|禮拜)(?![一二三四五六日天])", text):
        start = today - timedelta(days=today.weekday() + 7)
        return start.isoformat(), (start + timedelta(days=6)).isoformat()
    match = re.search(r"([上本下])?(?:週|星期|禮拜)([一二三四五六日天])", text)
    if match:
        offset = _DAYS.index(match[2].replace("天", "日")) - today.weekday()
        if match[1] == "下" or (not match[1] and offset < 0):
            offset += 7
        elif match[1] == "上":
            offset -= 7
        value = (today + timedelta(days=offset)).isoformat()
        return value, value
    for word, offset in (("今天", 0), ("明天", 1), ("昨天", -1), ("後天", 2)):
        if word in text:
            value = (today + timedelta(days=offset)).isoformat()
            return value, value
    if re.search(r"那天|這天|選取的日期|當天", text) and selected:
        return selected, selected
    return "", ""


def recognize_record_question(question: str, previous: dict, today: date, selected: str) -> dict:
    start, end = _date_range(question, today, selected)
    if re.search(r"效期|到期|過期", question):
        return {"kind": "expiry", "start": start, "end": end}
    if re.search(r"煮過|做過|烹煮|煮了", question) or re.search(r"安排|排了|排什麼|排晚餐|日曆", question):
        kind = "cooked" if re.search(r"煮過|做過|烹煮|煮了", question) else "planned"
        name = previous.get("name", "") if re.search(r"這道|那道|同一道", question) else ""
        if re.search(r"這道|那道|同一道", question) and not name:
            return {}
        return {"kind": kind, "start": start, "end": end, "name": name}
    if previous.get("kind") == "inventory":
        if re.search(r"再前一次|前一筆|前一次|更早|之前那次", question):
            return {"kind": "inventory", "name": previous["name"], "mode": "older"}
        if re.search(r"那次|這次|那筆|這筆|當時|^有多少|^多少", question):
            return {"kind": "inventory", "name": previous["name"], "mode": "same"}
    match = re.search(r"(?:購買|採買|買過|買了?|入庫(?:的)?|登記(?:的)?)([^，。！？?\n]{1,35}?)"
                      r"(?=\s*(?:是?(?:甚麼|什麼|哪一?天|何時|幾月|多少|幾克|幾顆|何日)|的時間|的日期|[，。！？?]|$))",
                      question)
    if match and match[1].strip() not in {"東西", "食材", "過", "了"}:
        return {"kind": "inventory", "name": match[1].strip(), "start": start, "end": end}
    return {}


def _event_time(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value)
    except (ValueError, TypeError):
        return None
    return (parsed if parsed.tzinfo else parsed.replace(tzinfo=TAIPEI)).astimezone(TAIPEI)


def _range(start: str, end: str, default_start: date, default_end: date) -> tuple[str, str]:
    try:
        first = date.fromisoformat(start or end) if start or end else default_start
        last = date.fromisoformat(end or start) if start or end else default_end
        if first > last:
            raise ValueError
    except (ValueError, TypeError) as error:
        raise KitchenError("請確認查詢的起訖日期。") from error
    return first.isoformat(), last.isoformat()


def _reference(day: str, target: str, event_id: str = "") -> dict:
    return {"date": day, "target": target, "event_id": event_id}


def _inventory(kitchen: Kitchen, query: dict, previous: dict, today: date) -> dict:
    name = ingredient(query.get("name"))
    mode = query.get("mode", "latest")
    bounds = _range(query.get("start", ""), query.get("end", ""), date.min, today)
    with kitchen.connect() as conn:
        events = conn.execute(
            "SELECT j.id, j.rowid AS ordinal, j.time, j.detail, j.fingerprint IS NOT NULL AS imported "
            "FROM journal j WHERE j.kind='add' AND j.undone=0 AND EXISTS "
            "(SELECT 1 FROM json_each(j.detail, '$.items') i WHERE json_extract(i.value, '$.name')=?)",
            (name,),
        ).fetchall()
    ordered = sorted(((stamp, row["ordinal"], row) for row in events if (stamp := _event_time(row["time"]))),
                     key=lambda item: item[:2], reverse=True)
    if mode in {"same", "older"}:
        event_id = previous.get("event_id") if previous.get("kind") == "inventory" and previous.get("name") == name else None
        index = next((index for index, (_, _, row) in enumerate(ordered) if row["id"] == event_id), None)
        if index is None:
            return {"answer": "找不到前一輪指的有效入庫紀錄。請再說一次要查的食材。", "references": []}
        matches = ordered[index:index + 1] if mode == "same" else ordered[index + 1:index + 2]
    else:
        matches = [(stamp, ordinal, row) for stamp, ordinal, row in ordered
                   if bounds[0] <= stamp.date().isoformat() <= bounds[1]][:1]
    if not matches:
        return {"answer": f"目前找不到「{name}」符合這次條件的有效入庫紀錄。", "references": []}
    stamp, _, row = matches[0]
    totals = {}
    for item in json.loads(row["detail"])["items"]:
        if item["name"] == name:
            unit = item["unit"]
            totals[unit] = totals.get(unit, Decimal(0)) + Decimal(str(item["quantity"]))
    quantities = "、".join(f"{quantity.normalize():f} {unit}" for unit, quantity in totals.items())
    source = "收據或清單匯入" if row["imported"] else "手動登記"
    date_label = stamp.strftime("%Y/%m/%d %H:%M")
    label = {"same": "那筆入庫", "older": "再前一筆入庫"}.get(mode, "最近一次入庫")
    return {"answer": f"「{name}」{label}是 {date_label}，登記了 {quantities}（{source}）。",
            "references": [_reference(stamp.date().isoformat(), "event", row["id"])],
            "context": {"kind": "inventory", "name": name, "event_id": row["id"]}}


def _expiry(kitchen: Kitchen, query: dict, today: date) -> dict:
    start, end = _range(query.get("start", ""), query.get("end", ""), today, today + timedelta(days=2))
    lots = kitchen.snapshot()
    expired = [lot for lot in lots if lot["expiry"] and start <= lot["expiry"] <= end]
    undated = [lot for lot in lots if not lot["expiry"]]
    lines = [f"{start} 至 {end}，有 {len(expired)} 批食材的登記效期落在這幾天。"]
    for lot in expired[:12]:
        lines.append(f"{lot['expiry']}　{lot['name']} {public_amount(lot['quantity'])} {lot['unit']}（{lot['location']}）")
    if len(expired) > 12:
        lines.append("可開啟日期查看該天完整批次。")
    if undated:
        names = "、".join(dict.fromkeys(lot["name"] for lot in undated[:12]))
        lines.append(f"另有 {len(undated)} 批未填日期，包含 {names}。")
    return {"answer": "\n".join(lines),
            "references": [_reference(day, "expiry") for day in sorted({lot["expiry"] for lot in expired})[:7]],
            "context": {"kind": "expiry"}}


def _dinner(kitchen: Kitchen, query: dict, today: date, selected: str) -> dict:
    kind = query["kind"]
    selected_day = date.fromisoformat(selected) if selected else today
    baseline = selected_day if kind == "planned" else today - timedelta(days=6)
    start, end = _range(query.get("start", ""), query.get("end", ""), baseline,
                        selected_day if kind == "planned" else today)
    name = clean(query.get("name"))[:60]
    with kitchen.connect() as conn:
        if kind == "planned":
            names = {recipe["id"]: recipe["name"] for recipe in family_recipes()}
            rows = conn.execute("SELECT substr(key, 17) AS day, value FROM kitchen_meta "
                                "WHERE key BETWEEN ? AND ? ORDER BY key",
                                (f"calendar_dinner:{start}", f"calendar_dinner:{end}"))
            records = [(row["day"], names[row["value"]], "") for row in rows if row["value"] in names]
        else:
            rows = conn.execute("SELECT id, time, detail FROM journal WHERE kind='cook' AND undone=0 ORDER BY rowid DESC")
            records = [(stamp.date().isoformat(), json.loads(row["detail"]).get("recipe", ""), row["id"])
                       for row in rows if (stamp := _event_time(row["time"]))]
    found = [(day, dish, event_id) for day, dish, event_id in records
             if dish and start <= day <= end and (not name or name.casefold() in dish.casefold())]
    label = "晚餐安排" if kind == "planned" else "烹煮紀錄"
    period = start if start == end else f"{start} 至 {end}"
    if not found:
        return {"answer": f"{period} 沒有符合條件的{label}。", "references": []}
    lines = [f"{period} 的{label}（{len(found)} 筆）", *[f"{day}　{dish}" for day, dish, _ in found[:8]]]
    return {"answer": "\n".join(lines), "references": [
        _reference(day, "event" if event_id else "dinner", event_id) for day, _, event_id in found[:8]],
        "context": {"kind": kind, "name": found[0][1] if len(found) == 1 else name}}


def answer_record_question(kitchen: Kitchen, query: dict, previous: dict, today: date, selected: str) -> dict:
    kind = query.get("kind")
    labels = {"inventory": "find_inventory_events", "expiry": "find_expiring_food",
              "planned": "find_dinner_events", "cooked": "find_dinner_events"}
    if kind not in labels:
        return {"answer": CHAT_HINT, "references": []}
    with trace_call(labels[kind], query) as entry:
        if kind == "inventory":
            result = _inventory(kitchen, query, previous, today)
        elif kind == "expiry":
            result = _expiry(kitchen, query, today)
        else:
            result = _dinner(kitchen, query, today, selected)
        entry["result"] = {"回答": result["answer"], "紀錄連結": len(result["references"])}
        return result
