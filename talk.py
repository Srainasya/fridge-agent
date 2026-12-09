"""Conversation rules for the dinner planner."""
from __future__ import annotations

import re

from kitchen import ALIASES, Kitchen, KitchenError, clean, parse_excludes

NUMBERS = {**{str(n): n for n in range(10)}, **dict(zip("零一二三四五六七八九", range(10))), "兩": 2}
NUMBER = r"(?:[-+]?(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?|[零一二三四五六七八九兩十百千]+|半)"


def conversation_turns(history: object) -> list[dict]:
    if not isinstance(history, list):
        return []
    return [{"role": turn["role"], "text": turn["text"].strip()[:1600]}
            for turn in history[-32:] if isinstance(turn, dict) and turn.get("role") in ("user", "assistant")
            and isinstance(turn.get("text"), str) and turn["text"].strip()]


def _count(value: str, minimum: int, maximum: int, error: str) -> int:
    if value in NUMBERS:
        number = NUMBERS[value]
    elif value.isascii():
        try:
            number = int(value.replace(",", ""))
        except ValueError as exc:
            raise KitchenError(error) from exc
    elif value.count("十") == 1:
        tens, ones = value.split("十")
        number = NUMBERS.get(tens or "一", maximum + 1) * 10 + NUMBERS.get(ones or "零", maximum + 1)
    else:
        raise KitchenError(error)
    if not minimum <= number <= maximum:
        raise KitchenError(error)
    return number


def recognize_options(message: str, previous: dict | None = None) -> dict:
    options = {"servings": 2, "max_buy": 1, "excludes": [], "focus": "", **(previous or {})}
    message = clean(message)
    count = re.search(rf"(?<![0-9.零一二三四五六七八九兩十百千])({NUMBER})\s*(?:個?人|份|位)(?:份)?", message)
    shopping = re.search(rf"(?:最多(?:再)?買|最多補(?:買)?|只(?:想|能)?買|補買|補)\s*({NUMBER})\s*(?:樣|種|項)", message)
    if count:
        options["servings"] = _count(count[1], 1, 8, "人數請選 1–8 人，並以整數表示（例如：兩人份）。")
    if shopping:
        options["max_buy"] = _count(shopping[1], 0, 5, "補買種數請選 0–5 種，並以整數表示。")
    only_stock = re.search(r"只用(?:我(?:家|目前|現在)?(?:的)?)?(?:家裡|冰箱|現有|手邊)", message)
    if only_stock or re.search(r"(?:不想買|不用買|不要買|不買|零採買|不補買|不想出門買)", message):
        options["max_buy"] = 0
    if only_stock or re.search(r"(?:用|看看|看|照)(?:我(?:家|目前|現在)?(?:的)?)?(?:現有|冰箱|手邊|有什麼)的?食材|看(?:看)?我有什[麼么]", message):
        options["focus"] = ""
        options.pop("recipe_id", None)
    if re.search(r"(?:清除排除|取消忌口|都可以吃|沒有忌口)", message):
        options["excludes"] = []
    aliases = sorted(ALIASES, key=len, reverse=True)
    known_start = "(?:" + "|".join(re.escape(alias) for alias in aliases) + ")"
    exclusion_cue = r"(?:不能吃|不想吃|不想用|不吃|排除|避開|不要放|不要加|不要用|不要|不放|不加)"
    # A following positive request is a separate condition, even without punctuation.
    choice_end = rf"(?=[，,。；;？?\n]|{exclusion_cue}|想用|想吃|想煮|用掉|指定|最多|補買|改成|但|然後|我有|我家有|(?<!食)(?:用|有)\s*{known_start}|$)"
    choices = re.findall(exclusion_cue + r"\s*(.*?)" + choice_end, message, re.IGNORECASE)
    allergy_reaction = r"(?:會過敏|有過敏反應|過敏)"
    allergy_targets = re.findall(rf"(?<!不)(?<!沒)對於?\s*([^。；;！？?\n]+?)\s*{allergy_reaction}", message)
    allergy_list = rf"{known_start}(?:\s*[、，,及和跟與]\s*{known_start})*"
    allergy_targets += re.findall(rf"(?:^|[，,。；;！？?\n])\s*({allergy_list})\s*{allergy_reaction}", message,
                                  re.IGNORECASE)
    choices.extend(item for item in allergy_targets if not re.search(r"(?:不|沒有|沒)\s*$", item))
    for choice in choices:
        if re.match(r"(?:買|補買|出門買|採買)", choice):
            continue
        known = sorted(
            {name for alias, name in ALIASES.items()
             if re.search(r"(?<![a-z])" + re.escape(alias) + r"(?![a-z])", choice.casefold())},
            key=lambda name: choice.find(name) if name in choice else len(choice),
        )
        if known:
            options["excludes"] = parse_excludes([*options["excludes"], *known])
        else:
            name = re.split(r"(?:可以|有什麼|能煮|還能|想|幫我)", choice, maxsplit=1)[0].strip()
            if name:
                options["excludes"] = parse_excludes([*options["excludes"], name])
    # Match a known ingredient directly after a request, rather than guessing from
    # any ingredient-like word elsewhere in the sentence or an exclusion clause.
    def requested_ingredient(text: str) -> str | None:
        text = text.strip().casefold()
        for alias in aliases:
            if not text.startswith(alias):
                continue
            suffix = text[len(alias):]
            if suffix and not re.match(r"(?:\s|[，,。；;？?、\d]|做|煮|料理|可以|能|來|的|吧|嗎|和|跟|與|還有|但|想|不|最多|補買|$)", suffix):
                continue
            name = ALIASES[alias]
            if name not in options["excludes"]:
                return name
        return None

    cue = r"(?:想用|想吃|想煮|用掉|指定|用我家(?:的)?|有|用)\s*"
    uses = sorted(re.finditer(cue, message),
                  key=lambda use: (use.group().strip() in {"有", "用"}, use.start()))
    for use in uses:
        if re.search(r"(?:不想|不|不要|沒有|沒|食)$", message[:use.start()]):
            continue
        name = requested_ingredient(message[use.end():])
        if name:
            options["focus"] = name
            options.pop("recipe_id", None)
            break
    else:
        # Ingredient-first questions are also explicit: "牛肉可以做什麼？".
        query = re.match(r"(.+?)(?:可以|能)(?:做|煮|吃)", message)
        if query:
            name = requested_ingredient(query[1])
            if name:
                options["focus"] = name
                options.pop("recipe_id", None)
    if re.search(r"(?:不限食材|清除指定|取消指定)", message):
        options["focus"] = ""
        options.pop("recipe_id", None)
    return options


def kitchen_summary(kitchen: Kitchen) -> str:
    state = kitchen.state()
    if not state["lots"]:
        return "冰箱庫存目前是空的。可以先匯入收據或登記食材。"
    rows = ["| 食材 | 剩餘 | 位置 | 日期 |", "|---|---:|---|---|"]
    for lot in state["lots"]:
        name = lot["name"].replace("|", "｜")
        status = " · 已過標示日期" if lot["days"] is not None and lot["days"] < 0 else ""
        rows.append(f"| {name} | {lot['quantity']:g} {lot['unit']} | {lot['location']} | "
                    f"{lot['expiry'] or '未填'}{status} |")
    return "\n".join(rows)


def plan_summary(plan: dict) -> str:
    opts = plan["options"]
    lines = [f"**{opts['servings']} 人份 · 最多補買 {opts['max_buy']} 種**"]
    if opts["excludes"]:
        lines.append("排除食材 " + "、".join(opts["excludes"]))
    if opts["focus"]:
        lines.append("指定使用 " + opts["focus"])
    if plan.get("message"):
        lines.append(plan["message"])
    for index, menu in enumerate(plan["matched"][:3], 1):
        missing = "、".join(f"{row['name']} {row['quantity']:g} {row['unit']}" for row in menu["missing"])
        used = "、".join(f"{row['name']} {row['quantity']:g} {row['unit']}" for row in menu.get("stock_used", []))
        urgent = "、".join(menu["urgent"])
        lines.append(f"**{index}. {menu['name']}** · 約 {menu['minutes']} 分鐘\n"
                     + (f"用到庫存 {used}。" if used else "")
                     + (f"需補買 {missing}。" if missing else "目前庫存足夠。")
                     + (f"優先用掉 {urgent}。" if urgent else ""))
    if not plan["matched"]:
        closest = plan["closest"]
        lines.append("目前沒有符合全部條件且在補買上限內的菜色。")
        if closest:
            lacks = "、".join(f"{x['name']} {x['quantity']:g} {x['unit']}" for x in closest["missing"])
            lines.append(f"最接近的是 **{closest['name']}**，需要補買 {lacks}。")
        for menu in plan.get("alternatives", []):
            lines.append(f"也可改用其他食材製作 **{menu['name']}**，請先調整指定食材再規劃。")
    for recipe in plan.get("public_suggestions", []):
        used = "、".join(recipe["stock_used"])
        lines.append(f"公開食譜 **{recipe['name']}** · 可用庫存 {used} · 原食譜需準備 {recipe['missing_count']} 種，"
                     f"另有 {recipe['check_count']} 項份量待核對。" +
                     ("超過本次補買上限，僅供參考。" if recipe.get("over_limit") else ""))
    if plan.get("public_search_note"):
        lines.append(plan["public_search_note"])
    return "\n\n".join(lines)


def menu_by_id(plan: dict | None, menu_id: str) -> dict:
    menus = list((plan or {}).get("matched", []))
    if (plan or {}).get("closest"):
        menus.append(plan["closest"])
    for menu in menus:
        if menu["id"] == menu_id:
            return menu
    raise KitchenError("請先取得晚餐建議並重新選擇。")
