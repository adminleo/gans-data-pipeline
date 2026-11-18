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
