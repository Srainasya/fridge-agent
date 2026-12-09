import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import date
from pathlib import Path
from unittest.mock import patch

from kitchen import Kitchen, KitchenError, timestamp


class InventoryHistoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "inventory.sqlite3"
        self.kitchen = Kitchen(self.path)
        self.kitchen.setup()
        self.today = date(2026, 12, 2)
        self.row = {"name": "牛肉", "quantity": 600, "unit": "g",
                    "expiry": "2026-12-10", "location": "冷凍"}
        self.kitchen.add([self.row], action_id="initial-stock")

    def lot(self):
        return self.kitchen.state(today=self.today)["lots"][0]

    def cook(self, action="cook-beef"):
        return self.kitchen.cook("simple-beef", {"servings": 2, "max_buy": 0,
                                 "focus": "牛肉", "excludes": []},
                                 action_id=action, today=self.today)

    def test_edit_and_restore_keep_audit_and_current_amount(self):
        first = self.lot()
        updated = self.kitchen.update_lot(first["id"], {**self.row, "quantity": 1, "unit": "kg",
                           "location": "冷藏"}, action_id="edit-beef", expected_revision=first["revision"])
        self.assertEqual(self.lot()["quantity"], 1000)
        self.assertEqual(self.lot()["location"], "冷藏")
        self.assertEqual(updated["before"]["quantity"], 600)
        self.assertEqual(updated["after"]["quantity"], 1000)
        self.assertTrue(self.kitchen.update_lot(first["id"], self.row,
                        action_id="edit-beef", expected_revision=0)["replayed"])
        self.kitchen.undo_inventory(updated["id"], action_id="restore-beef")
        self.assertEqual(self.lot()["quantity"], 600)
        self.assertEqual(self.lot()["location"], "冷凍")
        self.assertTrue(self.kitchen.undo_inventory(updated["id"], action_id="restore-beef")["replayed"])
        with self.assertRaises(KitchenError):
            self.kitchen.undo_inventory(updated["id"], action_id="restore-again")

    def test_removal_is_recoverable_and_excluded_from_plans(self):
        first = self.lot()
        removed = self.kitchen.delete_lot(first["id"], action_id="remove-beef",
                                          expected_revision=first["revision"])
        self.assertEqual(self.kitchen.state(today=self.today)["lots"], [])
        self.assertEqual(self.kitchen.snapshot(), [])
        with closing(sqlite3.connect(self.path)) as connection:
            stored = connection.execute("SELECT quantity,archived FROM lots WHERE id=?", (first["id"],)).fetchone()
        self.assertEqual(stored, (600_000, 1))
        self.assertTrue(self.kitchen.delete_lot(first["id"], action_id="remove-beef")["replayed"])
        self.kitchen.undo_inventory(removed["id"], action_id="restore-remove")
        self.assertEqual(self.lot()["quantity"], 600)

    def test_stale_edit_or_remove_does_not_overwrite_cooking(self):
        first = self.lot()
        self.cook()
        for operation in (
            lambda: self.kitchen.update_lot(first["id"], self.row, action_id="stale-edit", expected_revision=0),
            lambda: self.kitchen.delete_lot(first["id"], action_id="stale-remove", expected_revision=0),
        ):
            with self.assertRaisesRegex(KitchenError, "變動"):
                operation()
        self.assertEqual(self.lot()["quantity"], 300)

    def test_cooking_undo_requires_restoring_renamed_lot_first(self):
        cooked = self.cook()
        first = self.lot()
        edit = self.kitchen.update_lot(first["id"], {**self.row, "name": "豬肉", "quantity": 300},
                                       action_id="rename-stock", expected_revision=first["revision"])
        with self.assertRaisesRegex(KitchenError, "先復原"):
            self.kitchen.undo_cook(cooked["id"], action_id="blocked-undo")
        self.assertEqual(self.lot()["name"], "豬肉")
        self.assertEqual(self.lot()["quantity"], 300)
        self.kitchen.undo_inventory(edit["id"], action_id="undo-rename")
        self.kitchen.undo_cook(cooked["id"], action_id="valid-undo")
        self.assertEqual(self.lot()["name"], "牛肉")
        self.assertEqual(self.lot()["quantity"], 600)

    def test_cooking_undo_requires_restoring_removed_lot_first(self):
        cooked = self.cook()
        first = self.lot()
        removed = self.kitchen.delete_lot(first["id"], action_id="remove-after-cooking")
        with self.assertRaisesRegex(KitchenError, "先復原"):
            self.kitchen.undo_cook(cooked["id"], action_id="blocked-undo")
        self.kitchen.undo_inventory(removed["id"], action_id="restore-after-cooking")
        self.kitchen.undo_cook(cooked["id"], action_id="valid-undo")
        self.assertEqual(self.lot()["quantity"], 600)

    def test_edit_restore_waits_for_later_changes_and_supports_nested_undo(self):
        first = self.lot()
        edit = self.kitchen.update_lot(first["id"], {**self.row, "quantity": 900}, action_id="edit-quantity")
        cooked = self.cook()
        with self.assertRaisesRegex(KitchenError, "後續變動"):
            self.kitchen.undo_inventory(edit["id"], action_id="blocked-restore")
        self.kitchen.undo_cook(cooked["id"], action_id="undo-later-cooking")
        self.kitchen.undo_inventory(edit["id"], action_id="restore-earlier-edit")
        self.assertEqual(self.lot()["quantity"], 600)

    def test_cooking_undo_waits_for_later_quantity_recount(self):
        meal = self.cook()
        edit = self.kitchen.update_lot(self.lot()["id"], {**self.row, "quantity": 450}, action_id="weighed-again")
        with self.assertRaisesRegex(KitchenError, "較新的庫存修改"):
            self.kitchen.undo_cook(meal["id"], action_id="blocked-undo")
        self.assertEqual(self.lot()["quantity"], 450)
        self.kitchen.undo_inventory(edit["id"], action_id="undo-recount")
        self.kitchen.undo_cook(meal["id"], action_id="undo-meal")
        self.assertEqual(self.lot()["quantity"], 600)

    def test_undo_cooks_on_same_lot_in_either_order(self):
        first = self.cook("cook-first")
        second = self.cook("cook-second")
        self.kitchen.undo_cook(first["id"], action_id="undo-first")
        self.assertEqual(self.lot()["quantity"], 300)
        self.kitchen.undo_cook(second["id"], action_id="undo-second")
        self.assertEqual(self.lot()["quantity"], 600)

    def test_edit_cannot_be_undone_while_a_later_matching_state_is_still_active(self):
        lot_id = self.lot()["id"]
        for action_id, quantity in (("edit-first", 500), ("edit-second", 400), ("edit-third", 500)):
            self.kitchen.update_lot(lot_id, {**self.row, "quantity": quantity}, action_id=action_id)
        with self.assertRaisesRegex(KitchenError, "後續變動"):
            self.kitchen.undo_inventory("edit-first", action_id="blocked-older-edit")
        self.assertEqual(self.lot()["quantity"], 500)
        for action_id in ("edit-third", "edit-second", "edit-first"):
            self.kitchen.undo_inventory(action_id, action_id=f"undo-{action_id}")
        self.assertEqual(self.lot()["quantity"], 600)

    def test_import_undo_is_atomic_and_only_archives_linked_lots(self):
        original_lot_id = self.lot()["id"]
        rows = [{**self.row, "quantity": 400}, {"name": "雞蛋", "quantity": 8, "unit": "顆"}]
        with patch("kitchen.timestamp", return_value="2026-12-02T10:00:00+08:00"):
            entry = self.kitchen.add(rows, action_id="import-1", fingerprint="a" * 64)
            self.assertTrue(entry["can_undo_import"])
            meal = self.kitchen.cook("simple-egg", {}, action_id="cook-imported", today=self.today)
            with self.assertRaisesRegex(KitchenError, "後續烹煮"):
                self.kitchen.undo_import(entry["id"], action_id="undo-import")
            self.assertEqual({row["id"] for row in self.kitchen.snapshot()}, {original_lot_id, *entry["lot_ids"]})
            self.kitchen.undo_cook(meal["id"], action_id="undo-imported-meal")
            undone = self.kitchen.undo_import(entry["id"], action_id="undo-import")
        self.assertEqual(undone["target"], entry["id"])
        self.assertEqual([row["id"] for row in self.kitchen.snapshot()], [original_lot_id])
        self.assertTrue(self.kitchen.undo_import(entry["id"], action_id="undo-import")["replayed"])
        with self.assertRaisesRegex(KitchenError, "重新匯入"):
            self.kitchen.add(rows, action_id="import-1", fingerprint="a" * 64)
        self.kitchen.add(rows, action_id="import-again", fingerprint="a" * 64)
        calendar = self.kitchen.calendar("2026-12", "2026-12-02")
        imported = next(event for event in calendar["events"] if event["id"] == entry["id"])
        self.assertTrue(imported["undone"])
        self.assertIn("undo_import", {event["kind"] for event in calendar["events"]})
        self.assertEqual(calendar["days"][1]["undo_count"], 2)

    def test_legacy_receipt_without_lot_links_cannot_archive_stock(self):
        entry = self.kitchen.add([self.row], action_id="legacy-receipt", fingerprint="b" * 64)
        with self.kitchen.connect(write=True) as conn:
            conn.execute("UPDATE journal SET detail=json_remove(detail, '$.lot_ids', '$.can_undo_import') WHERE id=?",
                         (entry["id"],))
        with self.assertRaisesRegex(KitchenError, "舊匯入沒有對應批次"):
            self.kitchen.undo_import(entry["id"], action_id="undo-legacy-receipt")
        self.assertEqual(len(self.kitchen.snapshot()), 2)

    def test_calendar_has_complete_history_and_taipei_day_boundaries(self):
        with self.kitchen.connect(write=True) as connection:
            connection.execute("UPDATE journal SET time='2026-11-30T16:30:00+00:00'")
        with patch("kitchen.timestamp", return_value="2026-12-02T10:00:00+08:00"):
            for index in range(14):
                self.kitchen.add([{**self.row, "quantity": index + 1}], action_id=f"additional-{index}")
            first = self.lot()
            self.kitchen.update_lot(first["id"], self.row, action_id="calendar-edit")
            self.kitchen.delete_lot(first["id"], action_id="calendar-delete")
        december_first = self.kitchen.calendar("2026-12", "2026-12-01")
        self.assertEqual(len(december_first["days"]), 31)
        self.assertEqual(len(december_first["events"]), 1)
        self.assertEqual(december_first["events"][0]["time"], "2026-12-01T00:30:00+08:00")
        december_second = self.kitchen.calendar("2026-12", "2026-12-02")
        self.assertEqual(len(december_second["events"]), 16)
        counter = next(row for row in december_second["days"] if row["date"] == "2026-12-02")
        self.assertEqual((counter["add_count"], counter["edit_count"], counter["delete_count"]), (14, 1, 1))
        self.assertEqual(december_second["timezone"], "Asia/Taipei")
        for month, day in (("2026-13", None), ("2026-12", "2026-11-30"), ("2026-12", "bad")):
            with self.assertRaises(KitchenError):
                self.kitchen.calendar(month, day)

    def test_existing_database_migrates_without_replacing_stock_or_journal(self):
        old_path = Path(self.temp.name) / "old.sqlite3"
        with closing(sqlite3.connect(old_path)) as connection:
            connection.executescript("""
                CREATE TABLE lots(id INTEGER PRIMARY KEY,name TEXT NOT NULL,quantity INTEGER NOT NULL,
                    unit TEXT NOT NULL,expiry TEXT,location TEXT NOT NULL,source TEXT NOT NULL);
                INSERT INTO lots VALUES(42,'牛肉',600000,'g','2026-12-10','冷凍','原庫存');
            """)
        old = Kitchen(old_path)
        old.setup()
        old.setup()
        lot = old.state(today=self.today)["lots"][0]
        self.assertEqual((lot["id"], lot["quantity"], lot["source"]), (42, 600, "原庫存"))
        self.assertEqual((lot["revision"], lot["archived"]), (0, 0))
        self.assertTrue(timestamp().endswith("+08:00"))


if __name__ == "__main__":
    unittest.main()
