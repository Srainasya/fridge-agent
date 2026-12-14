import unittest

from weather_food import CATEGORIES, recommend_food


class WeatherFoodRecommendationsTests(unittest.TestCase):
    def test_category_options_have_three_distinct_dishes_with_reasons_in_every_condition(self):
        weather_cases = [(32, False), (16, False), (24, True), (24, False)]
        for category in CATEGORIES:
            for temperature, rainy in weather_cases:
                with self.subTest(category=category, temperature=temperature, rainy=rainy):
                    dishes = recommend_food(category, temperature_c=temperature, rainy=rainy)
                    self.assertEqual(len(dishes), 3)
                    self.assertEqual(len({dish["name"] for dish in dishes}), 3)
                    self.assertTrue(all(dish["reason"] for dish in dishes))

    def test_temperature_boundaries_take_priority_over_rain(self):
        hot = recommend_food("dessert", temperature_c=30, rainy=True)
        cold = recommend_food("dessert", temperature_c=18, rainy=True)
        self.assertEqual(hot[0]["name"], "芒果剉冰")
        self.assertEqual(cold[0]["name"], "熱紅豆湯圓")

    def test_mild_weather_recommendations_change_when_it_rains(self):
        rainy = recommend_food("drink", temperature_c=24, rainy=True)
        dry = recommend_food("drink", temperature_c=24, rainy=False)
        self.assertEqual(rainy[0]["name"], "熱桂花烏龍")
        self.assertEqual(dry[0]["name"], "清香四季春")


if __name__ == "__main__":
    unittest.main()
