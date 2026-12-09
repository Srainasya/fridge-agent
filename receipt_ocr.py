"""Extract editable receipt and shopping-list rows on the device."""
from __future__ import annotations

import io
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from threading import Lock

from kitchen import ALIASES, INGREDIENTS, UNIT_MAP, KitchenError, amount, clean, public_amount


_OCR_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName System.Runtime.WindowsRuntime
[Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime] | Out-Null
[Windows.Globalization.Language, Windows.Globalization, ContentType=WindowsRuntime] | Out-Null
[Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime] | Out-Null
[Windows.Storage.Streams.IRandomAccessStream, Windows.Storage.Streams, ContentType=WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.SoftwareBitmap, Windows.Graphics.Imaging, ContentType=WindowsRuntime] | Out-Null
[Windows.Media.Ocr.OcrResult, Windows.Foundation, ContentType=WindowsRuntime] | Out-Null
$asTask = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq ('IAsyncOperation' + [char]96 + '1')
} | Select-Object -First 1
function Wait-OcrOperation($operation, [Type]$type) {
    $task = $asTask.MakeGenericMethod($type).Invoke($null, @($operation))
    $task.GetAwaiter().GetResult()
}
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage(
    [Windows.Globalization.Language]::new('zh-Hant-TW'))
if (!$engine) { $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages() }
if (!$engine) { throw 'No Windows OCR language is available.' }
$file = Wait-OcrOperation ([Windows.Storage.StorageFile]::GetFileFromPathAsync($env:FRIDGE_OCR_IMAGE)) ([Windows.Storage.StorageFile])
$stream = Wait-OcrOperation ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
try {
    $decoder = Wait-OcrOperation ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
    $bitmap = Wait-OcrOperation ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
    try {
        $result = Wait-OcrOperation ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
        ConvertTo-Json -InputObject @($result.Lines | ForEach-Object { $_.Text }) -Compress
    } finally { $bitmap.Dispose() }
} finally { $stream.Dispose() }
"""

_CJK = r"\u3400-\u9fff"
_NUMBER = r"(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?"
_CHINESE_DIGITS = "零一二三四五六七八九"
_CHINESE_NUMBER = r"(?:[零〇一二兩两三四五六七八九十百千]+|半)"
_PHOTO_UNITS = {**UNIT_MAP, "颗": ("顆", 1), "个": ("顆", 1), "台斤": ("g", 600), "臺斤": ("g", 600)}
_UNITS = "|".join(re.escape(unit) for unit in sorted(_PHOTO_UNITS, key=len, reverse=True))
_MEASURE = re.compile(rf"(?<![\d.,])({_NUMBER}|{_CHINESE_NUMBER})\s*({_UNITS})(?![a-z])", re.I)
_UNIT_WITHOUT_COUNT = re.compile(rf"(.+?)\s*({_UNITS})", re.I)
_EXACT_MEASURE = re.compile(rf"(.+?)\s*({_NUMBER}|{_CHINESE_NUMBER})\s*({_UNITS})", re.I)
_PACK_MEASURE = re.compile(rf"(?<![\d.,])({_NUMBER}|{_CHINESE_NUMBER})\s*([包盒袋罐瓶把束條条根片朵棵支串杯匙斤])")
_UNCERTAIN = re.compile(rf"(?:[約约~～±<>$]|(?:{_NUMBER}|{_CHINESE_NUMBER})\s*[-–—~至到]\s*)\s*$")
_PACK_BEFORE = re.compile(r"(?<![\d.])([1-9][0-9]?)\s*[包盒袋罐瓶]\s*[×x*]\s*$", re.I)
_PACK_AFTER = re.compile(r"^\s*[×x*]\s*([1-9][0-9]?)\s*[包盒袋罐瓶]", re.I)
_RECEIPT_FIELDS = re.compile(
    r"^(?:交易編號|交易序號|營業人|統編|統一編號|(?:電子|統一)?發票|單價|找零|"
    r"實收|現金|刷卡|折扣|優惠|會員|應付|歡迎|付款|thank\b|total\b|subtotal\b)", re.I
)
_LIST_HEADING = re.compile(
    r"^(?:(?:購買|採買|交易)?日期|交易時間|品名|商品名稱|數量|金額|價格|價錢|備註|總計|合計|小計)"
    r"|^(?:(?:購物|採買|採購|買菜|食材|補貨)?清單|(?:今天|今日|明天|明日)(?:買菜|採買)?|"
    r"(?:週|周|星期)[一二三四五六日天])\s*[:：]?$"
)
_NON_FOOD = re.compile(
    r"衛生紙|廁紙|面紙|紙巾|衛生棉|尿布|垃圾袋|塑膠袋|購物袋|保鮮[膜袋]|"
    r"鋁箔紙|廚房用紙|烘焙紙|咖啡濾紙|清潔劑|洗碗精|洗衣(?:精|粉|球)|肥皂|香皂|"
    r"沐浴(?:乳|露)|洗髮(?:乳|精)|牙膏|牙刷|乾電池"
)
_CROSSED_OUT = re.compile(rf"^(?:[×✕✗✘☒]|[xX]\s*(?=[{_CJK}]))")


def _alias_pattern(alias: str) -> str:
    if alias.isascii():
        return rf"(?<![a-z]){re.escape(alias)}(?![a-z])"
    if len(alias) == 1:
        return rf"(?<![{_CJK}]){re.escape(alias)}(?![{_CJK}])"
    return re.escape(alias)


_FOOD = re.compile("|".join(_alias_pattern(alias) for alias in sorted(ALIASES, key=len, reverse=True)), re.I | re.ASCII)
_NAME = re.compile(rf"[{_CJK}A-Za-z][{_CJK}A-Za-z\s]{{0,34}}")
_SHORT_NAME = re.compile(rf"[{_CJK}]{{2,8}}")
_OCR_LOCK = Lock()
_rapid_engine = None


def _quantity_value(raw: str) -> str | int:
    if raw[0].isascii():
        return raw.replace(",", "")
    if raw == "半":
        return "0.5"
    digits = str.maketrans("〇兩两", "零二二")
    numeral = raw.translate(digits)
    if all(char in _CHINESE_DIGITS for char in numeral):
        return int("".join(str(_CHINESE_DIGITS.index(char)) for char in numeral))

    digit = r"[一二三四五六七八九]"
    if not re.fullmatch(
        rf"(?:{digit}千)?(?:零?{digit}百)?(?:零?{digit}十)?(?:零{digit}|{digit})?|十{digit}?",
        numeral,
    ):
        raise KitchenError("數量需要是明確的數字。")
    if numeral[-1] in _CHINESE_DIGITS and numeral[-2] in "百千":
        raise KitchenError("數量需要是明確的數字。")
    total = 0
    pending = 0
    for char in numeral:
        if char in _CHINESE_DIGITS:
            pending = _CHINESE_DIGITS.index(char)
        else:
            total += (pending or 1) * {"十": 10, "百": 100, "千": 1000}[char]
            pending = 0
    return total + pending


def _compact_photo_text(text: str) -> str:
    return re.sub(rf"(?<=[{_CJK}])\s+(?=[{_CJK}])", "", clean(text))


def _known_unit_without_count(text: str) -> tuple[str, str] | None:
    match = _UNIT_WITHOUT_COUNT.fullmatch(_compact_photo_text(text))
    if match:
        name = ALIASES.get(clean(match[1]).casefold())
        unit, _ = _PHOTO_UNITS[match[2].casefold()]
        if name and INGREDIENTS[name]["unit"] == unit:
            return name, unit
    return None


def receipt_rows(lines: list[str], *, shopping_list: bool | None = None) -> list[dict]:
    """Keep ambiguous amounts blank so the user can check against the package."""
    candidates = []
    has_receipt_fields = False
    for raw in lines:
        line = _compact_photo_text(raw)
        line = re.sub(r"^\d{3,}\s+(?=[^\d])", "", line)
        line = re.sub(r"^\d{1,2}[.)、]\s*(?!\d)", "", line)
        if _RECEIPT_FIELDS.match(line):
            has_receipt_fields = True
        elif line and not (_LIST_HEADING.match(line) or _CROSSED_OUT.match(line)):
            candidates.append(line)
    if shopping_list is None:
        shopping_list = not has_receipt_fields and len(candidates) <= 25

    rows = []
    for line in candidates:
        measures = list(_MEASURE.finditer(line))
        measure = measures[0] if len(measures) == 1 else None
        packs_seen = list(_PACK_MEASURE.finditer(line)) if not measures else []
        observed = measure or (packs_seen[0] if len(packs_seen) == 1 else None)
        prefix = line[:observed.start()] if observed else line
        name_text = _PACK_BEFORE.sub("", _UNCERTAIN.sub("", prefix)).strip(" :-×*")
        if observed and not name_text:
            name_text = line[observed.end():].strip(" :-×*")
        if name_text.startswith("(") and name_text.endswith(")"):
            name_text = name_text[1:-1].strip()
        name_text = re.sub(r"\s*\([^()]*\)\s*$", "", name_text)
        if _NON_FOOD.search(name_text):
            continue
        food = _FOOD.search(name_text)
        missing_count = _known_unit_without_count(line) if not observed else None
        if missing_count:
            name = missing_count[0]
        elif observed and _NAME.fullmatch(name_text) and (not name_text.isascii() or len(name_text) >= 3):
            name = ALIASES.get(name_text.casefold(), name_text)
        elif shopping_list and not observed and _SHORT_NAME.fullmatch(name_text):
            name = ALIASES.get(name_text.casefold(), name_text)
        elif food and (len(food[0]) > 1 or food.start() == 0):
            name = ALIASES[food[0].casefold()]
        else:
            continue
        unit = INGREDIENTS.get(name, {}).get("unit", "")
        quantity = None
        if measure and not _UNCERTAIN.search(line[:measure.start()]):
            parsed_unit, multiplier = _PHOTO_UNITS[measure[2].casefold()]
            before = _PACK_BEFORE.search(line[:measure.start()])
            after = _PACK_AFTER.match(line[measure.end():])
            packs = before or after
            if (not unit or parsed_unit == unit) and not (before and after):
                count = int(packs[1]) if packs else 1
                try:
                    quantity = public_amount(amount(_quantity_value(measure[1]), multiplier * count))
                except KitchenError:
                    pass
                unit = parsed_unit
        row = {"name": name, "quantity": quantity, "unit": unit, "expiry": "", "location": "冷藏"}
        if quantity is None and observed and not _UNCERTAIN.search(prefix):
            row["observed_measure"] = f"{observed[1]} {observed[2]}"
        rows.append(row)
        if len(rows) == 25:
            break
    return rows


def _photo(data: bytes, longest_edge: int):
    from PIL import Image, ImageOps

    try:
        with Image.open(io.BytesIO(data)) as source:
            if source.width * source.height > 30_000_000:
                raise KitchenError("這張照片解析度太高。請裁切到清單範圍後再試。")
            source.draft("RGB", (longest_edge, longest_edge))
            image = ImageOps.exif_transpose(source).convert("RGB")
            image.thumbnail((longest_edge, longest_edge), Image.Resampling.LANCZOS)
            return image
    except KitchenError:
        raise
    except (OSError, ValueError, Image.DecompressionBombError) as error:
        raise KitchenError("無法讀取這張照片。請選擇清晰的 PNG 或 JPG。") from error


def _photo_lines(boxes, texts) -> list[str]:
    """Join horizontally separated text that has the same vertical center."""
    blocks = []
    for box, text in zip(boxes, texts):
        left = min(point[0] for point in box)
        right = max(point[0] for point in box)
        top = min(point[1] for point in box)
        bottom = max(point[1] for point in box)
        blocks.append(((top + bottom) / 2, bottom - top, left, right, text))

    groups = []
    for block in sorted(blocks):
        center, height, _, _, _ = block
        candidates = [
            group for group in groups
            if abs(group[0][0] - center) <= 0.55 * min(group[0][1], height)
        ]
        if candidates:
            min(candidates, key=lambda group: abs(group[0][0] - center)).append(block)
        else:
            groups.append([block])
    lines = []
    for group in groups:
        row = []
        for _, height, left, right, text in sorted(group, key=lambda block: block[2]):
            fragment = clean(text)
            amount_part = _MEASURE.match(fragment) or _PACK_MEASURE.match(fragment)
            if row and amount_part and _NAME.fullmatch(row[-1]) and left - previous_right <= 7 * min(height, previous_height):
                row[-1] += " " + fragment
            else:
                row.append(fragment)
            previous_right, previous_height = right, height
        lines.extend(row)
    return lines


def _retry_blue_quantity(engine, crop, expected: tuple[str, str]) -> str | None:
    import cv2
    import numpy as np

    # Isolate blue pen strokes from neutral ruled lines or paper texture.
    blue_excess = crop[:, :, 0].astype(np.int16) - crop[:, :, 2].astype(np.int16)
    if np.count_nonzero(blue_excess >= 18) < max(12, blue_excess.size * 0.01):
        return None
    ink = np.clip(255 - (blue_excess - 8) * 9, 0, 255).astype(np.uint8)
    readings = []
    for variant in (ink, cv2.erode(ink, np.ones((2, 2), dtype=np.uint8))):
        result = engine(cv2.cvtColor(variant, cv2.COLOR_GRAY2BGR), use_det=False, use_cls=False, use_rec=True)
        if not result.txts or not result.scores or len(result.txts) != 1 or result.scores[0] < 0.70:
            return None
        text = result.txts[0]
        match = _EXACT_MEASURE.fullmatch(_compact_photo_text(text))
        if not match:
            return None
        name = ALIASES.get(clean(match[1]).casefold())
        unit, multiplier = _PHOTO_UNITS[match[3].casefold()]
        if (name, unit) != expected:
            return None
        try:
            quantity = amount(_quantity_value(match[2]), multiplier)
        except KitchenError:
            return None
        readings.append((text, quantity))
    return readings[0][0] if readings[0][1] == readings[1][1] else None


def read_handwritten_receipt(data: bytes) -> list[dict]:
    global _rapid_engine
    import numpy as np
    from rapidocr import LangRec, ModelType, OCRVersion, RapidOCR
    from rapidocr.utils.process_img import get_rotate_crop_image

    image = np.ascontiguousarray(np.asarray(_photo(data, 1920))[:, :, ::-1])
    with _OCR_LOCK:
        if _rapid_engine is None:
            _rapid_engine = RapidOCR(params={
                "Det.ocr_version": OCRVersion.PPOCRV6,
                "Det.model_type": ModelType.SMALL,
                "Det.limit_side_len": 1600,
                "Det.limit_type": "max",
                "Rec.ocr_version": OCRVersion.PPOCRV6,
                "Rec.model_type": ModelType.SMALL,
                "Rec.lang_type": LangRec.CHINESE_CHT,
                "Global.log_level": "warning",
                "EngineConfig.onnxruntime.intra_op_num_threads": 4,
                "EngineConfig.onnxruntime.inter_op_num_threads": 1,
            })
        result = _rapid_engine(image, use_det=True, use_cls=True, use_rec=True)
        if result.boxes is None or result.txts is None:
            return []
        texts = []
        for box, text in zip(result.boxes, result.txts):
            expected = _known_unit_without_count(text)
            if expected:
                crop = get_rotate_crop_image(image, box.copy())
                text = _retry_blue_quantity(_rapid_engine, crop, expected) or text
            texts.append(text)
    return receipt_rows(_photo_lines(result.boxes, texts))


def read_local_receipt(data: bytes) -> list[dict]:
    if os.name != "nt":
        raise KitchenError("這台裝置未提供 Windows 本機辨識。請啟用影像模型、匯入 CSV，或手動登記。")

    powershell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    try:
        with tempfile.TemporaryDirectory(prefix="fridge-ocr-") as directory:
            path = Path(directory) / "receipt.png"
            _photo(data, 2400).save(path, "PNG")
            process = subprocess.run(
                [str(powershell), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", _OCR_SCRIPT],
                env={**os.environ, "FRIDGE_OCR_IMAGE": str(path)},
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, encoding="utf-8", check=True,
                timeout=18, creationflags=subprocess.CREATE_NO_WINDOW,
            )
        lines = json.loads(process.stdout)
    except KitchenError:
        raise
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        raise KitchenError("本機暫時無法讀取這張照片。請重拍清晰收據，或改用 CSV、手動登記。") from error

    rows = receipt_rows(lines)
    if not rows:
        raise KitchenError("照片中沒有找到可核對的食材。請裁切到商品明細、重新拍照，或手動登記。")
    return rows
