"""Inventory, recipe matching, and confirmed kitchen transactions."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import sqlite3
import unicodedata
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from uuid import uuid4

from simple_meals import SIMPLE_RECIPES

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
RECIPE_FILE = DATA / "recipes.json"
INGREDIENTS = json.loads((DATA / "ingredients.json").read_text(encoding="utf-8"))
LOCATIONS = ("冷藏", "冷凍", "常溫")
SCALE = 1000
STAPLE_DEFAULTS = (
    {"name": "白飯", "quantity": 500 * SCALE, "unit": "g"},
    {"name": "雞蛋", "quantity": 6 * SCALE, "unit": "顆"},
    {"name": "食用油", "quantity": 500 * SCALE, "unit": "mL"},
)
TAIPEI = timezone(timedelta(hours=8), "Asia/Taipei")
SEASONINGS = frozenset({"醬油", "食用油", "青蔥", "蒜頭", "鹽", "胡椒", "糖"})


class KitchenError(ValueError):
    """An action that the user can correct."""


def family_recipes() -> list[dict]:
    return json.loads(RECIPE_FILE.read_text(encoding="utf-8"))


# Keep the original import available to callers that need a startup snapshot.
RECIPES = family_recipes()


def recipe_units(recipe: dict) -> dict:
    units = recipe.get("units", {})
    return {name: units.get(name) or INGREDIENTS[name]["unit"] for name in recipe["ingredients"]}


def clean(value: object) -> str:
    return unicodedata.normalize("NFKC", str(value or "")).strip()


ALIASES = {
    clean(alias).casefold(): name
    for name, item in INGREDIENTS.items()
    for alias in [name, *item["aliases"]]
}
UNIT_MAP = {
    "g": ("g", 1), "公克": ("g", 1), "克": ("g", 1),
    "kg": ("g", 1000), "公斤": ("g", 1000),
    "ml": ("mL", 1), "毫升": ("mL", 1),
    "l": ("mL", 1000), "公升": ("mL", 1000),
    "顆": ("顆", 1), "個": ("顆", 1), "pieces": ("顆", 1),
}


def amount(value: object, multiple: int = 1) -> int:
    try:
        number = Decimal(str(value)) * multiple
        if number.is_finite() and 0.001 <= number <= 100_000:
            return int((number * SCALE).quantize(Decimal(1), rounding=ROUND_HALF_UP))
    except (InvalidOperation, ValueError, OverflowError):
        pass
    raise KitchenError("數量需要是大於零且可換算的數字。")


def public_amount(number: int) -> int | float:
    return number // SCALE if number % SCALE == 0 else number / SCALE


def display_amount(number: int, unit: str) -> str:
    return f"{public_amount(number):g} {unit}"


def ingredient(value: object) -> str:
    name = clean(value)
    if not name or len(name) > 35 or re.search(r"[\x00-\x1f\x7f<>]", name):
        raise KitchenError("請填寫 1–35 字的正常食材名稱。")
    return ALIASES.get(name.casefold(), name)


def normalize_row(raw: dict) -> dict:
    if not isinstance(raw, dict):
        raise KitchenError("每列需要提供食材、數量與單位。")
    name = ingredient(raw.get("name"))
    entry = UNIT_MAP.get(clean(raw.get("unit")).casefold())
    if not entry:
        raise KitchenError(f"{name}：請確認包裝數量，再填 g、kg、mL、L 或顆。")
    unit, multiplier = entry
    expected_unit = INGREDIENTS.get(name, {}).get("unit")
    if expected_unit and expected_unit != unit:
        raise KitchenError(f"{name}：請填寫可換算成 {expected_unit} 的數量。")
    expires = clean(raw.get("expiry"))
    if expires:
        try:
            expires = date.fromisoformat(expires).isoformat()
        except ValueError as error:
            raise KitchenError(f"{name}：日期格式為 YYYY-MM-DD。") from error
    location = clean(raw.get("location")) or "冷藏"
    if location not in LOCATIONS:
        raise KitchenError("存放位置請選擇冷藏、冷凍或常溫。")
    return {"name": name, "units": amount(raw.get("quantity"), multiplier),
            "unit": unit, "expiry": expires or None, "location": location}


CSV_NAMES = {
    "食材": "name", "數量": "quantity", "單位": "unit",
    "有效日期": "expiry", "位置": "location",
}


def rows_from_csv(data: bytes) -> list[dict]:
    if not data or len(data) > 262_144:
        raise KitchenError("請提供 256 KB 以內的食材 CSV。")
    try:
        reader = csv.DictReader(io.StringIO(data.decode("utf-8-sig")))
        raw_rows = [
            {CSV_NAMES.get(clean(k), clean(k).lower()): clean(v) for k, v in raw.items() if k}
            for raw in reader if any(raw.values())
        ]
    except (UnicodeError, csv.Error) as error:
        raise KitchenError("請使用 UTF-8 CSV，包含食材、數量、單位欄。") from error
    if not 1 <= len(raw_rows) <= 25:
        raise KitchenError("每次可匯入 1–25 筆食材。")
    for row in raw_rows:
        if not {"name", "quantity", "unit"} <= row.keys():
            raise KitchenError("CSV 欄位要包含食材、數量、單位。")
        normalize_row(row)
    return raw_rows


def receipt_hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def demo_receipt() -> dict:
    blob = (DATA / "demo_receipt.csv").read_bytes()
    return {"rows": rows_from_csv(blob), "fingerprint": receipt_hash(blob),
            "source": "示範收據", "preview_id": uuid4().hex}


def today_local() -> date:
    return datetime.now(TAIPEI).date()


SCHEMA = """
CREATE TABLE IF NOT EXISTS lots(
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    quantity INTEGER NOT NULL CHECK(quantity >= 0),
    unit TEXT NOT NULL,
    expiry TEXT,
    location TEXT NOT NULL,
    source TEXT NOT NULL,
    archived INTEGER NOT NULL DEFAULT 0 CHECK(archived IN (0, 1)),
    revision INTEGER NOT NULL DEFAULT 0 CHECK(revision >= 0)
);
CREATE TABLE IF NOT EXISTS journal(
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    detail TEXT NOT NULL,
    fingerprint TEXT UNIQUE,
    time TEXT NOT NULL,
    undone INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS used_lots(
    event TEXT NOT NULL REFERENCES journal(id),
    lot INTEGER NOT NULL REFERENCES lots(id),
    quantity INTEGER NOT NULL CHECK(quantity > 0),
    PRIMARY KEY(event, lot)
);
CREATE TABLE IF NOT EXISTS kitchen_meta(
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def db_path() -> Path:
    return Path(os.environ.get("PANTRY_DB", ROOT / "instance" / "kitchen.sqlite3")).resolve()


def timestamp() -> str:
    return datetime.now(TAIPEI).isoformat(timespec="seconds")


class Kitchen:
    def __init__(self, database: Path | str | None = None):
        self.path = Path(database or db_path())
        self.path.parent.mkdir(parents=True, exist_ok=True)

    @contextmanager
    def connect(self, write: bool = False):
        connection = sqlite3.connect(self.path, timeout=7)
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield connection
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

    def setup(self, *, seed: bool = False, today: date | None = None) -> None:
        connection = sqlite3.connect(self.path, timeout=7)
        try:
            connection.executescript(SCHEMA)
            # Existing households keep their inventory and journal. Only add the
            # fields needed for reversible removal and stale-page protection.
            connection.execute("BEGIN IMMEDIATE")
            columns = {row[1] for row in connection.execute("PRAGMA table_info(lots)")}
            if "archived" not in columns:
                connection.execute("ALTER TABLE lots ADD COLUMN archived INTEGER NOT NULL DEFAULT 0")
            if "revision" not in columns:
                connection.execute("ALTER TABLE lots ADD COLUMN revision INTEGER NOT NULL DEFAULT 0")
            connection.commit()
        finally:
            connection.close()
        if seed:
            today = today or today_local()
            with self.connect(write=True) as conn:
                if conn.execute("SELECT 1 FROM kitchen_meta WHERE key='seeded'").fetchone():
                    return
                initial = [
                    ("豆腐", 120, 1, "冷藏"), ("豆腐", 200, -1, "冷藏"),
                    ("雞蛋", 3, 6, "冷藏"), ("青蔥", 30, 2, "冷藏"),
                    ("紅蘿蔔", 150, 6, "冷藏"), ("白飯", 360, 1, "冷藏"),
                    ("雞胸肉", 180, 9, "冷凍"), ("醬油", 60, None, "常溫"),
                    ("食用油", 62, None, "常溫"),
                ]
                conn.executemany(
                    "INSERT INTO lots(name,quantity,unit,expiry,location,source) VALUES(?,?,?,?,?,?)",
                    [(name, qty * SCALE, INGREDIENTS[name]["unit"],
                      (today + timedelta(days=offset)).isoformat() if offset is not None else None,
                      location, "示範庫存") for name, qty, offset, location in initial],
                )
                conn.execute("INSERT INTO kitchen_meta VALUES('seeded','1')")

    @staticmethod
    def _lots(connection: sqlite3.Connection) -> list[dict]:
        return [dict(row) for row in connection.execute(
            "SELECT * FROM lots WHERE quantity > 0 AND archived=0 "
            "ORDER BY expiry IS NULL, expiry, name, id"
        )]

    @staticmethod
    def _public_lot(row: dict) -> dict:
        return {**dict(row), "quantity": public_amount(row["quantity"])}

    @staticmethod
    def _lot_for_change(connection, lot_id, expected_revision=None):
        try:
            lot_id = int(str(lot_id))
            revision = int(str(expected_revision)) if expected_revision is not None else None
            if lot_id < 1 or (revision is not None and revision < 0):
                raise ValueError
        except (ValueError, TypeError) as error:
            raise KitchenError("請從最新的庫存清單選擇食材。") from error
        row = connection.execute("SELECT * FROM lots WHERE id=?", (lot_id,)).fetchone()
        if row is None or row["archived"] or row["quantity"] <= 0:
            raise KitchenError("這筆庫存已移除或用完，請重新整理清單。")
        if revision is not None and row["revision"] != revision:
            raise KitchenError("這筆庫存剛剛有變動，請重新整理後再修改。")
        return dict(row)

    def state(self, today: date | None = None) -> dict:
        today = today or today_local()
        with self.connect() as conn:
            lots = self._lots(conn)
            history = [dict(row) for row in conn.execute(
                "SELECT id,kind,detail,time,undone FROM journal ORDER BY rowid DESC LIMIT 12"
            )]
            excludes = conn.execute("SELECT value FROM kitchen_meta WHERE key='excludes'").fetchone()
            staples = conn.execute("SELECT value FROM kitchen_meta WHERE key='staples'").fetchone()
        saved_staples = {item["name"]: item for item in json.loads(staples["value"])} if staples else {}
        configured_staples = [
            {**default, "quantity": saved_staples.get(default["name"], {}).get("quantity", default["quantity"])}
            for default in STAPLE_DEFAULTS
        ]
        stocked = {}
        for lot in lots:
            if not lot["expiry"] or lot["expiry"] >= today.isoformat():
                key = (lot["name"], lot["unit"])
                stocked[key] = stocked.get(key, 0) + lot["quantity"]
        staple_status = []
        for staple in configured_staples:
            quantity = staple["quantity"]
            in_stock = stocked.get((staple["name"], staple["unit"]), 0)
            staple_status.append({
                "name": staple["name"], "quantity": public_amount(quantity), "unit": staple["unit"],
                "stock_quantity": public_amount(in_stock), "needed": public_amount(max(0, quantity - in_stock)),
            })
        return {
            "today": today.isoformat(),
            "lots": [{**lot, "quantity": public_amount(lot["quantity"]),
                      "days": (date.fromisoformat(lot["expiry"]) - today).days if lot["expiry"] else None}
                     for lot in lots],
            "history": [{**entry, "detail": json.loads(entry["detail"])} for entry in history],
            "excludes": json.loads(excludes["value"]) if excludes else [],
            "staples": staple_status,
        }

    def snapshot(self) -> list[dict]:
        with self.connect() as conn:
            return self._lots(conn)

    @staticmethod
    def _save_event(connection, action_id: str, kind: str, detail: dict, fingerprint=None):
        connection.execute(
            "INSERT INTO journal(id,kind,detail,fingerprint,time) VALUES(?,?,?,?,?)",
            (action_id, kind, json.dumps(detail, ensure_ascii=False), fingerprint, timestamp()),
        )

    @staticmethod
    def _existing(connection, action_id: str, kind: str) -> dict | None:
        event = connection.execute("SELECT * FROM journal WHERE id=?", (action_id,)).fetchone()
        if not event:
            return None
        if event["kind"] != kind:
            raise KitchenError("此操作代碼已使用，請重新開啟操作。")
        if kind == "add" and event["undone"]:
            raise KitchenError("這筆匯入已撤銷，請重新匯入後再確認。")
        return {"id": action_id, "replayed": True, **json.loads(event["detail"])}

    @staticmethod
    def _has_later_stock_change(connection, lot_id: int, after: int, *, include_cooks: bool) -> bool:
        if connection.execute(
            "SELECT 1 FROM journal WHERE rowid>? AND undone=0 AND kind IN ('edit','delete') "
            "AND json_extract(detail, '$.lot_id')=? LIMIT 1", (after, lot_id),
        ).fetchone():
            return True
        return include_cooks and connection.execute(
            "SELECT 1 FROM journal JOIN used_lots ON used_lots.event=journal.id "
            "WHERE journal.rowid>? AND journal.undone=0 AND used_lots.lot=? LIMIT 1", (after, lot_id),
        ).fetchone() is not None

    def add(self, rows: list[dict], *, action_id: str, fingerprint: str | None = None) -> dict:
        if not isinstance(rows, list) or not 1 <= len(rows) <= 25:
            raise KitchenError("請確認至少一筆、最多 25 筆食材。")
        parsed = [normalize_row(row) for row in rows]
        if fingerprint and not re.fullmatch(r"[0-9a-f]{64}", fingerprint):
            raise KitchenError("匯入檔案的識別碼無效，請重新匯入。")
        with self.connect(write=True) as conn:
            if existing := self._existing(conn, action_id, "add"):
                return existing
            if fingerprint and conn.execute("SELECT 1 FROM journal WHERE fingerprint=?",
                                            (fingerprint,)).fetchone():
                raise KitchenError("這張收據或清單已入庫。請檢查最近的庫存紀錄。")
            lot_ids = []
            for row in parsed:
                cursor = conn.execute(
                    "INSERT INTO lots(name,quantity,unit,expiry,location,source) VALUES(?,?,?,?,?,?)",
                    (row["name"], row["units"], row["unit"], row["expiry"], row["location"],
                     "收據匯入" if fingerprint else "手動登記"),
                )
                lot_ids.append(cursor.lastrowid)
            detail = {"title": "入庫 " + "、".join(row["name"] for row in parsed),
                      "items": [{"name": row["name"], "quantity": public_amount(row["units"]),
                                 "unit": row["unit"]} for row in parsed]}
            if fingerprint:
                detail.update(can_undo_import=True, lot_ids=lot_ids)
            self._save_event(conn, action_id, "add", detail, fingerprint)
        return {"id": action_id, **detail}

    def undo_import(self, event_id: str, *, action_id: str) -> dict:
        with self.connect(write=True) as conn:
            if existing := self._existing(conn, action_id, "undo_import"):
                return existing
            event = conn.execute("SELECT rowid AS sequence, * FROM journal WHERE id=? AND kind='add'",
                                 (event_id,)).fetchone()
            if not event or event["undone"] or not event["fingerprint"]:
                raise KitchenError("這筆匯入已撤銷或不存在。")
            original = json.loads(event["detail"])
            lot_ids = original.get("lot_ids")
            if not original.get("can_undo_import") or not lot_ids:
                raise KitchenError("這筆舊匯入沒有對應批次，請個別調整庫存。")
            for lot_id in lot_ids:
                row = conn.execute("SELECT archived,quantity FROM lots WHERE id=?", (lot_id,)).fetchone()
                if (not row or row["archived"] or not row["quantity"] or self._has_later_stock_change(
                        conn, lot_id, event["sequence"], include_cooks=True)):
                    raise KitchenError("這批匯入已有後續烹煮或庫存修改，請先復原那些操作，再撤銷匯入。")
            conn.executemany("UPDATE lots SET archived=1,revision=revision+1 WHERE id=?",
                             [(lot_id,) for lot_id in lot_ids])
            # Release the duplicate-import key so the corrected file can be imported again.
            conn.execute("UPDATE journal SET undone=1,fingerprint=NULL WHERE id=?", (event_id,))
            detail = {"title": "撤銷「" + original["title"] + "」", "target": event_id,
                      "items": original["items"]}
            self._save_event(conn, action_id, "undo_import", detail)
        return {"id": action_id, **detail}

    def update_lot(self, lot_id, row: dict, *, action_id: str,
                   expected_revision=None) -> dict:
        parsed = normalize_row(row)
        with self.connect(write=True) as conn:
            if existing := self._existing(conn, action_id, "edit"):
                return existing
            before = self._lot_for_change(conn, lot_id, expected_revision)
            conn.execute(
                "UPDATE lots SET name=?,quantity=?,unit=?,expiry=?,location=?,revision=revision+1 WHERE id=?",
                (parsed["name"], parsed["units"], parsed["unit"], parsed["expiry"],
                 parsed["location"], before["id"]),
            )
            after = dict(conn.execute("SELECT * FROM lots WHERE id=?", (before["id"],)).fetchone())
            detail = {"title": "修改 " + parsed["name"], "lot_id": before["id"],
                      "before": self._public_lot(before), "after": self._public_lot(after),
                      "lot": self._public_lot(after),
                      "items": [{"name": parsed["name"], "quantity": public_amount(parsed["units"]),
                                 "unit": parsed["unit"]}]}
            self._save_event(conn, action_id, "edit", detail)
        return {"id": action_id, **detail}

    def delete_lot(self, lot_id, *, action_id: str, expected_revision=None) -> dict:
        with self.connect(write=True) as conn:
            if existing := self._existing(conn, action_id, "delete"):
                return existing
            before = self._lot_for_change(conn, lot_id, expected_revision)
            conn.execute("UPDATE lots SET archived=1,revision=revision+1 WHERE id=?", (before["id"],))
            after = dict(conn.execute("SELECT * FROM lots WHERE id=?", (before["id"],)).fetchone())
            detail = {"title": "移除 " + before["name"], "lot_id": before["id"],
                      "before": self._public_lot(before), "after": self._public_lot(after),
                      "lot": self._public_lot(after),
                      "items": [{"name": before["name"], "quantity": public_amount(before["quantity"]),
                                 "unit": before["unit"]}]}
            self._save_event(conn, action_id, "delete", detail)
        return {"id": action_id, **detail}

    def delete_expired_lots(self, items: list[dict], *, action_id: str,
                            today: date | None = None) -> dict:
        today = today or today_local()
        if not isinstance(items, list) or not 1 <= len(items) <= 1000:
            raise KitchenError("請重新整理後再清理過期食材。")
        if len(action_id) + 1 + len(str(len(items) - 1)) > 64:
            raise KitchenError("過期批次太多，請分次清理。")
        with self.connect(write=True) as conn:
            actions = [f"{action_id}-{index}" for index in range(len(items))]
            existing = [self._existing(conn, event_id, "delete") for event_id in actions]
            if all(existing):
                return {"items": existing, "replayed": True}
            if any(existing):
                raise KitchenError("這批過期食材已有部分移除，請重新整理庫存。")
            lots = []
            seen = set()
            for item in items:
                if not isinstance(item, dict):
                    raise KitchenError("請重新整理後再清理過期食材。")
                lot = self._lot_for_change(conn, item.get("lot_id"), item.get("expected_revision"))
                if lot["id"] in seen or not lot["expiry"] or lot["expiry"] >= today.isoformat():
                    raise KitchenError("過期食材清單已有變動，請重新整理庫存。")
                seen.add(lot["id"])
                lots.append(lot)
            events = []
            for event_id, before in zip(actions, lots):
                conn.execute("UPDATE lots SET archived=1,revision=revision+1 WHERE id=?", (before["id"],))
                after = dict(conn.execute("SELECT * FROM lots WHERE id=?", (before["id"],)).fetchone())
                detail = {"title": "移除 " + before["name"], "lot_id": before["id"],
                          "before": self._public_lot(before), "after": self._public_lot(after),
                          "lot": self._public_lot(after),
                          "items": [{"name": before["name"], "quantity": public_amount(before["quantity"]),
                                     "unit": before["unit"]}]}
                self._save_event(conn, event_id, "delete", detail)
                events.append({"id": event_id, **detail})
        return {"items": events, "replayed": False}

    def undo_inventory(self, event_id: str, *, action_id: str) -> dict:
        with self.connect(write=True) as conn:
            if existing := self._existing(conn, action_id, "restore"):
                return existing
            event = conn.execute("SELECT rowid AS sequence, * FROM journal WHERE id=? AND kind IN ('edit','delete')",
                                 (event_id,)).fetchone()
            if event is None or event["undone"]:
                raise KitchenError("這筆庫存操作已復原或不存在。")
            original = json.loads(event["detail"])
            before, after = original["before"], original["after"]
            row = conn.execute("SELECT * FROM lots WHERE id=?", (original["lot_id"],)).fetchone()
            current = self._public_lot(row) if row else {}
            fields = ("name", "quantity", "unit", "expiry", "location", "archived")
            if (not row or any(current.get(key) != after.get(key) for key in fields)
                    or self._has_later_stock_change(conn, original["lot_id"], event["sequence"], include_cooks=True)):
                raise KitchenError("這筆庫存已有後續變動，請先復原較新的操作，再復原這一筆。")
            restored_units = int(Decimal(str(before["quantity"])) * SCALE)
            conn.execute(
                "UPDATE lots SET name=?,quantity=?,unit=?,expiry=?,location=?,archived=?,"
                "revision=revision+1 WHERE id=?",
                (before["name"], restored_units, before["unit"], before["expiry"],
                 before["location"], before.get("archived", 0), original["lot_id"]),
            )
            conn.execute("UPDATE journal SET undone=1 WHERE id=?", (event_id,))
            restored_lot = dict(conn.execute("SELECT * FROM lots WHERE id=?", (original["lot_id"],)).fetchone())
            detail = {"title": "復原「" + original["title"] + "」", "target": event_id,
                      "lot_id": original["lot_id"], "items": [{"name": before["name"],
                      "quantity": before["quantity"], "unit": before["unit"]}],
                      "lot": self._public_lot(restored_lot)}
            self._save_event(conn, action_id, "restore", detail)
        return {"id": action_id, **detail}

    @staticmethod
    def _calendar_dinner(recipe_id: str, recipes: list[dict]) -> dict | None:
        recipe = next((recipe for recipe in recipes if recipe["id"] == recipe_id), None)
        return {"recipe_id": recipe_id, "name": recipe["name"]} if recipe else None

    def set_calendar_dinner(self, day: str, recipe_id: str) -> dict:
        try:
            selected = date.fromisoformat(day)
            if day != selected.isoformat():
                raise ValueError
        except (TypeError, ValueError) as error:
            raise KitchenError("請選擇有效的晚餐日期。") from error
        if selected < today_local():
            raise KitchenError("請選擇今天或之後的日期來安排晚餐。")
        dinner = self._calendar_dinner(recipe_id, family_recipes()) if recipe_id else None
        if recipe_id != "" and dinner is None:
            raise KitchenError("請從家庭食譜本選擇食譜。")
        key = f"calendar_dinner:{day}"
        with self.connect(write=True) as conn:
            if dinner is None:
                conn.execute("DELETE FROM kitchen_meta WHERE key=?", (key,))
            else:
                conn.execute("INSERT INTO kitchen_meta VALUES (?, ?) "
                             "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, recipe_id))
        return {"date": day, "planned_dinner": dinner}

    def calendar(self, month: str | None = None, day: str | None = None) -> dict:
        today = today_local()
        month = clean(month) or today.strftime("%Y-%m")
        try:
            if not re.fullmatch(r"\d{4}-\d{2}", month):
                raise ValueError
            first = date.fromisoformat(month + "-01")
            next_month = (first + timedelta(days=32)).replace(day=1)
            selected = date.fromisoformat(day) if day else (today if today.strftime("%Y-%m") == month else first)
            if selected < first or selected >= next_month:
                raise ValueError
        except (ValueError, TypeError, OverflowError) as error:
            raise KitchenError("請選擇有效月份及該月份中的日期。") from error
        selected_day = selected.isoformat()
        counters = {}
        for offset in range((next_month - first).days):
            value = (first + timedelta(days=offset)).isoformat()
            counters[value] = {"date": value, "add_count": 0, "cook_count": 0,
                               "edit_count": 0, "delete_count": 0, "undo_count": 0,
                               "dinner_count": 0, "expiry_count": 0}
        with self.connect() as conn:
            rows = [dict(row) for row in conn.execute(
                "SELECT id,kind,detail,time,undone FROM journal ORDER BY rowid DESC"
            )]
            dinners = conn.execute(
                "SELECT key, value FROM kitchen_meta WHERE key >= ? AND key < ?",
                (f"calendar_dinner:{first}", f"calendar_dinner:{next_month}"),
            ).fetchall()
            expiring = conn.execute(
                "SELECT name, quantity, unit, location, expiry FROM lots "
                "WHERE quantity > 0 AND archived=0 AND expiry >= ? AND expiry < ? "
                "ORDER BY expiry, name, id",
                (first.isoformat(), next_month.isoformat()),
            ).fetchall()
        planned_dinner = None
        recipes = family_recipes() if dinners else []
        for row in dinners:
            value = row["key"].removeprefix("calendar_dinner:")
            if value in counters and (dinner := self._calendar_dinner(row["value"], recipes)):
                counters[value]["dinner_count"] = 1
                if value == selected_day:
                    planned_dinner = dinner
        expiring_lots = []
        for lot in expiring:
            expiry = lot["expiry"]
            if expiry in counters:
                counters[expiry]["expiry_count"] += 1
                if expiry == selected_day:
                    expiring_lots.append(self._public_lot(dict(lot)))
        events = []
        count_keys = {"add": "add_count", "cook": "cook_count", "edit": "edit_count",
                      "delete": "delete_count", "undo": "undo_count", "restore": "undo_count",
                      "undo_import": "undo_count"}
        for row in rows:
            try:
                event_time = datetime.fromisoformat(row["time"])
                if event_time.tzinfo is None:
                    event_time = event_time.replace(tzinfo=TAIPEI)
                event_time = event_time.astimezone(TAIPEI)
            except (TypeError, ValueError):
                continue
            value = event_time.date().isoformat()
            if value not in counters:
                continue
            key = count_keys.get(row["kind"])
            if key:
                counters[value][key] += 1
            if value == selected_day:
                events.append({**row, "detail": json.loads(row["detail"]), "date": value,
                               "time": event_time.isoformat(timespec="seconds")})
        events.sort(key=lambda event: event["time"], reverse=True)
        return {"month": month, "selected_date": selected_day, "planned_dinner": planned_dinner,
                "expiring_lots": expiring_lots, "days": list(counters.values()),
                "events": events, "timezone": "Asia/Taipei"}

    def save_excludes(self, values: list[str]) -> list[str]:
        exclusions = parse_excludes(values)
        with self.connect(write=True) as conn:
            conn.execute("INSERT INTO kitchen_meta VALUES ('excludes', ?) "
                         "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                         (json.dumps(exclusions, ensure_ascii=False),))
        return exclusions

    def save_staples(self, values: list[dict]) -> list[dict]:
        if not isinstance(values, list) or len(values) != len(STAPLE_DEFAULTS):
            raise KitchenError("請為白飯、雞蛋和食用油設定最低庫存量。")
        staples = {}
        for value in values:
            if not isinstance(value, dict):
                raise KitchenError("請確認固定常備品的最低庫存量。")
            row = normalize_row({**value, "expiry": "", "location": "冷藏"})
            staple = next((item for item in STAPLE_DEFAULTS if item["name"] == row["name"]), None)
            if not staple or staple["unit"] != row["unit"] or row["name"] in staples:
                raise KitchenError("常備品固定為白飯、雞蛋和食用油。")
            staples[row["name"]] = {"name": row["name"], "quantity": row["units"], "unit": row["unit"]}
        if set(staples) != {item["name"] for item in STAPLE_DEFAULTS}:
            raise KitchenError("請為白飯、雞蛋和食用油設定最低庫存量。")
        configured = [staples[item["name"]] for item in STAPLE_DEFAULTS]
        with self.connect(write=True) as conn:
            conn.execute("INSERT INTO kitchen_meta VALUES ('staples', ?) "
                         "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                         (json.dumps(configured, ensure_ascii=False),))
        return [{"name": row["name"], "quantity": public_amount(row["quantity"]), "unit": row["unit"]}
                for row in configured]

    def plan(self, request: dict, today: date | None = None) -> dict:
        today = today or today_local()
        options = plan_options(request)
        return plan_menus(self.snapshot(), options, today, family_recipes())

    def cook(self, recipe_id: str, request: dict, *, action_id: str,
             today: date | None = None) -> dict:
        today = today or today_local()
        options = plan_options(request)
        recipe = next((item for item in fallback_catalog() if item["id"] == recipe_id), None)
        if not recipe:
            raise KitchenError("請從最新的晚餐規劃選擇一道菜。")
        if options.get("recipe_id", recipe_id) != recipe_id:
            raise KitchenError("請確認要扣除食材的是這次選定的家傳食譜。")
        if set(recipe["ingredients"]).intersection(options["excludes"]):
            raise KitchenError("這道菜有你排除的食材，請重新找晚餐。")
        with self.connect(write=True) as conn:
            if existing := self._existing(conn, action_id, "cook"):
                return existing
            match = match_recipe(recipe, self._lots(conn), options["servings"], today)
            if match["missing"]:
                names = "、".join(item["name"] for item in match["missing"])
                raise KitchenError(f"目前庫存不足：{names}。補齊後再確認煮完。")
            requested_remainders = request.get("use_remainders", [])
            if not isinstance(requested_remainders, list) or len(requested_remainders) > 100:
                raise KitchenError("請重新確認要一併用完的剩餘食材。")
            try:
                remainder_ids = [int(str(value)) for value in requested_remainders]
            except (TypeError, ValueError) as error:
                raise KitchenError("請重新確認要一併用完的剩餘食材。") from error
            if any(value < 1 for value in remainder_ids) or len(set(remainder_ids)) != len(remainder_ids):
                raise KitchenError("請重新確認要一併用完的剩餘食材。")
            remainder_map = {item["lot_id"]: item for item in match["leftovers"]}
            if not set(remainder_ids).issubset(remainder_map):
                raise KitchenError("剩餘食材已變動，請重新規劃晚餐後再確認。")
            for used in match["allocated"]:
                if used["lot_id"] in remainder_ids:
                    remainder = remainder_map[used["lot_id"]]
                    used["units"] += remainder["units"]
                    used["quantity"] = public_amount(used["units"])
            remainder_used = [remainder_map[lot_id] for lot_id in remainder_ids]
            detail = {"title": "煮完 " + recipe["name"], "recipe": recipe["name"],
                      "portions": options["servings"], "items": match["needed"],
                      "lots": match["allocated"], "leftover_used": [
                          {key: value for key, value in item.items() if key != "units"}
                          for item in remainder_used]}
            self._save_event(conn, action_id, "cook", detail)
            for used in match["allocated"]:
                conn.execute("UPDATE lots SET quantity=quantity-?,revision=revision+1 WHERE id=?",
                             (used["units"], used["lot_id"]))
                conn.execute("INSERT INTO used_lots VALUES (?,?,?)",
                             (action_id, used["lot_id"], used["units"]))
        return {"id": action_id, **detail}

    def undo_cook(self, event_id: str, *, action_id: str) -> dict:
        with self.connect(write=True) as conn:
            if existing := self._existing(conn, action_id, "undo"):
                return existing
            event = conn.execute("SELECT rowid AS sequence, * FROM journal WHERE id=? AND kind='cook'",
                                 (event_id,)).fetchone()
            if not event or event["undone"]:
                raise KitchenError("這筆烹煮紀錄已撤銷或不存在。")
            restored = list(conn.execute("SELECT lot,quantity FROM used_lots WHERE event=?",
                                         (event_id,)))
            original = json.loads(event["detail"])
            recorded = {row["lot_id"]: row for row in original.get("lots", [])}
            for used in restored:
                lot = conn.execute("SELECT * FROM lots WHERE id=?", (used["lot"],)).fetchone()
                expected = recorded.get(used["lot"])
                if lot is None or lot["archived"] or not expected or (
                        lot["name"] != expected["name"] or lot["unit"] != expected["unit"]):
                    raise KitchenError("烹煮使用的批次已移除或修改名稱／單位，請先復原該庫存操作，再撤銷烹煮。")
                if self._has_later_stock_change(conn, used["lot"], event["sequence"], include_cooks=False):
                    raise KitchenError("烹煮使用的批次有較新的庫存修改，請先復原該操作，再撤銷烹煮。")
            conn.executemany("UPDATE lots SET quantity=quantity+?,revision=revision+1 WHERE id=?",
                             [(row["quantity"], row["lot"]) for row in restored])
            conn.execute("UPDATE journal SET undone=1 WHERE id=?", (event_id,))
            detail = {"title": "撤銷 " + original["title"], "target": event_id,
                      "recipe": original.get("recipe"), "portions": original.get("portions"),
                      "items": original.get("items", [])}
            self._save_event(conn, action_id, "undo", detail)
        return {"id": action_id, **detail}


def parse_excludes(values: list[str] | str) -> list[str]:
    if isinstance(values, str):
        values = re.split(r"[，、,；;]", values)
    if not isinstance(values, list) or len(values) > 12:
        raise KitchenError("最多可排除 12 種食材。")
    return list(dict.fromkeys(ingredient(value) for value in values if clean(value)))


def plan_options(request: dict) -> dict:
    try:
        servings = int(str(request.get("servings", 1)))
        max_buy = int(str(request.get("max_buy", 1)))
    except (TypeError, ValueError) as error:
        raise KitchenError("人數和補買種數請輸入整數。") from error
    if not 1 <= servings <= 8 or not 0 <= max_buy <= 5:
        raise KitchenError("人數請選 1–8 人，補買種數請選 0–5 種。")
    focus = clean(request.get("focus"))
    options = {"servings": servings, "max_buy": max_buy,
               "excludes": parse_excludes(request.get("excludes", [])),
               "focus": ""}
    source = request.get("recipe_source")
    if source not in (None, "", "all", "private", "public"):
        raise KitchenError("請選擇有效的食譜來源。")
    if source in ("private", "public"):
        options["recipe_source"] = source
    recipe_id = request.get("recipe_id") if source != "public" else None
    if recipe_id not in (None, ""):
        if not isinstance(recipe_id, str) or not any(recipe["id"] == recipe_id for recipe in family_recipes()):
            raise KitchenError("請從家庭食譜本選擇食譜。")
        options["recipe_id"] = recipe_id
    elif focus:
        options["focus"] = ingredient(focus)
    seen = request.get("recommended_ids", [])
    if isinstance(seen, list):
        seen = list(dict.fromkeys(value for value in seen if isinstance(value, str) and 0 < len(value) <= 120))[-1000:]
        if seen:
            options["recommended_ids"] = seen
    if request.get("more_recipes") is True:
        options["more_recipes"] = True
    for key in ("confirm_missing", "choose_source"):
        if request.get(key) is True:
            options[key] = True
    if request.get("awaiting") in ("missing", "source"):
        options["awaiting"] = request["awaiting"]
    return options


def usable_lots(lots: list[dict], today: str) -> list[dict]:
    return [lot for lot in lots if not lot.get("archived") and lot["quantity"] > 0
            and (not lot["expiry"] or lot["expiry"] >= today)]


def match_recipe(recipe: dict, lots: list[dict], servings: int, today: date) -> dict:
    needed, missing, allocated, stock_used, urgent, leftovers = [], [], [], [], set(), []
    deadline = (today + timedelta(days=3)).isoformat()
    active = usable_lots(lots, today.isoformat())
    active.sort(key=lambda lot: (lot["expiry"] is None, lot["expiry"] or "", lot["id"]))
    for name, quantity in recipe["ingredients"].items():
        unit = recipe.get("units", {}).get(name) or INGREDIENTS[name]["unit"]
        scaled = Decimal(str(quantity)) * servings * SCALE / recipe["servings"]
        required = max(1, int(scaled.quantize(Decimal(1), rounding=ROUND_HALF_UP)))
        needed.append({"name": name, "quantity": public_amount(required), "unit": unit})
        lack = required
        for lot in active:
            if not lack:
                break
            if lot["name"] != name or lot["unit"] != unit:
                continue
            take = min(lack, lot["quantity"])
            lack -= take
            allocated.append({"name": name, "lot_id": lot["id"], "units": take,
                              "quantity": public_amount(take), "unit": unit, "expiry": lot["expiry"]})
            remaining = lot["quantity"] - take
            if remaining > 0 and (
                    remaining * 10 <= lot["quantity"] or
                    (unit in ("g", "mL") and remaining < 20 * SCALE)):
                leftovers.append({"name": name, "lot_id": lot["id"], "units": remaining,
                                  "quantity": public_amount(remaining), "unit": unit})
            if lot["expiry"] and lot["expiry"] <= deadline:
                urgent.add(name)
        if lack:
            missing.append({"name": name, "quantity": public_amount(lack), "unit": unit})
        if lack < required:
            stock_used.append({"name": name, "quantity": public_amount(required - lack), "unit": unit})
    return {"id": recipe["id"], "name": recipe["name"], "minutes": recipe["minutes"],
            "servings": servings, "steps": recipe["steps"], "needed": needed,
            "missing": missing, "allocated": allocated, "stock_used": stock_used, "urgent": sorted(urgent),
            "leftovers": leftovers,
            "source": recipe.get("source", "我家的私房菜"), "note": recipe.get("note", ""),
            "family_note": recipe.get("family_note", "")}


def fallback_catalog(selected: str = "") -> list[dict]:
    """Return reproducible, quantified recipes; never invent unknown-food methods."""
    selected = ingredient(selected) if selected else ""
    return [{**recipe, "source": recipe.get("source", "我家的私房菜"),
             "units": recipe_units(recipe)}
            for recipe in [*family_recipes(), *SIMPLE_RECIPES]
            if not selected or selected in recipe["ingredients"]]


def plan_menus(lots: list[dict], options: dict, today: date, recipes: list[dict]) -> dict:
    excluded = set(options["excludes"])
    source = options.get("recipe_source")
    focus = options.get("focus", "")
    if options.get("awaiting"):
        return {"options": options, "matched": [], "closest": None, "alternatives": [],
                "message": (f"冰箱目前沒有可用的「{focus}」。" + (f"私房食譜也沒有符合「{focus}」的料理。" if options.get("choose_source") else "") + "仍想找這個食材的料理嗎？" if options["awaiting"] == "missing"
                            else f"目前私房食譜沒有符合「{focus}」的料理。你想改看公開食譜，還是使用現有食材做私房菜？"),
                "decision": options["awaiting"], "needs_discovery": False, "today": today.isoformat()}
    if source == "public":
        focus = options["focus"]
        has_stock = any(lot["name"] not in (excluded | SEASONINGS) for lot in usable_lots(lots, today.isoformat()))
        return {"options": options, "matched": [], "closest": None, "alternatives": [],
                "message": "", "needs_discovery": bool(focus not in excluded and (focus or has_stock)),
                "today": today.isoformat()}
    if source == "private":
        recipes = [recipe for recipe in recipes if recipe.get("source", "我家的私房菜") == "我家的私房菜"]
    recipe_id = options.get("recipe_id")
    selected = next((recipe for recipe in recipes if recipe["id"] == recipe_id), None) if recipe_id else None
    if recipe_id and selected is None:
        raise KitchenError("找不到這道家庭食譜，請重新開啟食譜本選擇。")

    def priority(menu: dict) -> tuple:
        used = {item["name"]: item["quantity"] for item in menu["stock_used"] if item["name"] not in SEASONINGS}
        main = [item for item in menu["needed"] if item["name"] not in SEASONINGS]
        covered = sum(used.get(item["name"], 0) == item["quantity"] for item in main)
        coverage = sum(used.get(item["name"], 0) / item["quantity"] for item in main) / max(1, len(main))
        return len(menu["missing"]), -coverage, -covered, -len(menu["urgent"]), menu["minutes"], menu["id"]

    def rank(catalog):
        menus = [
            match_recipe(recipe, lots, options["servings"], today)
            for recipe in catalog
            if not excluded.intersection(recipe["ingredients"])
            and (selected or not options["focus"] or options["focus"] in recipe["ingredients"])
        ]
        if not selected and not options["focus"]:
            menus = [menu for menu in menus if any(item["name"] not in SEASONINGS for item in menu["stock_used"])]
        menus.sort(key=priority)
        return menus

    ranked = rank([selected] if selected else recipes)
    # Preserve the familiar recipes when one is already ready to cook. Otherwise
    # try quantified simple dishes instead of stopping at an empty catalogue.
    if source != "private" and not selected and not any(not menu["missing"] for menu in ranked):
        ids = {recipe["id"] for recipe in recipes}
        ranked = rank([*recipes, *(recipe for recipe in SIMPLE_RECIPES if recipe["id"] not in ids)])
    focus = options["focus"]
    has_stock = any(lot["name"] not in (excluded | SEASONINGS) for lot in usable_lots(lots, today.isoformat()))
    needs_discovery = bool(source != "private" and not selected and focus not in excluded and (focus or has_stock)
                           and not any(not menu["missing"] for menu in ranked))
    if options.get("more_recipes"):
        seen = set(options.get("recommended_ids", []))
        ranked = [menu for menu in ranked if "private:" + menu["id"] not in seen]
        matches = [menu for menu in ranked if len(menu["missing"]) <= options["max_buy"]][:5]
        # Do not repeat an over-budget closest dish or offer unrelated alternatives.
        needs_discovery = bool(source != "private" and focus not in excluded and (focus or has_stock))
        return {"options": options, "matched": matches, "closest": None, "alternatives": [],
                "message": "目前尚未找到其他符合原條件的料理。", "needs_discovery": needs_discovery,
                "today": today.isoformat()}
    matches = [menu for menu in ranked if len(menu["missing"]) <= options["max_buy"]][:5]
    closest = ranked[0] if ranked else None
    message = ""
    alternatives = []
    if any(menu["id"].startswith("simple-") for menu in matches):
        message = "已加入我家的隨手菜；每道菜都依目前庫存與份數計算，有缺料時會列出需補買的份量。"
    if not matches and closest:
        lacks = "、".join(f"{row['name']} {row['quantity']:g} {row['unit']}" for row in closest["missing"])
        message = f"目前無法在補買 {options['max_buy']} 種的限制內備齊 {options['servings']} 人份。可參考「{closest['name']}」，仍需補買：{lacks}。"
    elif selected and not ranked:
        allergens = "、".join(name for name in selected["ingredients"] if name in excluded)
        message = f"「{selected['name']}」含有你排除的食材（{allergens}）。請選其他家傳食譜。"
    elif not ranked:
        if options["focus"] in excluded:
            message = f"「{options['focus']}」同時被指定使用與排除。請先調整其中一項條件。"
        else:
            message = f"目前沒有「{options['focus']}」的已核對做法，以下另列其他食材的建議，選擇後可改用該食材規劃。"
        if options["focus"]:
            alternative_options = {**options, "focus": ""}
            # Alternate ingredients are explicitly separate; they never count as
            # satisfying the user's original focus or exclusions.
            alternative_plan = plan_menus(lots, alternative_options, today, recipes)
            alternatives = (alternative_plan["matched"] or
                            ([alternative_plan["closest"]] if alternative_plan["closest"] else []))[:3]
        if not options["focus"]:
            message = ("家庭食譜和隨手菜目前沒有用得上庫存主要食材的做法。" if has_stock
                       else "目前還沒有可用的主要食材。可先登記食材，再規劃晚餐。")
    if source == "private" and not ranked and not selected and options["focus"] not in excluded:
        message = "目前私房食譜中沒有符合指定食材與忌口的料理。"
    return {"options": options, "matched": matches, "closest": closest,
            "message": message, "alternatives": alternatives, "needs_discovery": needs_discovery,
            "today": today.isoformat()}


def shopping_csv(items: list[dict]) -> bytes:
    stream = io.StringIO(newline="")
    writer = csv.writer(stream)
    writer.writerow(["食材", "需補數量", "單位"])
    for item in items:
        name = item["name"]
        if name.startswith(("=", "+", "-", "@")):
            name = "'" + name
        writer.writerow([name, item["quantity"], item["unit"]])
    return stream.getvalue().encode("utf-8-sig")
