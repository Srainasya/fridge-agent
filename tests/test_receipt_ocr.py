from importlib.util import find_spec
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from receipt_ocr import _photo_lines, _retry_blue_quantity, receipt_rows


class ReceiptOcrTests(unittest.TestCase):
    def test_explicit_amounts_are_normalized_without_using_prices_or_receipt_dates(self):
        rows = receipt_rows(["發票 2026-12-07", "嫩 豆 腐 300 g 42",
                             "牛番茄 0.25 kg 50", "牛奶 1,200 mL 79",
                             "雞蛋 2 盒 120", "總計 291 元"])

        self.assertEqual([(row["name"], row["quantity"], row["unit"]) for row in rows],
                         [("豆腐", 300, "g"), ("番茄", 250, "g"),
                          ("牛奶", 1200, "mL"), ("雞蛋", None, "顆")])
        self.assertTrue(all(row["expiry"] == "" for row in rows))

    def test_package_multiplication_and_unconfirmed_quantities(self):
        rows = receipt_rows(["豆腐 2包×300g", "番茄 200g x 3盒",
                             "豬肉 300–500 g", "高麗菜 約 400 g",
                             "菠菜 300 g 200 g", "麵條 2 顆", "芋頭 200 g"])

        self.assertEqual([row["quantity"] for row in rows], [600, 600, None, None, None, None, 200])
        self.assertEqual(rows[-1]["name"], "芋頭")

    def test_photo_boxes_pair_amounts_on_the_same_line_without_using_prices(self):
        def box(x, y):
            return [[x, y], [x + 45, y], [x + 45, y + 20], [x, y + 20]]

        lines = _photo_lines(
            [box(160, 52), box(16, 15), box(270, 52), box(16, 50), box(160, 16), box(270, 16)],
            ["6 顆", "豆腐", "70", "雞蛋", "300 公克", "45"],
        )
        rows = receipt_rows(lines)
        self.assertEqual([(row["name"], row["quantity"], row["unit"]) for row in rows],
                         [("豆腐", 300, "g"), ("雞蛋", 6, "顆")])

    def test_handwritten_counts_and_unsupported_stock_units(self):
        rows = receipt_rows(
            ["週六", "吐司", "3、優格（全家）", "酪梨 兩顆", "十颗雞蛋", "鮮奶油 一百零五克",
             "番茄 十二顆", "豆腐 3盒", "衛生紙 2包", "高麗菜 半公斤"],
            shopping_list=True,
        )
        self.assertEqual([(row["name"], row["quantity"], row["unit"], row.get("observed_measure")) for row in rows],
                         [("吐司", None, "", None), ("優格", None, "", None), ("酪梨", 2, "顆", None),
                          ("雞蛋", 10, "顆", None), ("鮮奶油", 105, "g", None),
                          ("番茄", None, "g", "十二 顆"), ("豆腐", None, "g", "3 盒"),
                          ("高麗菜", 500, "g", None)])
        self.assertIsNone(receipt_rows(["番茄 一百二克"])[0]["quantity"])

    def test_dated_shopping_list_keeps_unfamiliar_names_and_original_measures(self):
        rows = receipt_rows([
            "買菜清單：", "日期：12月8日", "品名 數量", "韭菜一把", "上海青2包",
            "茴香1袋", "水蓮", "半斤油麥菜", "三包芥藍（市場）", "x花椰菜2朵", "廚房紙巾2包", "小計 7 項",
        ])

        self.assertEqual([(row["name"], row["quantity"], row["unit"], row.get("observed_measure")) for row in rows],
                         [("韭菜", None, "", "一 把"), ("上海青", None, "", "2 包"),
                          ("茴香", None, "", "1 袋"), ("水蓮", None, "", None),
                          ("油麥菜", None, "", "半 斤"), ("芥藍", None, "", "三 包")])

    def test_checkout_metadata_and_non_food_do_not_become_ingredients(self):
        rows = receipt_rows([
            "統一發票", "日期 2026-12-08", "商店簡稱", "紙巾100g", "洗衣精1L",
            "芋頭200g", "羅勒2束", "會員 001", "現金 50",
        ])

        self.assertEqual([(row["name"], row["quantity"], row["unit"], row.get("observed_measure")) for row in rows],
                         [("芋頭", 200, "g", None), ("羅勒", None, "", "2 束")])

    def test_visible_supported_unit_without_count_keeps_known_ingredient(self):
        rows = receipt_rows(["雞 蛋 顆", "嫩豆腐 公克", "韭菜一把"])
        self.assertEqual([(row["name"], row["quantity"], row["unit"], row.get("observed_measure")) for row in rows],
                         [("雞蛋", None, "顆", None), ("豆腐", None, "g", None), ("韭菜", None, "", "一 把")])

    @unittest.skipUnless(find_spec("cv2") and find_spec("numpy"), "optional OCR image libraries are not installed")
    def test_blue_ink_retry_requires_two_confident_matching_quantity_readings(self):
        import numpy as np

        crop = np.full((16, 28, 3), 240, dtype=np.uint8)
        crop[4:12, 5:20] = [130, 60, 30]

        def recognition(text, score=0.85):
            return SimpleNamespace(txts=(text,), scores=(score,))

        for second, recovered in ((recognition("雞蛋一顆"), "雞蛋1顆"),
                                  (recognition("雞蛋2顆"), None),
                                  (recognition("雞蛋1顆", 0.69), None),
                                  (recognition("雞蛋1盒"), None),
                                  (recognition("鴨蛋1顆"), None)):
            with self.subTest(second=second):
                engine = Mock(side_effect=[recognition("雞蛋1顆"), second])
                self.assertEqual(_retry_blue_quantity(engine, crop, ("雞蛋", "顆")), recovered)
                self.assertEqual(engine.call_count, 2)
        neutral = np.full(crop.shape, 120, dtype=np.uint8)
        engine = Mock()
        self.assertIsNone(_retry_blue_quantity(engine, neutral, ("雞蛋", "顆")))
        engine.assert_not_called()


if __name__ == "__main__":
    unittest.main()
