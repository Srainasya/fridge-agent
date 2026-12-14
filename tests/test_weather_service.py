"""Exercise the weather food HTTP route with OpenWeather fixtures."""

from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request, urlopen

from kitchen import Kitchen
from web_demo import DemoServer


class WeatherServiceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        kitchen = Kitchen(Path(temporary.name) / "weather.sqlite3")
        cls.server = DemoServer(0, kitchen, False)
        cls.addClassCleanup(cls.server.server_close)
        thread = Thread(target=cls.server.serve_forever, daemon=True)
        thread.start()
        cls.addClassCleanup(thread.join, 3)
        cls.addClassCleanup(cls.server.shutdown)

    def submit(self, location, category):
        request = Request(
            f"http://127.0.0.1:{self.server.server_port}/api/weather-food",
            data=json.dumps({"location": location, "category": category}).encode(),
            headers={"Content-Type": "application/json"},
        )
        try:
            with urlopen(request, timeout=3) as response:
                return response.status, json.load(response)
        except HTTPError as error:
            with error:
                return error.code, json.load(error)

    def test_local_weather_and_recommendations(self):
        observed = int(datetime(2026, 12, 13, 18, 15, tzinfo=timezone.utc).timestamp())
        places = [{"name": "Taipei", "lat": 25.03, "lon": 121.57, "country": "TW"}]
        dry = {"weather": [{"description": "晴", "id": 800}], "main": {"temp": 23.7},
               "timezone": 8 * 60 * 60, "dt": observed}
        rainy = {**dry, "weather": [{"description": "小雨", "id": 500}]}
        requests = []
        fixtures = iter([places, rainy, places, dry])

        def open_fixture(url, *, timeout):
            requests.append(urlsplit(url))
            self.assertGreater(timeout, 0)
            return io.StringIO(json.dumps(next(fixtures)))

        with patch.dict(os.environ, {"OPENWEATHER_API_KEY": "weather-fixture-private-token"}), \
                patch("weather_service.urlopen", side_effect=open_fixture):
            rainy_status, rainy_result = self.submit("  台北市  ", "dessert")
            dry_status, dry_result = self.submit("台北", "dessert")

        self.assertEqual((rainy_status, dry_status), (200, 200))
        self.assertEqual([request.path for request in requests],
                         ["/geo/1.0/direct", "/data/2.5/weather"] * 2)
        self.assertTrue(all(request.scheme == "https" and request.hostname == "api.openweathermap.org"
                            for request in requests))
        self.assertEqual(parse_qs(requests[0].query)["q"], ["Taipei,TW"])
        self.assertEqual(parse_qs(requests[2].query)["q"], ["Taipei,TW"])
        self.assertEqual(parse_qs(requests[1].query), {
            "lat": ["25.03"], "lon": ["121.57"], "units": ["metric"], "lang": ["zh_tw"],
            "appid": ["weather-fixture-private-token"],
        })
        self.assertEqual(rainy_result["category"], "dessert")
        weather = rainy_result["weather"]
        self.assertEqual((weather["location"], weather["condition"], weather["temperature_c"], weather["source"]),
                         ("臺北市", "小雨", 23.7, "OpenWeather"))
        self.assertIn("12/14 02:15", weather["period"])
        self.assertEqual(len(rainy_result["recommendations"]), 3)
        self.assertNotEqual(rainy_result["recommendations"], dry_result["recommendations"])
        self.assertNotIn("weather-fixture-private-token", json.dumps(rainy_result))

    def test_validation_and_missing_key_skip_provider(self):
        with patch.dict(os.environ, {"OPENWEATHER_API_KEY": ""}), patch("weather_service.urlopen") as upstream:
            self.assertEqual(self.submit("  ", "breakfast")[0], 400)
            self.assertEqual(self.submit("臺北市", ["dessert"])[0], 400)
            status, payload = self.submit("臺北市", "breakfast")
        self.assertEqual(status, 503)
        self.assertIn("OPENWEATHER_API_KEY", payload["error"])
        upstream.assert_not_called()

    def test_provider_does_not_expose_upstream_errors_or_key(self):
        def unauthorized(url, *, timeout):
            raise HTTPError(url, 401, "Invalid key: weather-fixture-private-token", {}, None)

        with patch.dict(os.environ, {"OPENWEATHER_API_KEY": "weather-fixture-private-token"}), \
                patch("weather_service.urlopen", side_effect=unauthorized):
            status, payload = self.submit("臺北市", "breakfast")
        self.assertEqual(status, 503)
        self.assertIn("OpenWeather 未通過授權", payload["error"])
        self.assertNotIn("weather-fixture-private-token", payload["error"])


if __name__ == "__main__":
    unittest.main()
