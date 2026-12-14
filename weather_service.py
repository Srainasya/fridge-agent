"""Fetch current OpenWeather conditions and use them to pick a meal."""

from datetime import datetime, timedelta, timezone
from http import HTTPStatus
import json
import math
import os
import unicodedata
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import urlopen

from weather_food import CATEGORIES, recommend_food


OPENWEATHER = "https://api.openweathermap.org"
TAIWAN_PLACES = {
    "臺北市": "Taipei", "新北市": "New Taipei", "基隆市": "Keelung",
    "桃園市": "Taoyuan", "新竹市": "Hsinchu", "新竹縣": "Hsinchu County",
    "苗栗縣": "Miaoli", "臺中市": "Taichung", "彰化縣": "Changhua",
    "南投縣": "Nantou", "雲林縣": "Yunlin County", "嘉義市": "Chiayi",
    "嘉義縣": "Chiayi County", "臺南市": "Tainan", "高雄市": "Kaohsiung",
    "屏東縣": "Pingtung", "宜蘭縣": "Yilan", "花蓮縣": "Hualien",
    "臺東縣": "Taitung", "澎湖縣": "Penghu County", "金門縣": "Kinmen County",
    "連江縣": "Lienchiang County",
}


class WeatherError(Exception):
    def __init__(self, message: str, status: HTTPStatus = HTTPStatus.BAD_REQUEST):
        super().__init__(message)
        self.status = status


def _openweather(path: str, key: str, **params):
    url = f"{OPENWEATHER}{path}?{urlencode({**params, 'appid': key})}"
    try:
        with urlopen(url, timeout=5) as response:
            return json.load(response)
    except HTTPError as error:
        code = error.code
        error.close()
        if code in (401, 403):
            raise WeatherError("OpenWeather 未通過授權，請確認金鑰已啟用並可使用此服務。",
                               HTTPStatus.SERVICE_UNAVAILABLE) from None
        if code == 429:
            raise WeatherError("天氣服務目前查詢次數過多，請稍後再試。", HTTPStatus.SERVICE_UNAVAILABLE) from None
        raise WeatherError("天氣服務暫時無法完成查詢，請稍後再試。", HTTPStatus.BAD_GATEWAY) from None
    except (URLError, OSError):
        raise WeatherError("暫時連不上天氣服務，請檢查網路或稍後再試。", HTTPStatus.SERVICE_UNAVAILABLE) from None
    except ValueError:
        raise WeatherError("天氣服務回傳的資料有誤，請稍後再試。", HTTPStatus.BAD_GATEWAY) from None


def _locate(location: str, key: str) -> tuple[str, float, float]:
    taiwan = location.replace("台", "臺")
    county = next((name for name in (taiwan, taiwan + "市", taiwan + "縣") if name in TAIWAN_PLACES), None)
    query = f"{TAIWAN_PLACES[county]},TW" if county else location
    matches = _openweather("/geo/1.0/direct", key, q=query, limit=1)
    if matches == []:
        raise WeatherError("查不到這個地區。請試試縣市名稱，或輸入英文城市名和國碼，例如 Tokyo,JP。",
                           HTTPStatus.NOT_FOUND)
    try:
        place = matches[0]
        lat, lon = float(place["lat"]), float(place["lon"])
        country = place["country"]
        if not (-90 <= lat <= 90 and -180 <= lon <= 180) or (county and country != "TW"):
            raise ValueError
        names = place.get("local_names") or {}
        name = names.get("zh_tw") or names.get("zh") or place["name"]
        label = county or ", ".join(dict.fromkeys(part for part in (name, place.get("state"), country) if part))
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        raise WeatherError("地區查詢回傳的資料有誤，請稍後再試。", HTTPStatus.BAD_GATEWAY) from None
    return label, lat, lon


def _current_weather(location: str, key: str) -> tuple[dict, bool]:
    label, lat, lon = _locate(location, key)
    data = _openweather("/data/2.5/weather", key, lat=lat, lon=lon, units="metric", lang="zh_tw")
    try:
        condition = data["weather"][0]["description"].strip()
        temperature = float(data["main"]["temp"])
        offset = timezone(timedelta(seconds=data["timezone"]))
        timestamp = datetime.fromtimestamp(data["dt"], tz=offset)
        rainy = any(int(item["id"]) // 100 in (2, 3, 5) for item in data["weather"])
        if not condition or not math.isfinite(temperature):
            raise ValueError
    except (AttributeError, IndexError, KeyError, TypeError, ValueError, OverflowError, OSError):
        raise WeatherError("目前讀不到完整的天氣資料，請稍後再試。", HTTPStatus.BAD_GATEWAY) from None

    weather = {
        "location": label,
        "condition": condition,
        "temperature_c": round(temperature, 1),
        "period": timestamp.strftime("天氣資料時間 %m/%d %H:%M（當地）"),
        "source": "OpenWeather",
    }
    return weather, rainy


def weather_food(location: object, category: object) -> dict:
    if not isinstance(location, str):
        raise WeatherError("請輸入要查詢的地區。")
    location = " ".join(unicodedata.normalize("NFKC", location).split())
    if not 1 <= len(location) <= 60 or not any(character.isalnum() for character in location):
        raise WeatherError("請輸入 1 至 60 字的地區名稱，例如臺北市。")
    if not isinstance(category, str) or category not in CATEGORIES:
        raise WeatherError("請選擇食物類別。")
    key = os.getenv("OPENWEATHER_API_KEY", "").strip()
    if not key:
        raise WeatherError("尚未設定 OpenWeather API 金鑰。請在專案的 .env 設定 OPENWEATHER_API_KEY 後重新啟動。",
                           HTTPStatus.SERVICE_UNAVAILABLE)

    weather, rainy = _current_weather(location, key)
    recommendations = recommend_food(category, temperature_c=weather["temperature_c"], rainy=rainy)
    return {"category": category, "weather": weather, "recommendations": recommendations}
