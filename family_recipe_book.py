"""Validate and append a family recipe to the project JSON catalogue."""
from __future__ import annotations

from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import re
import sqlite3
from tempfile import NamedTemporaryFile
from textwrap import indent

import kitchen
from kitchen import KitchenError, clean, normalize_row, public_amount
from simple_meals import SIMPLE_RECIPES


def new_recipe(request: dict, action_id: str) -> dict:
    name, note = request.get("name"), request.get("family_note", "")
    rows, steps = request.get("ingredients"), request.get("steps")
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 60 or re.search(r"[\x00-\x1f\x7f]", name):
        raise KitchenError("請填寫 1 到 60 字的食譜名稱。")
    if not isinstance(note, str) or len(note.strip()) > 300:
        raise KitchenError("家庭筆記最多 300 字。")
    if not isinstance(rows, list) or not 1 <= len(rows) <= 25:
        raise KitchenError("請填寫 1 到 25 項食材。")
    if (not isinstance(steps, list) or not 1 <= len(steps) <= 30
            or any(not isinstance(step, str) or not 1 <= len(step.strip()) <= 1500 for step in steps)):
        raise KitchenError("請填寫 1 到 30 個做法步驟，每步最多 1500 字。")

    servings, minutes = request.get("servings"), request.get("minutes")
    if type(servings) is not int or not 1 <= servings <= 99:
        raise KitchenError("原食譜份數請填 1 到 99 的整數。")
    if type(minutes) is not int or not 1 <= minutes <= 9999:
        raise KitchenError("烹調時間請填 1 到 9999 分鐘的整數。")

    ingredients, units = {}, {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("name"), str):
            raise KitchenError("請填寫每一列的食材名稱、數量和單位。")
        item = normalize_row({key: row.get(key) for key in ("name", "quantity", "unit")})
        label = item["name"]
        if label in ingredients:
            raise KitchenError(f"「{label}」重複了，請把用量加總成一列。")
        ingredients[label] = public_amount(item["units"])
        units[label] = item["unit"]
    return {"id": "family-user-" + action_id.casefold(), "name": name.strip(), "source": "我家的私房菜",
            "family_note": note.strip(), "servings": servings, "minutes": minutes,
            "ingredients": ingredients, "units": units, "steps": [step.strip() for step in steps]}


@contextmanager
def locked_file(path: Path):
    # A small file-based SQLite lock serializes JSON saves across browser
    # requests and local app processes, independent of the selected pantry DB.
    try:
        with closing(sqlite3.connect(path.with_suffix(".lock.sqlite3"), timeout=5)) as lock, lock:
            lock.execute("BEGIN IMMEDIATE")
            yield
    except sqlite3.Error as error:
        raise KitchenError("家庭食譜本暫時無法儲存，請稍後再試。") from error


def save_family_recipe(request: dict, action_id: str) -> dict:
    recipe = new_recipe(request, action_id)
    path = kitchen.RECIPE_FILE
    with locked_file(path):
        original = path.read_text(encoding="utf-8").rstrip()
        recipes = json.loads(original)
        if not isinstance(recipes, list) or any(not isinstance(row, dict) for row in recipes):
            raise KitchenError("家庭食譜本的 JSON 格式有誤，請先檢查檔案內容。")
        for existing in recipes:
            if existing["id"] == recipe["id"]:
                if existing == recipe:
                    return {"recipe": existing, "recipes": recipes}
                raise KitchenError("這次送出已儲存過食譜。請重新開啟新增表單。")
        if any(clean(row["name"]).casefold() == clean(recipe["name"]).casefold()
               for row in [*recipes, *SIMPLE_RECIPES]):
            raise KitchenError("已有同名食譜，請為這道菜換個名稱。")

        # Keep the existing JSON text in place and append just the new object.
        addition = indent(json.dumps(recipe, ensure_ascii=False, indent=2), "  ")
        updated = original[:-1].rstrip() + (",\n" if recipes else "\n") + addition + "\n]\n"
        temporary = None
        try:
            with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                    prefix=".recipes-", suffix=".tmp", delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(updated)
                stream.flush()
                os.fsync(stream.fileno())
            temporary.replace(path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        return {"recipe": recipe, "recipes": [*recipes, recipe]}
