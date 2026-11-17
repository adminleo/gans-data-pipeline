"""Scrape the cities and load them into MySQL.

    ./.venv/bin/python scripts/run_phase1.py [City_Slug ...]

Run it as often as you like: the writes are upserts against the unique keys in
sql/schema.sql, so a second run changes nothing.
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dotenv import load_dotenv  # noqa: E402

load_dotenv()

from gans import cities as cities_mod  # noqa: E402
from gans import db  # noqa: E402

DEFAULT = ["Berlin", "Hamburg", "Munich"]


def main(argv: list[str]) -> int:
    slugs = argv[1:] or DEFAULT
    print(f"scraping {len(slugs)} cities: {', '.join(slugs)}")
    df = cities_mod.scrape_cities(slugs)
    print(df[["city", "country", "latitude", "longitude", "population",
              "population_label", "population_as_of"]].to_string(index=False))

    eng = db.engine()
    with_ids = db.store_cities(df, eng)
    n = db.store_population(with_ids, eng)
    print(f"\nwrote {len(with_ids)} cities and {n} population rows")
    print(db.table_counts(eng).to_string(index=False))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
