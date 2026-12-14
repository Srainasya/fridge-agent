import json
import os
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from ssl import SSLCertVerificationError, SSLError
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit

import recipe_api
from kitchen import KitchenError


class RecipeApiTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        directory = self.stack.enter_context(tempfile.TemporaryDirectory())
        self.stack.enter_context(patch.dict(os.environ, {
            "PANTRY_RECIPE_PROVIDER": "themealdb",
            "PANTRY_RECIPE_CACHE": str(Path(directory) / "recipes.sqlite3"),
            "THEMEALDB_KEY": "1",
            "PANTRY_LLM": "demo",
        }))
        self.stack.enter_context(patch("recipe_api.urlopen", side_effect=AssertionError("real network forbidden")))
        self.clear_memory()
        self.addCleanup(self.clear_memory)

    @staticmethod
    def clear_memory():
        with recipe_api._CACHE_LOCK:
            recipe_api._CACHE.clear()

    @patch("recipe_api.urlopen")
    def test_transient_timeout_retries_once(self, request):
        response = MagicMock()
        response.__enter__.return_value.read.return_value = b'{"meals": []}'
        request.side_effect = [TimeoutError("temporary"), response]
        self.assertEqual(recipe_api.fetch("filter", i="beef"), {"meals": []})
        self.assertEqual(request.call_count, 2)
        self.assertTrue(all(call.kwargs["timeout"] == 10 for call in request.call_args_list))

    @patch("recipe_api.urlopen", side_effect=URLError(PermissionError("blocked")))
    def test_permission_failure_is_not_retried_or_bypassed(self, request):
        with self.assertRaises(URLError):
            recipe_api.fetch("filter", i="beef")
        request.assert_called_once()

    def test_tls_failures_are_not_retried_with_another_connection(self):
        failures = (SSLError(1, "TLS fixture"), URLError(SSLError(1, "TLS fixture")),
                    SSLCertVerificationError(1, "certificate fixture"),
                    URLError(SSLCertVerificationError(1, "certificate fixture")))
        for error in failures:
            with self.subTest(error=type(error).__name__, reason=type(getattr(error, "reason", error)).__name__):
                with patch("recipe_api.urlopen", side_effect=error) as request, patch("recipe_api.sleep") as sleep:
                    with self.assertRaises(type(error)):
                        recipe_api.fetch("filter", i="beef")
                request.assert_called_once()
                sleep.assert_not_called()

    @patch("recipe_api.fetch")
    def test_empty_ingredient_results_can_use_explicit_name_search(self, fetch):
        fetch.side_effect = [{"meals": []}, {"meals": [{"idMeal": "12345", "strMeal": "Tofu bowl"}]}]
        result = recipe_api.search("豆腐")
        self.assertTrue(result["live"])
        self.assertEqual(result["search_mode"], "recipe_name")
        self.assertIn("菜名", result["message"])
        self.assertEqual(fetch.call_args_list[1].kwargs, {"s": "tofu"})

    @patch("recipe_api.fetch", return_value={"error": "bad response"})
    def test_malformed_response_is_not_a_zero_match(self, fetch):
        result = recipe_api.search("牛肉")
        self.assertFalse(result["live"])
        self.assertEqual(result["error_code"], "invalid_response")

    @patch("recipe_api.fetch")
    def test_public_search_does_not_repeat_private_recipe_names(self, fetch):
        fetch.return_value = {"meals": [
            {"idMeal": "12345", "strMeal": "海陸空全餐"},
            {"idMeal": "52912", "strMeal": "Public beef stew"},
        ]}
        result = recipe_api.search("牛肉", "themealdb")
        self.assertEqual([row["name"] for row in result["results"]], ["Public beef stew"])

    @patch("recipe_api.fetch")
    def test_chinese_beef_search_uses_api_vocabulary(self, fetch):
        fetch.return_value = {"meals": [{"idMeal": "52912", "strMeal": "Beef meal"}]}
        result = recipe_api.search("牛肉", "themealdb")
        fetch.assert_called_once_with("filter", i="beef")
        self.assertTrue(result["live"])
        self.assertTrue(result["matches_query"])
        self.assertEqual(result["results"][0]["source"], "TheMealDB")
        self.assertNotIn("recipe", result["results"][0])

    @patch("kitchen.fallback_catalog", side_effect=AssertionError("private recipes must stay private"))
    @patch("recipe_api.fetch")
    def test_empty_and_invalid_search_results_do_not_copy_private_dinner(self, fetch, catalog):
        for meals in (None, [], "invalid", {}, [None, {}],
                      [{"idMeal": "123", "strMeal": "  "}],
                      [{"idMeal": "bad-id", "strMeal": "Invalid"}]):
            with self.subTest(meals=meals):
                fetch.return_value = {"meals": meals}
                result = recipe_api.search("牛肉", "themealdb")
                self.assertFalse(result["live"])
                self.assertFalse(result["matches_query"])
                self.assertEqual(result["source"], "TheMealDB")
                self.assertEqual(result["results"], [])
                self.assertIn("TheMealDB", result["message"])
                self.assertIn("上方「我家的私房菜」", result["message"])
        catalog.assert_not_called()

    @patch("kitchen.fallback_catalog", side_effect=AssertionError("private recipes must stay private"))
    @patch("recipe_api.fetch", side_effect=URLError("offline"))
    def test_offline_search_reports_public_service_unavailable(self, fetch, catalog):
        result = recipe_api.search("牛肉", "themealdb")
        self.assertFalse(result["live"])
        self.assertEqual(result["results"], [])
        self.assertEqual(result["source"], "TheMealDB")
        self.assertIn("連線", result["message"])
        self.assertIn("上方「我家的私房菜」", result["message"])
        catalog.assert_not_called()

    @patch("kitchen.fallback_catalog", side_effect=AssertionError("private recipes must stay private"))
    @patch("recipe_api.fetch")
    def test_unknown_ingredient_does_not_invent_public_recipes(self, fetch, catalog):
        result = recipe_api.search("測試用未知食材", "themealdb")
        fetch.assert_not_called()
        catalog.assert_not_called()
        self.assertFalse(result["live"])
        self.assertFalse(result["matches_query"])
        self.assertEqual(result["results"], [])
        self.assertEqual(result["error_code"], "unsupported_query")
        self.assertIn("測試用未知食材", result["message"])
        self.assertIn("更換食材", result["message"])

    @patch.dict(os.environ, {"PANTRY_LLM": "azure"})
    @patch("recipe_api.fetch")
    @patch("recipe_translation.get_themealdb_ingredients", return_value=["tofu"])
    @patch("recipe_translation.translate_with_ai", return_value="imaginary ingredient")
    def test_unlisted_ai_translation_does_not_query_recipe_provider(self, translator, directory, fetch):
        result = recipe_api.search("測試用未知食材", "themealdb")
        self.assertEqual(result["error_code"], "unsupported_query")
        self.assertEqual(result["results"], [])
        translator.assert_awaited_once()
        directory.assert_called_once()
        fetch.assert_not_called()

    @patch.dict(os.environ, {"PANTRY_LLM": "azure"})
    @patch("recipe_api.fetch", return_value={"meals": None})
    @patch("recipe_translation.get_themealdb_ingredients", return_value=["dragon fruit"])
    @patch("recipe_translation.translate_with_ai", return_value="dragon fruit")
    def test_verified_ai_translation_keeps_the_normal_recipe_search(self, translator, directory, fetch):
        result = recipe_api.search("測試用陌生食材", "themealdb")
        self.assertEqual(result["error_code"], "no_results")
        fetch.assert_any_call("filter", i="dragon_fruit")
        fetch.assert_any_call("search", s="dragon fruit")

    @patch.dict(os.environ, {"PANTRY_LLM": "azure"})
    @patch("recipe_api.fetch")
    @patch("recipe_translation.get_themealdb_ingredients", side_effect=URLError("offline"))
    def test_failed_ingredient_directory_is_reported_as_unavailable(self, directory, fetch):
        result = recipe_api.search("測試用未知食材", "themealdb")
        self.assertEqual(result["error_code"], "translation_failed")
        fetch.assert_not_called()

    @patch("recipe_api.fetch", side_effect=URLError("offline"))
    def test_unavailable_api_offers_encoded_search_link_separately(self, fetch):
        result = recipe_api.search("牛肉", "themealdb")
        self.assertEqual(result["results"], [])
        link = result["search_links"][0]
        self.assertEqual(link["name"], "搜尋公開食譜")
        parsed = urlsplit(link["url"])
        self.assertEqual(parsed.scheme, "https")
        self.assertEqual(parsed.netloc, "www.google.com")
        self.assertEqual(parsed.path, "/search")
        self.assertEqual(parse_qs(parsed.query), {"q": ["牛肉 食譜"]})
        self.assertNotIn("牛肉", parsed.query)

    @patch("recipe_api.fetch")
    def test_mixed_search_payload_skips_invalid_rows(self, fetch):
        fetch.return_value = {"meals": [
            None, {"idMeal": "x", "strMeal": "Invalid"},
            {"idMeal": "52912", "strMeal": "Beef meal"},
            {"idMeal": "52912", "strMeal": "Duplicate"},
        ]}
        result = recipe_api.search("牛肉", "themealdb")
        self.assertTrue(result["live"])
        self.assertEqual(len(result["results"]), 1)

    @patch("recipe_api.fetch")
    def test_details_include_original_instructions_and_source(self, fetch):
        fetch.return_value = {"meals": [{
            "strMeal": "Beef meal", "strIngredient1": "Beef", "strMeasure1": "200g",
            "strInstructions": "Prepare ingredients.\r\nCook fully.",
            "strSource": "https://example.org/beef-recipe",
        }]}
        result = recipe_api.lookup("52912")
        self.assertEqual(result["steps"], ["Prepare ingredients.", "Cook fully."])
        self.assertEqual(result["source_url"], "https://example.org/beef-recipe")
        self.assertEqual(result["source"], "TheMealDB")

    @patch("recipe_api.fetch")
    def test_invalid_details_report_unavailable(self, fetch):
        for meals in (None, [], "invalid", {}, [None]):
            with self.subTest(meals=meals):
                fetch.return_value = {"meals": meals}
                with self.assertRaises(KitchenError):
                    recipe_api.lookup("52912")

    def test_public_test_key_can_offer_browser_recovery_after_connection_failure(self):
        failures = (URLError("offline fixture"), TimeoutError("timeout fixture"),
                    ConnectionResetError(10054, "reset fixture"),
                    *[HTTPError("https://www.themealdb.com", status, "Unavailable", None, None)
                      for status in (500, 502, 503, 504)])
        for error in failures:
            with self.subTest(error=type(error).__name__):
                if isinstance(error, HTTPError):
                    self.addCleanup(error.close)
                with patch("recipe_api.fetch", side_effect=error):
                    result = recipe_api.search("牛肉")
                self.assertFalse(result["live"])
                self.assertEqual(result["results"], [])
                self.assertTrue(result.get("browser_fallback"))
                self.assertEqual(result["browser_fallback"], {"search_term": "beef", "key": "1"})
                self.assertIn(result["error_code"], {"network", "timeout", "service"})

    def test_private_api_key_is_never_exposed_as_browser_recovery_information(self):
        private_key = "private-fixture-key-never-expose"
        os.environ["THEMEALDB_KEY"] = private_key
        with patch("recipe_api.fetch", side_effect=URLError("offline fixture")):
            result = recipe_api.search("牛肉")
        self.assertFalse(result.get("browser_fallback"))
        self.assertNotIn(private_key, json.dumps(result, ensure_ascii=False))

    def test_actual_zero_results_do_not_offer_browser_recovery(self):
        with patch("recipe_api.fetch", return_value={"meals": None}):
            result = recipe_api.search("牛肉")
        self.assertEqual(result["error_code"], "no_results")
        self.assertEqual(result["results"], [])
        self.assertFalse(result.get("browser_fallback"))

    def test_auth_quota_and_invalid_response_are_not_connection_recovery_cases(self):
        failures = tuple(HTTPError("https://www.themealdb.com", status, "Unavailable", None, None)
                         for status in (400, 401, 402, 403, 404, 429))
        for error in failures:
            with self.subTest(status=error.code):
                self.addCleanup(error.close)
                with patch("recipe_api.fetch", side_effect=error):
                    self.assertFalse(recipe_api.search("牛肉").get("browser_fallback"))
        with patch("recipe_api.fetch", return_value={"error": "malformed fixture"}):
            self.assertFalse(recipe_api.search("牛肉").get("browser_fallback"))

    def test_permission_and_certificate_failures_never_offer_browser_recovery(self):
        failures = (PermissionError("blocked fixture"), URLError(PermissionError("blocked fixture")),
                    URLError(OSError(10013, "network blocked fixture")),
                    SSLError(1, "TLS fixture"), URLError(SSLError(1, "TLS fixture")),
                    SSLCertVerificationError(1, "certificate fixture"),
                    URLError(SSLCertVerificationError(1, "certificate fixture")))
        for error in failures:
            with self.subTest(error=type(error).__name__, reason=type(getattr(error, "reason", error)).__name__):
                with patch("recipe_api.fetch", side_effect=error):
                    result = recipe_api.search("牛肉")
                self.assertFalse(result.get("browser_fallback"))

    def test_public_detail_connection_error_carries_only_public_recovery_information(self):
        with patch("recipe_api.fetch", side_effect=URLError("offline fixture")):
            with self.assertRaises(KitchenError) as failure:
                recipe_api.lookup("52912")
        self.assertEqual(getattr(failure.exception, "browser_fallback", None), {"meal_id": "52912", "key": "1"})

    def test_detail_recovery_does_not_expose_private_keys_or_bypass_security_errors(self):
        private_key = "private-detail-fixture-key"
        os.environ["THEMEALDB_KEY"] = private_key
        with patch("recipe_api.fetch", side_effect=URLError("offline fixture")):
            with self.assertRaises(KitchenError) as failure:
                recipe_api.lookup("52912")
        self.assertFalse(getattr(failure.exception, "browser_fallback", None))
        self.assertNotIn(private_key, str(failure.exception))

        os.environ["THEMEALDB_KEY"] = "1"
        failures = (PermissionError("blocked fixture"), URLError(PermissionError("blocked fixture")),
                    URLError(OSError(10013, "network blocked fixture")),
                    SSLError(1, "TLS fixture"), URLError(SSLError(1, "TLS fixture")),
                    SSLCertVerificationError(1, "certificate fixture"),
                    URLError(SSLCertVerificationError(1, "certificate fixture")))
        for error in failures:
            with self.subTest(error=type(error).__name__, reason=type(getattr(error, "reason", error)).__name__):
                with patch("recipe_api.fetch", side_effect=error):
                    with self.assertRaises(KitchenError) as failure:
                        recipe_api.lookup("52912")
                self.assertFalse(getattr(failure.exception, "browser_fallback", None))

    def test_parse_and_application_errors_never_offer_browser_recovery(self):
        failures = (ValueError("parse fixture"), json.JSONDecodeError("invalid JSON fixture", "not json", 0),
                    KitchenError("application fixture"))
        for error in failures:
            with self.subTest(error=type(error).__name__):
                with patch("recipe_api.fetch", side_effect=error):
                    result = recipe_api.search("牛肉")
                    with self.assertRaises(KitchenError) as failure:
                        recipe_api.lookup("52912")
                self.assertFalse(result.get("browser_fallback"))
                self.assertFalse(getattr(failure.exception, "browser_fallback", None))


if __name__ == "__main__":
    unittest.main()
