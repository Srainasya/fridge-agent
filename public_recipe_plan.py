"""Compare the displayed public recipe with inventory without changing stock."""
from __future__ import annotations

from collections import defaultdict
from decimal import Decimal
from fractions import Fraction
from functools import lru_cache
import json
import re

from kitchen import ALIASES, DATA, UNIT_MAP, KitchenError, amount, clean, public_amount, usable_lots


MEASURE_UNITS = {
    **UNIT_MAP,
    **dict.fromkeys(("gram", "grams"), ("g", 1)),
    **dict.fromkeys(("kilogram", "kilograms"), ("g", 1000)),
    **dict.fromkeys(("millilitre", "millilitres", "milliliter", "milliliters"), ("mL", 1)),
    **dict.fromkeys(("litre", "litres", "liter", "liters"), ("mL", 1000)),
    **dict.fromkeys(("pc", "pcs", "piece", "egg", "eggs", "颗"), ("顆", 1)),
}
FRACTIONS = str.maketrans({"½": " 1/2", "¼": " 1/4", "¾": " 3/4", "⅓": " 1/3", "⅔": " 2/3",
                          "⅛": " 1/8", "⅜": " 3/8", "⅝": " 5/8", "⅞": " 7/8", "⁄": "/"})
MEASURE = re.compile(r"(\d+\s+\d+/\d+|\d+/\d+|\d+(?:\.\d+)?)\s*([a-z\u3400-\u9fff]+)")
OPTIONAL = re.compile(r"\b(?:optional|garnish)\b|裝飾用|可省略", re.IGNORECASE)


@lru_cache(maxsize=1)
def translations() -> dict:
    data = json.loads((DATA / "recipe_zh.json").read_text(encoding="utf-8"))
    return {clean(name).casefold(): label for name, label in data["ingredients"].items()}


def stock_name(original: str) -> str:
    name = clean(original).casefold()
    translated = clean(translations().get(name) or name).casefold()
    return ALIASES.get(name, ALIASES.get(translated, translated)).casefold()


def comparable_measure(measure: str) -> tuple[int, str] | None:
    parsed = MEASURE.fullmatch(clean(measure.translate(FRACTIONS)).casefold())
    if not parsed:
        return None
    value, unit = parsed.groups()
    if unit not in MEASURE_UNITS:
        return None
    normalized, multiple = MEASURE_UNITS[unit]
    try:
        quantity = sum((Fraction(part) for part in value.split()), Fraction())
        return amount(Decimal(quantity.numerator) / quantity.denominator, multiple), normalized
    except (ZeroDivisionError, ValueError):
        return None


def plan_public_recipe(recipe: object, lots: list[dict], today: str) -> dict:
    if not isinstance(recipe, dict) or not re.fullmatch(r"[0-9]{1,10}", str(recipe.get("id", ""))):
        raise KitchenError("請重新開啟要試算的網路食譜。")
    name, ingredients = recipe.get("name"), recipe.get("ingredients")
    if not isinstance(name, str) or not name.strip() or len(name) > 180 or not isinstance(ingredients, list) or not 1 <= len(ingredients) <= 20:
        raise KitchenError("這道網路食譜的食材資料不足，請重新開啟後再試。")

    stock = defaultdict(lambda: defaultdict(int))
    for lot in usable_lots(lots, today):
        stock[stock_name(lot["name"])][lot["unit"]] += lot["quantity"]

    rows = []
    for item in ingredients:
        if not isinstance(item, dict):
            raise KitchenError("食譜的食材資料有誤。")
        original, measure = item.get("name"), item.get("measure", "")
        label, display = item.get("label", original), item.get("display_measure", measure)
        if (not isinstance(original, str) or not original.strip()
                or any(not isinstance(value, str) or len(value) > 180 for value in (original, measure, label, display))):
            raise KitchenError("食譜的食材或份量資料有誤。")

        row = {"name": label.strip() or original.strip(), "measure": display.strip() or measure.strip()}
        available = stock[stock_name(original)]
        measured = comparable_measure(measure)
        if OPTIONAL.search(measure) or OPTIONAL.search(original):
            row["status"] = "optional"
        elif measured is None:
            row["status"] = "check" if any(available.values()) else "missing"
            row["stock"] = [{"quantity": public_amount(qty), "unit": unit} for unit, qty in available.items() if qty]
        else:
            required, unit = measured
            take = min(required, available[unit])
            other_units = any(qty for kind, qty in available.items() if kind != unit)
            if take == required or not other_units:
                row.update(status="available" if take == required else "missing", unit=unit,
                           needed=public_amount(required), available=public_amount(take), missing=public_amount(required - take))
                available[unit] -= take
            else:
                row.update(status="check", stock=[{"quantity": public_amount(qty), "unit": kind}
                                                  for kind, qty in available.items() if qty])
                available[unit] -= take
        rows.append(row)

    return {"id": str(recipe["id"]), "name": name.strip(), "rows": rows}
