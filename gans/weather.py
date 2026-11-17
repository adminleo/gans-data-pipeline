"""Five-day forecasts from OpenWeather, one row per city per forecast slot.

    https://api.openweathermap.org/data/2.5/forecast?lat=&lon=&appid=&units=metric

The endpoint returns a 40-entry list: eight three-hour slots a day for five
days. Each call overlaps the previous one almost completely, which is what makes
the unique key on (city_id, forecast_time) in sql/schema.sql load-bearing rather
than decorative.
"""
from __future__ import annotations

import datetime as dt
import os
import time

import pandas as pd
import requests

FORECAST_URL = "https://api.openweathermap.org/data/2.5/forecast"
PAUSE_SECONDS = 0.5

# Columns kept, and why the rest are dropped:
#   temp, feels_like   — feels_like is the one that predicts whether anyone
#                        actually gets on a scooter; temp alone misses wind chill
#   humidity           — cheap, and separates "cold" from "raw"
#   wind.speed         — a scooter in a gale is a different product
#   rain.3h            — the single strongest signal in the brief, and ABSENT
#                        from the payload on dry slots rather than zero
#   weather[0].main    — coarse label for grouping ("Rain", "Clouds")
# Dropped: pop, clouds.all, visibility, sys.pod, dt_txt (redundant with dt),
#   and the whole `city` block, which repeats the request parameters back.


def _rain_3h(entry: dict) -> float:
    """Rain in the slot, in mm.

    OpenWeather omits the `rain` key entirely when it is not raining — it does
    not send zero. `entry["rain"]["3h"]` therefore raises a KeyError on most
    slots, and `entry.get("rain", {}).get("3h")` returns None, which makes
    "no rain" and "no data" the same value. Dry weather is a measurement, so it
    is recorded as 0.0.
    """
    return float(entry.get("rain", {}).get("3h", 0.0))


def forecast_for_city(lat: float, lon: float, api_key: str,
                      session: requests.Session | None = None) -> pd.DataFrame:
    s = session or requests.Session()
    r = s.get(FORECAST_URL, timeout=30,
              params={"lat": lat, "lon": lon, "appid": api_key, "units": "metric"})
    r.raise_for_status()
    return parse_forecast(r.json())


def parse_forecast(payload: dict) -> pd.DataFrame:
    """Turn the API payload into rows. Separated from the request so the shape
    can be tested without a key and without the network."""
    retrieved = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
    rows = []
    for e in payload.get("list", []):
        main = e.get("main", {})
        weather = (e.get("weather") or [{}])[0]
        rows.append({
            # `dt` is a UTC epoch; dt_txt is the same instant as a string. Using
            # the epoch avoids inheriting the API's formatting choices.
            "forecast_time": dt.datetime.fromtimestamp(e["dt"], dt.timezone.utc)
                               .replace(tzinfo=None),
            "temperature_c": main.get("temp"),
            "feels_like_c": main.get("feels_like"),
            "humidity_pct": main.get("humidity"),
            "wind_speed_ms": (e.get("wind") or {}).get("speed"),
            "rain_mm_3h": _rain_3h(e),
            "condition_main": weather.get("main"),
            "condition_desc": weather.get("description"),
            "retrieved_at": retrieved,
        })
    return pd.DataFrame(rows)


def forecasts(cities: pd.DataFrame, api_key: str | None = None) -> pd.DataFrame:
    """Weather for every city in the frame, keyed by city_id.

    Takes the cities DataFrame produced by the scraper and stored by
    `db.store_cities`, so the coordinates that drive the request are the same
    ones in the database — no second source of truth for where a city is.
    """
    key = api_key or os.environ.get("OPENWEATHER_API_KEY")
    if not key:
        raise RuntimeError(
            "OPENWEATHER_API_KEY is not set. Copy .env.example to .env and "
            "fill it in; the key is never read from the source.")
    session = requests.Session()
    frames = []
    for i, row in enumerate(cities.itertuples()):
        if i:
            time.sleep(PAUSE_SECONDS)
        df = forecast_for_city(float(row.latitude), float(row.longitude), key, session)
        df.insert(0, "city_id", row.city_id)
        frames.append(df)
    return (pd.concat(frames, ignore_index=True) if frames
            else pd.DataFrame(columns=["city_id"]))
