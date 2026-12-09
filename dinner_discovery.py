"""Find public alternatives for the ingredients in a dinner stock snapshot."""
from __future__ import annotations

import asyncio
import re
from collections import Counter

import recipe_api
from execution_trace import trace_call
from kitchen import ALIASES, SEASONINGS, KitchenError, usable_lots
from public_recipe_plan import plan_public_recipe, stock_name, translations


def candidate_queries(options: dict, stock: list[dict]) -> list[str]:
    if options["focus"]:
        names = [options["focus"]]
    else:
        excluded = set(options["excludes"]) | SEASONINGS
        amounts = Counter()
        for lot in stock:
            if lot["name"] not in excluded:
                amounts[lot["name"]] += lot["quantity"]
        names = sorted(amounts, key=lambda name: (-amounts[name], name))

    queries, terms = [], set()
    for name in names:
        term = recipe_api.search_term(name)
        if term and term not in terms:
            queries.append(name)
            terms.add(term)
        if len(queries) == 2:
            break
    return queries


def public_suggestion(summary: dict, detail: dict, lots: list[dict], plan: dict) -> dict | None:
    if not (detail.get("live") or detail.get("cached")):
        return None
    ingredients = [{**item, "label": translations().get(item["name"].casefold(), item["name"])}
                   for item in detail.get("ingredients", [])]
    options = plan["options"]
    excluded = {stock_name(name) for name in options["excludes"]}
    excluded_aliases = [alias for alias, name in ALIASES.items() if stock_name(name) in excluded and alias.isascii()]
    keys = [stock_name(item["name"]) for item in ingredients]
    for item, key in zip(ingredients, keys):
        raw = item["name"].casefold()
        if key in excluded or any(re.search(rf"\b{re.escape(alias)}\b", raw) for alias in excluded_aliases):
            return None
    if options["focus"] and stock_name(options["focus"]) not in keys:
        return None
    try:
        report = plan_public_recipe({"id": summary["id"], "name": detail["name"], "ingredients": ingredients}, lots, plan["today"])
    except KitchenError:
        return None

    # Preserve the displayed source units. A pantry name match in ounces or
    # cups is only an option to inspect until the quantities can be compared.
    have = {stock_name(lot["name"]): lot["name"] for lot in lots}
    have_main = {key for key, name in have.items() if name not in SEASONINGS}
    used, missing = {}, set()
    for key, row in zip(keys, report["rows"]):
        if row["status"] == "missing":
            missing.add(key)
        if key in have_main and (row.get("available", 0) or row.get("stock")):
            used[key] = have[key]
    if not used:
        return None
    return {**summary, "stock_used": list(used.values()), "missing_count": len(missing),
            "over_limit": len(missing) > options["max_buy"],
            "check_count": sum(row["status"] == "check" or row["status"] == "missing" and "missing" not in row
                               for row in report["rows"]),
            "cached": bool(detail.get("cached")), "report": report}


async def add_public_options(plan: dict, lots: list[dict], search, details) -> None:
    if not plan["needs_discovery"]:
        return
    stock = usable_lots(lots, plan["today"])
    queries = candidate_queries(plan["options"], stock)
    if not queries:
        plan["public_search_note"] = "現有食材暫無可用的公開搜尋名稱。"
        return

    suggestions = []
    plan["trace"].append("依「" + "、".join(queries) + "」查公開食譜並核對缺料")
    try:
        async with asyncio.timeout(14):
            with trace_call("查詢公開食譜", {"食材": queries}) as entry:
                found = await asyncio.gather(*(search(query) for query in queries), return_exceptions=True)
                entry["result"] = {"有結果的查詢": sum(bool(result.get("results"))
                                                   for result in found if isinstance(result, dict))}
            results = [result for result in found if isinstance(result, dict)]
            if results:
                plan["discovery"] = next((result for result in results if result.get("results")), results[0])
            candidates = {}
            for result in results:
                if result.get("live") or result.get("cached"):
                    for summary in result.get("results", [])[:3]:
                        candidates.setdefault(summary["id"], summary)
            if candidates:
                with trace_call("讀取公開食譜明細", {"食譜編號": list(candidates)}) as entry:
                    full = await asyncio.gather(*(details(meal_id) for meal_id in candidates), return_exceptions=True)
                    entry["result"] = {"取得的明細": sum(isinstance(detail, dict) for detail in full)}
                for summary, detail in zip(candidates.values(), full):
                    if isinstance(detail, dict):
                        if suggestion := public_suggestion(summary, detail, stock, plan):
                            suggestions.append(suggestion)
    except TimeoutError:
        plan["public_search_note"] = "公開食譜暫時未完成查詢。"
        return
    suggestions.sort(key=lambda recipe: (recipe["missing_count"], recipe["check_count"], -len(recipe["stock_used"])))
    if suggestions:
        within_limit = [recipe for recipe in suggestions if not recipe["over_limit"]]
        plan["public_suggestions"] = (within_limit or suggestions[:2])[:3]
    elif any(result.get("live") or result.get("cached") for result in results):
        plan["public_search_note"] = "已查看公開食譜，目前沒有核對到符合這次採買條件的選項。"
    elif results and all(result.get("error_code") == "no_results" for result in results):
        plan["public_search_note"] = "依這些食材暫時沒有搜到公開食譜。"
    else:
        plan["public_search_note"] = "暫時無法取得可核對的公開食譜。"
