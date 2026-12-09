"""Pair measured recipes against one snapshot of the pantry."""
from datetime import date
from decimal import Decimal
from heapq import nsmallest

from kitchen import SCALE, SEASONINGS, match_recipe, public_amount

STAPLES = frozenset({"米", "白飯", "義大利麵", "麵條"})


def combine_amounts(main: dict, side: dict, field: str) -> list[dict]:
    totals = {}
    for row in [*main[field], *side[field]]:
        key = (row["name"], row["unit"])
        units = int(Decimal(str(row["quantity"])) * SCALE)
        totals[key] = totals.get(key, 0) + units
    return [{"name": name, "unit": unit, "quantity": public_amount(units)}
            for (name, unit), units in totals.items()]


def meal_candidates(recipes: list[dict], lots: list[dict], receipt_lots: set[int],
                    options: dict, today: date) -> list[dict]:
    excludes = set(options["excludes"])
    allowed = [recipe for recipe in recipes if not excludes.intersection(recipe["ingredients"])]
    mains = [recipe for recipe in allowed if STAPLES.intersection(recipe["ingredients"])]
    sides = [recipe for recipe in allowed if not STAPLES.intersection(recipe["ingredients"])]
    servings = options["servings"]
    focus = options["focus"]

    def pairs():
        for recipe in mains:
            main = match_recipe(recipe, lots, servings, today)
            reserved = {row["lot_id"]: row["units"] for row in main["allocated"]}
            remaining = [{**lot, "quantity": lot["quantity"] - reserved.get(lot["id"], 0)} for lot in lots]
            for recipe in sides:
                if focus and not any(row["name"] == focus for row in main["needed"]) and focus not in recipe["ingredients"]:
                    continue
                side = match_recipe(recipe, remaining, servings, today)
                used_batches = main["allocated"] + side["allocated"]
                if not any(row["name"] not in SEASONINGS for row in used_batches):
                    continue
                missing = combine_amounts(main, side, "missing")
                count = len({row["name"] for row in missing})
                new_names = sorted({row["name"] for row in used_batches
                                    if row["lot_id"] in receipt_lots and row["name"] not in SEASONINGS})
                urgent = sorted(set(main["urgent"]) | set(side["urgent"]))
                over_limit = count > options["max_buy"]
                # Respect the shopping budget first. Among feasible meals, prefer
                # ones using the receipt, then fewer purchases and expiring food.
                rank = (over_limit, count if over_limit else 0, -len(new_names), count, -len(urgent))
                yield rank, {"main": main, "side": side, "missing": missing, "missing_count": count,
                             "needed": combine_amounts(main, side, "needed"), "receipt_used": new_names,
                             "urgent": urgent, "over_limit": over_limit}

    ranked = nsmallest(4, pairs(), key=lambda entry: (entry[0], entry[1]["main"]["minutes"] + entry[1]["side"]["minutes"]))
    return [meal for rank, meal in ranked if rank == ranked[0][0]]
