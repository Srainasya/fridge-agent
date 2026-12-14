"""TheMealDB public recipes. Only the selected ingredient leaves the app."""
from __future__ import annotations

import json
import os
import re
import logging
import asyncio
from copy import deepcopy
from collections import OrderedDict
from datetime import datetime, timezone
from time import sleep
from threading import Lock
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from ssl import SSLError
from concurrent.futures import ThreadPoolExecutor

from kitchen import INGREDIENTS, KitchenError, family_recipes, ingredient
from public_recipe_plan import translations
from simple_meals import SIMPLE_RECIPES
import recipe_cache

API = "https://www.themealdb.com/api/json/v1"
NAME = "TheMealDB"
PROVIDERS = {
    "themealdb": {"name": NAME, "signup_url": "https://www.themealdb.com/api.php"},
}

# Keep public API vocabulary separate from household ingredient names. Local
# family recipes belong in the dinner planner and never become API results.
SEARCH_TERMS = {
    "牛肉": "beef", "牛絞肉": "beef", "牛排": "beef", "beef": "beef",
    "雞肉": "chicken", "雞腿肉": "chicken", "chicken": "chicken",
    "魚肉": "fish", "魚": "fish", "fish": "fish",
    "鮭魚": "salmon", "salmon": "salmon",
    "馬鈴薯": "potatoes", "洋芋": "potatoes", "potato": "potatoes",
    "洋蔥": "onions", "onion": "onions",
    "菠菜": "spinach", "spinach": "spinach",
    "蘑菇": "mushrooms", "香菇": "mushrooms", "菇類": "mushrooms",
    "mushroom": "mushrooms", "花椰菜": "broccoli", "青花菜": "broccoli",
    "茄子": "aubergine", "小黃瓜": "cucumber", "地瓜": "sweet_potatoes",
    "香腸": "sausage", "sausage": "sausage",
}


class PublicRecipeConnectionError(KitchenError):
    """A temporary upstream failure that the public browser client may retry."""

    def __init__(self, message: str, meal_id: str):
        super().__init__(message)
        self.browser_fallback = {"meal_id": meal_id, "key": "1"}


def fetch(path: str, **params: str) -> dict:
    key = os.getenv("THEMEALDB_KEY", "1")
    if not re.fullmatch(r"[0-9A-Za-z_-]{1,80}", key):
        raise KitchenError("TheMealDB 金鑰格式有誤。")
    request = Request(f"{API}/{key}/{path}.php?{urlencode(params)}",
                      headers={"Accept": "application/json", "User-Agent": "FridgeAgent-ClassDemo/1.0"})
    # Retry a transient read failure once. Permission and certificate errors
    # are never bypassed or retried with a different transport.
    for attempt in range(2):
        try:
            with urlopen(request, timeout=10) as response:
                raw = response.read(600_001)
            break
        except HTTPError as error:
            if attempt == 0 and error.code in (500, 502, 503, 504):
                error.close()
                sleep(0.25)
                continue
            error.close()
            raise
        except (URLError, TimeoutError, ConnectionError) as error:
            reason = getattr(error, "reason", error)
            permanent = isinstance(reason, (PermissionError, SSLError)) or (
                getattr(reason, "winerror", None) == 10013 or getattr(reason, "errno", None) == 10013)
            if attempt == 0 and not permanent:
                sleep(0.25)
                continue
            raise
    if len(raw) > 600_000:
        raise ValueError("Recipe response too large")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("Unexpected recipe API result")
    return data


def _fallback(selected: str, message: str, *, provider: str = "themealdb", code: str = "no_results",
              browser_retry: bool = False) -> dict:
    # The private planner still works offline. Repeating its names and methods
    # here would make a failed public request look like a successful discovery.
    result = {"query": selected, "source": PROVIDERS[provider]["name"], "provider": provider,
            "live": False, "matches_query": False, "error_code": code,
            "results": [],
            "search_links": [{"name": "搜尋公開食譜",
                              "url": "https://www.google.com/search?" + urlencode({"q": selected + " 食譜"})}],
            "message": message + " 上方「我家的私房菜」仍可依庫存規劃，也可以更換食材後再查公開食譜。"}
    if browser_retry and os.getenv("THEMEALDB_KEY", "1") == "1":
        if term := search_term(selected):
            result["browser_fallback"] = {"search_term": term, "key": "1"}
    return result


def search_term(selected: str) -> str | None:
    selected = ingredient(selected)
    term = INGREDIENTS.get(selected, {}).get("api") or SEARCH_TERMS.get(selected.casefold())
    if term:
        return term
    return next((name.replace(" ", "_") for name, label in translations().items()
                 if label.casefold() == selected.casefold() and re.fullmatch(r"[a-z][a-z -]{1,50}", name)), None)



def _search_themealdb(selected: str) -> dict:
    selected = ingredient(selected)
    term = search_term(selected)

    if not term:
        if os.getenv("PANTRY_LLM", "demo").strip().lower() in {"azure", "ollama"}:
            from recipe_translation import translate_search_term

            try:
                with ThreadPoolExecutor(max_workers=1) as executor:
                    term = executor.submit(lambda: asyncio.run(translate_search_term(selected))).result()
            except Exception as error:
                logging.getLogger(__name__).warning("Recipe search translation failed: %s", type(error).__name__)
                return _fallback(selected, "暫時無法向服務確認這項食材。", code="translation_failed")
        term = "_".join(term.lower().split()) if term else ""
        if not re.fullmatch(r"[a-z][a-z_-]{0,79}", term):
            return _fallback(selected, f"目前無法辨識食材「{selected}」。", code="unsupported_query")

    try:
        response = fetch("filter", i=term)
        if "meals" not in response:
            return _fallback(selected, "TheMealDB 回傳格式不完整，請稍後重試。", code="invalid_response")
        raw = response["meals"]
        search_mode = "ingredient"
        if raw is None or raw == []:
            response = fetch("search", s=term.replace("_", " "))
            if "meals" not in response:
                return _fallback(selected, "TheMealDB 回傳格式不完整，請稍後重試。", code="invalid_response")
            raw = response["meals"]
            search_mode = "recipe_name"
        if raw is None or raw == []:
            return _fallback(selected, "TheMealDB 已連線，但這項食材目前沒有公開搜尋結果。")
        if not isinstance(raw, list):
            return _fallback(selected, "TheMealDB 回傳格式不正確，請稍後重試。", code="invalid_response")
        summaries = []
        seen = set()
        private_names = {recipe["name"].strip().casefold() for recipe in [*family_recipes(), *SIMPLE_RECIPES]}
        for row in raw:
            if not isinstance(row, dict):
                continue
            meal_id = str(row.get("idMeal", ""))
            name = row.get("strMeal")
            if not re.fullmatch(r"[0-9]{1,10}", meal_id) or not isinstance(name, str) or not name.strip():
                continue
            if name.strip().casefold() in private_names:
                continue
            if meal_id in seen:
                continue
            seen.add(meal_id)
            summaries.append({"id": meal_id, "name": name.strip()[:120],
                              "url": f"https://www.themealdb.com/meal/{meal_id}",
                              "source": NAME})
        if not summaries:
            return _fallback(selected, "TheMealDB 回傳資料缺少有效的食譜名稱或編號，請稍後重試。", code="invalid_response")
        return {"query": selected, "source": NAME, "provider": "themealdb", "live": True,
                "cached": False,
                "search_term": term.replace("_", " "), "total": len(raw),
                "search_mode": search_mode,
                "message": "依菜名補充搜尋，請在食譜中核對實際食材。" if search_mode == "recipe_name" else "",
                "matches_query": True, "results": summaries[:12], "additional_results": summaries[12:],
                "retrieved": datetime.now().astimezone().isoformat(timespec="minutes")}
    except HTTPError as error:
        code = "auth" if error.code in (401, 403) else "quota" if error.code in (402, 429) else "service"
        message = "TheMealDB 驗證或存取被拒絕。" if code == "auth" else "TheMealDB 暫時無法服務，請稍後重試。"
        return _fallback(selected, message, code=code, browser_retry=error.code in (500, 502, 503, 504))
    except (URLError, TimeoutError, PermissionError, ConnectionError, SSLError) as error:
        reason = getattr(error, "reason", error)
        logging.getLogger(__name__).warning(
            "TheMealDB connection failed: %s errno=%s winerror=%s verify_code=%s",
            type(reason).__name__, getattr(reason, "errno", None),
            getattr(reason, "winerror", None), getattr(reason, "verify_code", None))
        blocked = isinstance(reason, PermissionError) or getattr(reason, "winerror", None) == 10013 or getattr(reason, "errno", None) == 10013
        code = ("network_blocked" if blocked else "certificate" if isinstance(reason, SSLError)
                else "timeout" if isinstance(reason, TimeoutError) else "network")
        message = "目前環境阻擋對外食譜連線，這不是食材沒有食譜。" if blocked else "TheMealDB 連線逾時或失敗，尚未取得搜尋結果；這不是食材沒有食譜。"
        return _fallback(selected, message, code=code, browser_retry=code in {"network", "timeout"})
    except (OSError, ValueError, AttributeError, TypeError, KitchenError):
        return _fallback(selected, "這次未能取得 TheMealDB 的有效回應，暫時沒有公開食譜結果。", code="service")


def provider_configured(provider: str) -> bool:
    """The educational endpoint needs no personal account credentials."""
    return provider in PROVIDERS


def active_provider(override: str | None = None) -> str:
    selected = (override or os.getenv("PANTRY_RECIPE_PROVIDER", "themealdb")).strip().lower()
    if selected not in {"themealdb", "auto"}:
        raise KitchenError("目前只使用 TheMealDB，請重新整理頁面後再查詢。")
    return "themealdb"


def provider_status() -> dict:
    selected = "themealdb"
    return {"selected_provider": selected, "active_provider": active_provider(selected),
            "providers": [{"id": key, **value, "configured": provider_configured(key)}
                          for key, value in PROVIDERS.items()]}


def search(selected: str, provider: str | None = None) -> dict:
    selected = ingredient(selected)
    active_provider(provider)
    return _search_themealdb(selected)


_CACHE = OrderedDict()
_CACHE_LOCK = Lock()
SEARCH_FRESH = 6 * 60 * 60
DETAIL_FRESH = 24 * 60 * 60


def _retrieved() -> str:
    return datetime.fromtimestamp(recipe_cache.now(), tz=timezone.utc).isoformat(timespec="seconds")


def _live_result(result: dict) -> dict:
    result = deepcopy(result)
    result["cached"] = False
    if result.get("live"):
        result.setdefault("retrieved", _retrieved())
    return result


def _cached_result(entry: dict, status: str, selected: str | None = None) -> dict:
    result = deepcopy(entry["payload"])
    result.update({"live": False, "cached": True, "cache_status": status})
    if selected is not None:
        result["query"] = selected
    note = ("使用上次成功取得的 TheMealDB 食譜資料（快取）。" if status == "fresh" else
            "目前無法取得新的 TheMealDB 資料，離線使用上次成功的食譜結果；請留意原取得時間。")
    result["message"] = note + (" " + result["message"] if result.get("message") else "")
    return result


def _memory_key(kind: str, params: dict):
    try:
        return str(recipe_cache.cache_path()), kind, recipe_cache.cache_key(kind, params)
    except (OSError, ValueError, TypeError):
        return None


def _read_cache(kind: str, params: dict) -> dict | None:
    key = _memory_key(kind, params)
    if key is not None:
        with _CACHE_LOCK:
            entry = _CACHE.get(key)
            if entry and -300 <= recipe_cache.now() - entry["stored_at"] <= recipe_cache.MAX_STALE:
                _CACHE.move_to_end(key)
                return deepcopy(entry)
            _CACHE.pop(key, None)
    return recipe_cache.read(kind, params)


def _write_cache(kind: str, params: dict, payload: dict) -> None:
    if not recipe_cache._successful(kind, payload):
        return
    stamp = recipe_cache.now()
    # Disk failure is independent of the online result and the in-memory cache.
    recipe_cache.write(kind, params, payload, at=stamp)
    key = _memory_key(kind, params)
    if key is not None:
        with _CACHE_LOCK:
            _CACHE[key] = {"stored_at": stamp, "payload": deepcopy(payload)}
            _CACHE.move_to_end(key)
            # Respect the same per-type limits in RAM as on disk.
            old_keys = [item for item in _CACHE if item[1] == kind]
            for old_key in old_keys[:-recipe_cache.LIMITS[kind]]:
                _CACHE.pop(old_key, None)


def cached_search(selected: str, provider: str | None = None) -> dict:
    """Reuse true API successes for six hours, or offline for up to 30 days."""
    selected, chosen = ingredient(selected), active_provider(provider)
    term = INGREDIENTS.get(selected, {}).get("api") or SEARCH_TERMS.get(selected.casefold())
    params = {"ingredient": term} if term else None
    entry = _read_cache("search", params) if params else None
    # Refresh older truncated search caches so dinner continuation can reach
    # the remaining recipes without changing the normal twelve-card display.
    legacy_truncated = bool(entry and "additional_results" not in entry["payload"]
                            and entry["payload"].get("total", 0) > len(entry["payload"].get("results", [])))
    if entry and not legacy_truncated and recipe_cache.now() - entry["stored_at"] <= SEARCH_FRESH:
        return _cached_result(entry, "fresh", selected)
    result = _live_result(search(selected, chosen))
    if result.get("live"):
        if params:
            _write_cache("search", params, result)
    elif entry:
        return _cached_result(entry, "stale", selected)
    return result


def lookup(meal_id: str) -> dict:
    if not re.fullmatch(r"\d{1,10}", str(meal_id)):
        raise KitchenError("請選擇外部食譜清單中的一道菜。")
    meal_id = str(int(str(meal_id)))
    params = {"id": meal_id}
    entry = _read_cache("detail", params)
    if entry and recipe_cache.now() - entry["stored_at"] <= DETAIL_FRESH:
        return _cached_result(entry, "fresh")
    try:
        result = _lookup_themealdb(meal_id)
    except KitchenError:
        if entry:
            return _cached_result(entry, "stale")
        raise
    result = _live_result(result)
    _write_cache("detail", params, result)
    return result


def _lookup_themealdb(meal_id: str) -> dict:
    try:
        rows = fetch("lookup", i=meal_id).get("meals")
    except (OSError, ValueError, AttributeError, TypeError, KitchenError) as error:
        reason = getattr(error, "reason", error)
        permanent = isinstance(reason, (PermissionError, SSLError)) or (
            getattr(reason, "winerror", None) == 10013 or getattr(reason, "errno", None) == 10013)
        retryable = isinstance(error, (URLError, TimeoutError, ConnectionError))
        if isinstance(error, HTTPError):
            retryable = error.code in (500, 502, 503, 504)
        if retryable and not permanent and os.getenv("THEMEALDB_KEY", "1") == "1":
            raise PublicRecipeConnectionError("正在改由瀏覽器取得同一道 TheMealDB 公開食譜。", meal_id) from None
        raise KitchenError("暫時無法取得外部食譜詳細資料。") from None
    if not isinstance(rows, list) or not rows or not isinstance(rows[0], dict):
        raise KitchenError("這道外部食譜目前沒有資料。")
    meal = rows[0]
    if not isinstance(meal.get("strMeal"), str) or not meal["strMeal"].strip():
        raise KitchenError("這道外部食譜目前沒有可用的名稱與做法資料。")
    items = [{"name": str(meal.get(f"strIngredient{i}") or "").strip()[:90],
              "measure": str(meal.get(f"strMeasure{i}") or "").strip()[:75]} for i in range(1, 21)]
    instructions = str(meal.get("strInstructions") or "").strip()[:20_000]
    source_url = str(meal.get("strSource") or "").strip()
    if not re.match(r"^https?://[^\s]+$", source_url):
        source_url = ""
    return {"name": str(meal.get("strMeal", ""))[:120], "source": NAME, "provider": "themealdb", "live": True,
            "url": f"https://www.themealdb.com/meal/{meal_id}",
            "source_url": source_url, "instructions": instructions,
            "steps": [line.strip() for line in re.split(r"[\r\n]+", instructions) if line.strip()],
            "ingredients": [item for item in items if item["name"]]}
