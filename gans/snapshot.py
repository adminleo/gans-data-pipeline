"""Publish a small public snapshot of what the pipeline collected.

The point is to show the result without opening the database. A public Cloud SQL
instance needs credentials in whatever renders the page, and a db-f1-micro with
a public IP starts collecting login attempts within days. So the pipeline writes
a few kilobytes of JSON to a public bucket instead, and the page reads only
that. No credentials in the browser, no open port, and nothing in the snapshot
that is not already public knowledge: city facts from Wikipedia, a weather
forecast, and counts.
"""
from __future__ import annotations

import datetime as dt
import json
import os

import pandas as pd
from sqlalchemy import text
from sqlalchemy.engine import Engine

SCHEMA_VERSION = 1


def build(eng: Engine) -> dict:
    """Read the database down to the handful of numbers worth showing."""
    with eng.begin() as conn:
        cities = pd.read_sql(text("""
            SELECT c.city_id, c.city, c.country, c.latitude, c.longitude,
                   p.population, p.population_label, p.population_as_of
            FROM cities c
            LEFT JOIN city_population p ON p.city_id = c.city_id
            ORDER BY c.city"""), conn)

        # The next 24 hours, which is the window a scooter fleet actually plans
        # against. Aggregated in SQL rather than shipping 40 slots per city:
        # the snapshot is meant to be small enough that a page can fetch it on
        # every load without anyone thinking about caching.
        weather = pd.read_sql(text("""
            SELECT w.city_id,
                   MIN(w.forecast_time)        AS window_from,
                   MAX(w.forecast_time)        AS window_to,
                   COUNT(*)                    AS slots,
                   ROUND(MIN(w.temperature_c), 1) AS temp_min_c,
                   ROUND(MAX(w.temperature_c), 1) AS temp_max_c,
                   ROUND(AVG(w.feels_like_c), 1)  AS feels_like_avg_c,
                   ROUND(SUM(w.rain_mm_3h), 1)    AS rain_mm_total,
                   SUM(w.rain_mm_3h > 0)          AS wet_slots,
                   MAX(w.retrieved_at)            AS retrieved_at
            FROM weather w
            WHERE w.forecast_time >= NOW()
              AND w.forecast_time <  NOW() + INTERVAL 24 HOUR
            GROUP BY w.city_id"""), conn)

        flights = pd.read_sql(text("""
            SELECT city_id, COUNT(*) AS arrivals_tomorrow,
                   MIN(scheduled_arrival) AS first_arrival,
                   MAX(scheduled_arrival) AS last_arrival
            FROM flights
            WHERE DATE(scheduled_arrival) = DATE(NOW() + INTERVAL 1 DAY)
            GROUP BY city_id"""), conn)

        counts = {t: int(conn.execute(text(f"SELECT COUNT(*) FROM `{t}`")).scalar())
                  for t in ("cities", "city_population", "weather", "flights")}

    wx = weather.set_index("city_id").to_dict(orient="index") if not weather.empty else {}
    fl = flights.set_index("city_id").to_dict(orient="index") if not flights.empty else {}

    out_cities = []
    for row in cities.itertuples():
        out_cities.append({
            "city": row.city,
            "country": row.country,
            "latitude": float(row.latitude) if row.latitude is not None else None,
            "longitude": float(row.longitude) if row.longitude is not None else None,
            "population": int(row.population) if pd.notna(row.population) else None,
            # Carried into the snapshot on purpose: Wikipedia labels and dates
            # this figure differently per city, so a page that prints the number
            # alone invites a comparison the data does not support.
            "population_label": row.population_label,
            "population_as_of": row.population_as_of,
            "weather_24h": _clean(wx.get(row.city_id)),
            "flights": _clean(fl.get(row.city_id)),
        })

    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "cities": out_cities,
        "row_counts": counts,
        # Stated rather than left to be inferred from an empty table: a reader
        # should be able to tell "nothing arrived" from "we never asked".
        "sources": {
            "cities": "en.wikipedia.org (scraped)",
            "weather": "OpenWeather 5-day forecast",
            "flights": ("AeroDataBox" if counts["flights"]
                        else "AeroDataBox — no data yet, API key pending"),
        },
    }


def _clean(d: dict | None) -> dict | None:
    """JSON-safe values: numpy scalars and Timestamps do not serialise."""
    if not d:
        return None
    out = {}
    for k, v in d.items():
        if pd.isna(v):
            out[k] = None
        elif isinstance(v, (pd.Timestamp, dt.datetime, dt.date)):
            out[k] = str(v)
        elif hasattr(v, "item"):
            out[k] = v.item()
        else:
            out[k] = v
    return out


def publish(payload: dict) -> str:
    """Write the snapshot wherever this environment can write.

    With `SNAPSHOT_BUCKET` set it goes to Cloud Storage with a short cache
    lifetime, so the page sees a new run within the minute instead of serving
    yesterday's numbers from a CDN for an hour. Without it, it lands next to the
    repository, which is what makes the whole thing testable locally.
    """
    body = json.dumps(payload, indent=2, ensure_ascii=False)
    bucket = os.environ.get("SNAPSHOT_BUCKET")
    if not bucket:
        path = os.environ.get("SNAPSHOT_PATH", "docs/snapshot.json")
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(body + "\n")
        return path

    from google.cloud import storage  # imported here: only the cloud path needs it

    blob = storage.Client().bucket(bucket).blob(
        os.environ.get("SNAPSHOT_OBJECT", "snapshot.json"))
    blob.cache_control = "public, max-age=60"
    blob.upload_from_string(body, content_type="application/json")
    return f"gs://{bucket}/{blob.name}"
