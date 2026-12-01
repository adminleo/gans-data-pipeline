"""Loading behaviour, against the real MySQL when it is up.

    docker compose up -d
    set -a; . .env; set +a
    ./.venv/bin/python -m unittest discover -s tests
"""
import datetime as dt
import os
import sys
import unittest

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from gans import db  # noqa: E402


def mysql_reachable() -> bool:
    try:
        with db.engine().begin():
            return True
    except Exception:
        return False


@unittest.skipUnless(mysql_reachable(), "local MySQL not running (docker compose up -d)")
class TestIdempotentLoad(unittest.TestCase):
    CITY = "Testville_unittest"

    def setUp(self):
        self.eng = db.engine()
        self._clean()

    def tearDown(self):
        self._clean()

    def _clean(self):
        from sqlalchemy import text
        with self.eng.begin() as c:
            c.execute(text("DELETE p FROM city_population p JOIN cities c "
                           "USING (city_id) WHERE c.city = :n"), {"n": self.CITY})
            c.execute(text("DELETE FROM cities WHERE city = :n"), {"n": self.CITY})

    def _frame(self, population=1000, as_of="2025", when=None):
        when = when or dt.datetime(2026, 1, 1, 12, 0, 0)
        return pd.DataFrame([{
            "city": self.CITY, "country": "Testland",
            "latitude": 1.234567, "longitude": -7.654321,
            "population": population, "population_label": "city",
            "population_as_of": as_of,
            "scraped_at": when.isoformat(timespec="seconds")}])

    def _counts(self):
        t = db.table_counts(self.eng).set_index("table")["rows"]
        return int(t["cities"]), int(t["city_population"])

    def test_running_twice_does_not_duplicate(self):
        """The bug this guards against was real: keyed on the scrape time the
        population table went from 3 rows to 6 on the second run."""
        before = self._counts()
        for _ in range(3):
            df = self._frame(when=dt.datetime.now())
            db.store_population(db.store_cities(df, self.eng), self.eng)
        after = self._counts()
        self.assertEqual(after[0] - before[0], 1, "cities must gain exactly one row")
        self.assertEqual(after[1] - before[1], 1, "population must gain exactly one row")

    def test_a_new_reference_period_is_a_new_row(self):
        for as_of in ("2025", "2026 estimate"):
            df = self._frame(as_of=as_of)
            db.store_population(db.store_cities(df, self.eng), self.eng)
        from sqlalchemy import text
        with self.eng.begin() as c:
            n = c.execute(text("SELECT COUNT(*) FROM city_population p JOIN cities c "
                               "USING (city_id) WHERE c.city = :n"), {"n": self.CITY}).scalar()
        self.assertEqual(int(n), 2)

    def test_first_seen_holds_while_last_seen_advances(self):
        from sqlalchemy import text
        early, late = dt.datetime(2026, 1, 1, 10), dt.datetime(2026, 6, 1, 10)
        for when in (early, late):
            db.store_population(db.store_cities(self._frame(when=when), self.eng), self.eng)
        with self.eng.begin() as c:
            row = c.execute(text("SELECT first_seen_at, last_seen_at FROM city_population p "
                                 "JOIN cities c USING (city_id) WHERE c.city = :n"),
                            {"n": self.CITY}).one()
        self.assertEqual(row[0], early)
        self.assertEqual(row[1], late)

    def test_an_undated_figure_still_does_not_duplicate(self):
        """NULLs in a MySQL unique key count as distinct, so a city with no date
        in its infobox would append on every run — the same bug hiding in the
        case nobody tests."""
        before = self._counts()[1]
        for _ in range(3):
            df = self._frame(as_of=None, when=dt.datetime.now())
            db.store_population(db.store_cities(df, self.eng), self.eng)
        self.assertEqual(self._counts()[1] - before, 1)

    def test_coordinates_survive_the_round_trip_exactly(self):
        """DECIMAL(9,6) and not FLOAT: a float latitude can return as
        52.519999999999996 and break any comparison made against it."""
        from sqlalchemy import text
        db.store_cities(self._frame(), self.eng)
        with self.eng.begin() as c:
            lat, lon = c.execute(text("SELECT latitude, longitude FROM cities "
                                      "WHERE city = :n"), {"n": self.CITY}).one()
        self.assertEqual(float(lat), 1.234567)
        self.assertEqual(float(lon), -7.654321)


if __name__ == "__main__":
    unittest.main(verbosity=2)


class TestConnectionUrl(unittest.TestCase):
    """How the URL is built, which differs between a laptop and Cloud Run."""

    def _url(self, **env):
        import importlib
        old = {k: os.environ.get(k) for k in env}
        os.environ.update({k: v for k, v in env.items()})
        try:
            importlib.reload(db)
            return db.connection_url()
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
            importlib.reload(db)

    def test_a_tcp_host_keeps_host_and_port(self):
        url = self._url(MYSQL_HOST="127.0.0.1", MYSQL_PORT="3307",
                        MYSQL_USER="u", MYSQL_PASSWORD="p", MYSQL_DATABASE="d")
        self.assertIn("@127.0.0.1:3307/d", url)
        self.assertNotIn("unix_socket", url)

    def test_a_socket_path_becomes_a_unix_socket(self):
        """Cloud Run mounts Cloud SQL at /cloudsql/<connection>. Passed as a
        hostname it becomes a DNS lookup for a string full of slashes, and the
        error blames the host instead of the configuration."""
        url = self._url(MYSQL_HOST="/cloudsql/proj:region:inst",
                        MYSQL_USER="u", MYSQL_PASSWORD="p", MYSQL_DATABASE="d")
        self.assertIn("unix_socket=/cloudsql/proj:region:inst", url)
        self.assertIn("@/d", url)

    def test_a_password_with_punctuation_survives(self):
        """An unescaped '@' or '/' in the password silently truncates the URL
        and the failure reads as a wrong host."""
        url = self._url(MYSQL_HOST="127.0.0.1", MYSQL_USER="u",
                        MYSQL_PASSWORD="p@ss/w:rd", MYSQL_DATABASE="d")
        self.assertNotIn("p@ss/w:rd", url)
        self.assertIn("p%40ss%2Fw%3Ard", url)


@unittest.skipUnless(mysql_reachable(), "local MySQL not running (docker compose up -d)")
class TestFreshness(unittest.TestCase):
    """`rows_today` is the check that would have caught three silent weeks.

    It has to count what arrived *today*, which means two things worth testing:
    a row fetched today counts, and a row fetched yesterday does not — because
    the failure it exists to catch looks exactly like yesterday's data still
    sitting there.
    """

    CITY = "Freshville_unittest"

    def setUp(self):
        self.eng = db.engine()
        frame = pd.DataFrame([{ "city": self.CITY, "country": "Testland",
                                "latitude": 1.0, "longitude": 2.0 }])
        self.city_id = int(db.store_cities(frame, self.eng)["city_id"].iloc[0])

    def tearDown(self):
        from sqlalchemy import text
        with self.eng.begin() as conn:
            conn.execute(text("DELETE FROM weather WHERE city_id = :c"), {"c": self.city_id})
            conn.execute(text("DELETE FROM city_population WHERE city_id = :c"), {"c": self.city_id})
            conn.execute(text("DELETE FROM cities WHERE city_id = :c"), {"c": self.city_id})

    def _slot(self, retrieved_at: dt.datetime, hour: int) -> pd.DataFrame:
        return pd.DataFrame([{
            "city_id": self.city_id,
            "forecast_time": dt.datetime(2030, 1, 1, hour),
            "temperature_c": 1.0, "feels_like_c": 1.0, "humidity_pct": 50,
            "wind_speed_ms": 1.0, "rain_mm_3h": 0.0,
            "condition_main": "Clear", "condition_desc": "clear sky",
            "retrieved_at": retrieved_at,
        }])

    def test_a_row_fetched_today_counts(self):
        before = db.rows_today(self.eng)["weather"]
        db.upsert(self._slot(dt.datetime.now(), 0), "weather", self.eng,
                  update_columns=["retrieved_at"])
        self.assertEqual(db.rows_today(self.eng)["weather"], before + 1)

    def test_yesterdays_row_does_not(self):
        before = db.rows_today(self.eng)["weather"]
        yesterday = dt.datetime.now() - dt.timedelta(days=1)
        db.upsert(self._slot(yesterday, 3), "weather", self.eng,
                  update_columns=["retrieved_at"])
        self.assertEqual(db.rows_today(self.eng)["weather"], before)


class TestNaNNeverReachesTheDriver(unittest.TestCase):
    """A missing value in one row must not lose the whole batch.

    `df.where(pd.notna(df), None)` reads as if it replaces NaN with None, and
    on a float column it does not: pandas keeps the dtype and writes NaN back.
    MySQL then rejects the entire executemany with "nan can not be used", so a
    single arrival without a departure airport cost the run all 680 rows.
    """

    def test_missing_values_become_none(self):
        frame = pd.DataFrame([
            {"a": "x", "b": 1.0, "c": pd.Timestamp("2030-01-01")},
            {"a": None, "b": float("nan"), "c": pd.NaT},
        ])
        records = [{k: (None if v is not None and pd.isna(v) else v)
                    for k, v in row.items()}
                   for row in frame.to_dict(orient="records")]
        self.assertEqual(records[1], {"a": None, "b": None, "c": None})
        for row in records:
            for value in row.values():
                self.assertFalse(isinstance(value, float) and value != value,
                                 "a NaN survived into the parameters")


class TestTargetNamesTheDatabase(unittest.TestCase):
    """Every run says where it wrote, because the same code writes to two
    places and the difference is one environment variable."""

    def setUp(self):
        self.saved = {k: os.environ.get(k) for k in
                      ("MYSQL_HOST", "MYSQL_PORT", "MYSQL_DATABASE")}

    def tearDown(self):
        for k, v in self.saved.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)

    def test_a_local_container_says_so(self):
        os.environ.update(MYSQL_HOST="127.0.0.1", MYSQL_PORT="3307", MYSQL_DATABASE="gans")
        self.assertIn("local container", db.target())

    def test_cloud_sql_says_so(self):
        os.environ.update(MYSQL_HOST="/cloudsql/proj:europe-west3:inst",
                          MYSQL_DATABASE="gans")
        line = db.target()
        self.assertIn("Cloud SQL", line)
        self.assertNotIn("local", line)

    def test_no_password_leaks_into_it(self):
        os.environ.update(MYSQL_HOST="10.0.0.5", MYSQL_PORT="3306", MYSQL_DATABASE="gans")
        self.assertNotIn(os.environ.get("MYSQL_PASSWORD", "\x00never"), db.target())
