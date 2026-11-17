"""Arrivals parsing and the 12-hour window arithmetic."""
import datetime as dt
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from gans import flights  # noqa: E402


class TestWindows(unittest.TestCase):
    def test_tomorrow_is_covered_by_exactly_two_windows(self):
        """The endpoint rejects anything longer than 12 hours, so a single
        midnight-to-midnight call returns 400 — and asking only for the first
        half silently drops every afternoon arrival."""
        w = flights.tomorrow_windows(dt.date(2026, 11, 17))
        self.assertEqual(w, [("2026-11-18T00:00", "2026-11-18T11:59"),
                             ("2026-11-18T12:00", "2026-11-18T23:59")])

    def test_each_window_is_at_most_twelve_hours(self):
        for start, end in flights.tomorrow_windows(dt.date(2026, 11, 17)):
            a = dt.datetime.fromisoformat(start)
            b = dt.datetime.fromisoformat(end)
            self.assertLessEqual((b - a).total_seconds(), 12 * 3600)

    def test_it_rolls_over_a_month_end(self):
        w = flights.tomorrow_windows(dt.date(2026, 11, 30))
        self.assertTrue(w[0][0].startswith("2026-12-01"))

    def test_it_rolls_over_a_leap_day(self):
        w = flights.tomorrow_windows(dt.date(2028, 2, 28))
        self.assertTrue(w[0][0].startswith("2028-02-29"))

    def test_the_format_carries_no_seconds_and_no_zulu(self):
        start, _ = flights.tomorrow_windows(dt.date(2026, 11, 17))[0]
        self.assertNotIn("Z", start)
        self.assertEqual(len(start), len("2026-11-18T00:00"))


class TestParsing(unittest.TestCase):
    def test_the_modern_nested_timestamp(self):
        payload = {"arrivals": [{
            "number": "LH 1234",
            "departure": {"airport": {"icao": "EDDF"}},
            "arrival": {"scheduledTime": {"local": "2026-11-18 07:35+01:00",
                                          "utc": "2026-11-18 06:35Z"}}}]}
        df = flights.parse_arrivals(payload, "EDDB")
        self.assertEqual(df.loc[0, "scheduled_arrival"],
                         dt.datetime(2026, 11, 18, 7, 35))
        self.assertEqual(df.loc[0, "departure_icao"], "EDDF")

    def test_the_older_flat_timestamp_still_parses(self):
        payload = {"arrivals": [{"number": "LH 1",
                                 "arrival": {"scheduledTimeLocal": "2026-11-18 09:05+01:00"}}]}
        df = flights.parse_arrivals(payload, "EDDM")
        self.assertEqual(df.loc[0, "scheduled_arrival"], dt.datetime(2026, 11, 18, 9, 5))

    def test_a_flight_without_a_departure_airport_survives(self):
        payload = {"arrivals": [{"number": "XX 9",
                                 "arrival": {"scheduledTime": {"local": "2026-11-18 10:00+01:00"}}}]}
        df = flights.parse_arrivals(payload, "EDDH")
        self.assertEqual(len(df), 1)
        self.assertIsNone(df.loc[0, "departure_icao"])

    def test_an_empty_window_is_an_empty_frame(self):
        self.assertTrue(flights.parse_arrivals({"arrivals": []}, "EDDB").empty)
        self.assertTrue(flights.parse_arrivals({}, "EDDB").empty)

    def test_an_unparseable_timestamp_is_none_rather_than_a_crash(self):
        payload = {"arrivals": [{"number": "LH 2",
                                 "arrival": {"scheduledTime": {"local": "not a time"}}}]}
        self.assertIsNone(flights.parse_arrivals(payload, "EDDB").loc[0, "scheduled_arrival"])

    def test_the_key_is_never_taken_from_the_source(self):
        os.environ.pop("RAPIDAPI_KEY", None)
        import pandas as pd
        with self.assertRaises(RuntimeError) as ctx:
            flights.arrivals(pd.DataFrame([{"city_id": 1, "city": "Berlin"}]))
        self.assertIn("RAPIDAPI_KEY", str(ctx.exception))


if __name__ == "__main__":
    unittest.main(verbosity=2)
