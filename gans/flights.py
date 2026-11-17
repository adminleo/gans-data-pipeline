"""Arrivals for tomorrow, from AeroDataBox via RapidAPI.

Two constraints from the API shape the whole module:

1. The arrivals endpoint accepts a window of **at most 12 hours**. "Tomorrow"
   is 24, so every day needs two calls and their results concatenated. A single
   call spanning midnight to midnight returns 400, and the obvious fix — asking
   for the first 12 hours and assuming the rest looks similar — loses every
   afternoon arrival, which is most of them.
2. Airports are addressed by ICAO, not by city. The mapping is small, slow to
   change and worth pinning in code rather than resolved by a search endpoint
   on every run.
"""
from __future__ import annotations

import datetime as dt
import os
import time

import pandas as pd
import requests

HOST = "aerodatabox.p.rapidapi.com"
BASE = f"https://{HOST}/flights/airports/icao"
PAUSE_SECONDS = 0.5

# City -> primary airport. Berlin has one since Tegel closed; Munich one;
# Hamburg one. A city with several (London, New York) needs a list here, and
# the loader keys on (airport, flight, arrival) rather than on city so adding
# them changes this table only.
CITY_AIRPORTS: dict[str, list[str]] = {
    "Berlin": ["EDDB"],     # Brandenburg
    "Hamburg": ["EDDH"],
    "Munich": ["EDDM"],
}


def tomorrow_windows(today: dt.date | None = None) -> list[tuple[str, str]]:
    """The two 12-hour windows covering tomorrow, in the API's local format.

    `%Y-%m-%dT%H:%M` — the endpoint rejects seconds and rejects a 'Z' suffix,
    and it interprets the times as local to the airport, which is why no
    timezone conversion happens here.
    """
    day = (today or dt.date.today()) + dt.timedelta(days=1)
    d = day.isoformat()
    return [(f"{d}T00:00", f"{d}T11:59"), (f"{d}T12:00", f"{d}T23:59")]


def parse_arrivals(payload: dict, airport_icao: str) -> pd.DataFrame:
    """Rows from one window's payload.

    Separated from the request so the parsing is testable without the
    instructor's key.
    """
    retrieved = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
    rows = []
    for f in payload.get("arrivals", []):
        arrival = f.get("arrival") or {}
        # `scheduledTime` is an object with `local` and `utc`; older responses
        # used a bare string. Both are handled because the fixture set contains
        # both and a KeyError here would lose a whole window.
        sched = arrival.get("scheduledTime") or arrival.get("scheduledTimeLocal")
        if isinstance(sched, dict):
            sched = sched.get("local") or sched.get("utc")
        rows.append({
            "airport_icao": airport_icao,
            "flight_number": f.get("number"),
            "departure_icao": ((f.get("departure") or {}).get("airport") or {}).get("icao"),
            "scheduled_arrival": _to_datetime(sched),
            "retrieved_at": retrieved,
        })
    return pd.DataFrame(rows)


def _to_datetime(value) -> dt.datetime | None:
    """Parse the API's timestamps, which arrive as '2026-11-18 07:35+01:00'.

    Stored naive-local, matching `scheduled_arrival DATETIME` in the schema: an
    arrival board is read in airport-local time, and a column mixing offsets
    would make "arrivals between 8 and 9" unanswerable without knowing each
    airport's offset on that date.
    """
    if not value:
        return None
    s = str(value).strip().replace(" ", "T", 1)
    try:
        return dt.datetime.fromisoformat(s).replace(tzinfo=None)
    except ValueError:
        for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S"):
            try:
                return dt.datetime.strptime(s[:19], fmt)
            except ValueError:
                continue
    return None


def arrivals_for_airport(icao: str, api_key: str,
                         today: dt.date | None = None,
                         session: requests.Session | None = None) -> pd.DataFrame:
    s = session or requests.Session()
    headers = {"x-rapidapi-host": HOST, "x-rapidapi-key": api_key}
    params = {"withLeg": "true", "withCancelled": "false",
              "withCodeshared": "false", "withCargo": "false",
              "withPrivate": "false", "withLocation": "false"}
    frames = []
    for i, (start, end) in enumerate(tomorrow_windows(today)):
        if i:
            time.sleep(PAUSE_SECONDS)
        r = s.get(f"{BASE}/{icao}/{start}/{end}", headers=headers,
                  params=params, timeout=30)
        r.raise_for_status()
        frames.append(parse_arrivals(r.json(), icao))
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def arrivals(cities: pd.DataFrame, api_key: str | None = None,
             today: dt.date | None = None) -> pd.DataFrame:
    """Tomorrow's arrivals for every city in the frame that has an airport."""
    key = api_key or os.environ.get("RAPIDAPI_KEY")
    if not key:
        raise RuntimeError(
            "RAPIDAPI_KEY is not set. The course supplies this key through the "
            "instructor; put it in .env, which is gitignored.")
    session = requests.Session()
    frames = []
    for row in cities.itertuples():
        for icao in CITY_AIRPORTS.get(row.city, []):
            df = arrivals_for_airport(icao, key, today, session)
            if not df.empty:
                df.insert(0, "city_id", row.city_id)
                frames.append(df)
    if not frames:
        return pd.DataFrame(columns=["city_id", "airport_icao", "flight_number",
                                     "departure_icao", "scheduled_arrival",
                                     "retrieved_at"])
    out = pd.concat(frames, ignore_index=True)
    # The same flight can appear in both windows when its schedule shifts across
    # the boundary, so de-duplicate on the database's own key before loading —
    # otherwise the upsert does it one round trip later and the row count logged
    # by the run is wrong.
    return out.drop_duplicates(["airport_icao", "flight_number", "scheduled_arrival"])
