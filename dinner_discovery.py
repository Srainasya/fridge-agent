"""Find public alternatives for the ingredients in a dinner stock snapshot."""
from __future__ import annotations

import asyncio
import re
from collections import Counter

import recipe_api
from execution_trace import trace_call
from kitchen import ALIASES, SEASONINGS, KitchenError, usable_lots
from public_recipe_plan import plan_public_recipe, stock_name, translations
from recipe_translation import translate_public_suggestions

INITIAL_SEARCH_TIMEOUT = 14
MORE_SEARCH_TIMEOUT = 70
MORE_DETAIL_TIMEOUT = 20
MORE_BATCH_SIZE = 3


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
        key = term or (name if options.get("recipe_source") == "public" or options.get("focus") else None)
        if key and key not in terms:
            queries.append(name)
            terms.add(key)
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
        term = str(plan.get("discovery", {}).get("search_term", "")).replace("_", " ").casefold().strip()
        if not term or not any(re.search(r"(?<!\w)" + re.escape(term) + r"(?!\w)", item["name"].casefold()) for item in ingredients):
            return None
    try:
        report = plan_public_recipe({"id": summary["id"], "name": detail["name"], "ingredients": ingredients}, lots, plan["today"])
    except KitchenError:
        return None

    for item, row in zip(ingredients, report["rows"]):
        row["original_name"] = item["name"]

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
    if not used and not options["focus"]:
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
    more = plan["options"].get("more_recipes", False)
    seen = set(plan["options"].get("recommended_ids", [])) if more else set()
    incomplete = False
    results = []
    plan["trace"].append("依「" + "、".join(queries) + "」查公開食譜並核對缺料")
    try:
        async with asyncio.timeout(MORE_SEARCH_TIMEOUT if more else INITIAL_SEARCH_TIMEOUT):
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
                    summaries = result.get("results", [])
                    if more:
                        summaries = [*summaries, *result.get("additional_results", [])]
                        if result.get("total", len(summaries)) > len(summaries):
                            incomplete = True
                    else:
                        summaries = summaries[:3]
                    for summary in summaries:
                        if "public:" + str(summary["id"]) not in seen:
                            candidates.setdefault(summary["id"], (summary, result))
                elif more and result.get("error_code") != "no_results":
                    incomplete = True
            if more and len(results) != len(found):
                incomplete = True
            ids = list(candidates)
            # Continuation has its own budget, since it examines more than the
            # first three summaries. Keep each completed lookup even if another
            # lookup is slow or the overall deadline is reached.
            batch_size = MORE_BATCH_SIZE if more else 6

            async def checked_detail(meal_id):
                try:
                    if more:
                        async with asyncio.timeout(MORE_DETAIL_TIMEOUT):
                            detail = await details(meal_id)
                    else:
                        detail = await details(meal_id)
                    return meal_id, detail
                except Exception as error:
                    return meal_id, error

            for start in range(0, len(ids), batch_size):
                batch = ids[start:start + batch_size]
                with trace_call("讀取公開食譜明細", {"食譜編號": batch}) as entry:
                    tasks = [asyncio.create_task(checked_detail(meal_id)) for meal_id in batch]
                    completed = 0
                    try:
                        for task in asyncio.as_completed(tasks):
                            meal_id, detail = await task
                            summary, result = candidates[meal_id]
                            if isinstance(detail, dict) and (detail.get("live") or detail.get("cached")):
                                completed += 1
                                candidate_plan = {**plan, "discovery": result} if more else plan
                                if suggestion := public_suggestion(summary, detail, stock, candidate_plan):
                                    if not more or not suggestion["over_limit"]:
                                        suggestions.append(suggestion)
                            elif more:
                                incomplete = True
                    finally:
                        for task in tasks:
                            if not task.done():
                                task.cancel()
                        await asyncio.gather(*tasks, return_exceptions=True)
                        entry["result"] = {"取得的明細": completed}
                if more and len(suggestions) >= 3:
                    break
    except TimeoutError:
        if not more:
            plan["public_search_note"] = "公開食譜暫時未完成查詢。"
            return
        incomplete = True
    suggestions.sort(key=lambda recipe: (recipe["missing_count"], recipe["check_count"], -len(recipe["stock_used"]), list(candidates).index(recipe["id"])))
    if suggestions:
        within_limit = [recipe for recipe in suggestions if not recipe["over_limit"]]
        plan["public_suggestions"] = (within_limit or suggestions[:2])[:3]
        await translate_public_suggestions(plan["public_suggestions"])
        if more and incomplete:
            plan["public_search_note"] = "已列出目前核對完成的其他料理；部分食譜明細尚未取得，可再問一次繼續搜尋。"
    elif more and incomplete:
        plan["public_search_note"] = "目前尚未找到其他符合原條件的公開食譜；部分搜尋結果或明細尚未完整取得，可稍後重試。"
    elif more and any(result.get("live") or result.get("cached") for result in results):
        plan["public_search_note"] = "目前取得的公開食譜中，沒有其他符合原條件且尚未推薦的料理。"
    elif any(result.get("live") or result.get("cached") for result in results):
        plan["public_search_note"] = "已查看公開食譜，目前沒有核對到符合這次採買條件的選項。"
    elif results and all(result.get("error_code") == "no_results" for result in results):
        plan["public_search_note"] = "依這些食材暫時沒有搜到公開食譜。"
    else:
        plan["public_search_note"] = "暫時無法取得可核對的公開食譜。"
