"""Weather parsing, against the payload shapes OpenWeather actually sends."""
import datetime as dt
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from gans import weather  # noqa: E402


def slot(epoch=1763449200, temp=7.4, rain=None, main="Clouds"):
    e = {"dt": epoch,
         "main": {"temp": temp, "feels_like": temp - 3.1, "humidity": 81},
         "wind": {"speed": 4.6},
         "weather": [{"main": main, "description": main.lower()}]}
    if rain is not None:
        e["rain"] = {"3h": rain}
    return e


class TestRain(unittest.TestCase):
    def test_a_dry_slot_has_no_rain_key_at_all_and_becomes_zero(self):
        """OpenWeather omits `rain` rather than sending 0. The naive
        `entry["rain"]["3h"]` raises on most slots; `.get("rain", {}).get("3h")`
        returns None, which stores "it did not rain" as "we do not know"."""
        e = slot(rain=None)
        self.assertNotIn("rain", e)
        self.assertEqual(weather._rain_3h(e), 0.0)

    def test_a_wet_slot_keeps_its_millimetres(self):
        self.assertAlmostEqual(weather._rain_3h(slot(rain=2.34)), 2.34)

    def test_the_whole_frame_has_no_missing_rain(self):
        df = weather.parse_forecast({"list": [slot(rain=None), slot(rain=1.2),
                                              slot(rain=None)]})
        self.assertEqual(int(df["rain_mm_3h"].isna().sum()), 0)
        self.assertEqual(list(df["rain_mm_3h"]), [0.0, 1.2, 0.0])


class TestShape(unittest.TestCase):
    def test_forecast_time_comes_from_the_epoch_not_the_string(self):
        df = weather.parse_forecast({"list": [slot(epoch=1763449200)]})
        self.assertEqual(df.loc[0, "forecast_time"],
                         dt.datetime(2025, 11, 18, 7, 0))

    def test_an_empty_payload_is_an_empty_frame_not_a_crash(self):
        self.assertTrue(weather.parse_forecast({}).empty)

    def test_missing_subkeys_do_not_raise(self):
        """A slot without `wind` or `weather` happens on sparse responses."""
        df = weather.parse_forecast({"list": [{"dt": 1763449200, "main": {}}]})
        self.assertEqual(len(df), 1)
        self.assertIsNone(df.loc[0, "condition_main"])

    def test_the_key_is_never_taken_from_the_source(self):
        os.environ.pop("OPENWEATHER_API_KEY", None)
        import pandas as pd
        with self.assertRaises(RuntimeError) as ctx:
            weather.forecasts(pd.DataFrame([{"city_id": 1, "latitude": 1.0,
                                             "longitude": 1.0}]))
        self.assertIn("OPENWEATHER_API_KEY", str(ctx.exception))


if __name__ == "__main__":
    unittest.main(verbosity=2)
