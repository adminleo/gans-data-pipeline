"""The whole pipeline as one callable, so local and cloud run the same code.

Phase 2 of the brief moves this to a Cloud Function. The only thing that changes
is who calls `run()` and where the connection string points — which is why the
database URL comes from the environment and the schedule lives outside this
module.
"""
from __future__ import annotations

import os

import pandas as pd

from . import cities as cities_mod
from . import db, flights, snapshot, weather

DEFAULT_CITIES = ["Berlin", "Hamburg", "Munich"]


def run(slugs: list[str] | None = None, *, with_weather: bool = True,
        with_flights: bool = True) -> dict:
    """Scrape, fetch, load. Returns a summary of what was written.

    Weather and flights are switchable because their keys arrive at different
    times — and because a missing key should not stop the cities from loading.
    Partial success is the normal state of a pipeline with three sources.
    """
    slugs = slugs or DEFAULT_CITIES
    eng = db.engine()
    # Named first, because every number below it is only meaningful together
    # with the answer to "written where?".
    summary: dict[str, object] = {"target": db.target(),
                                  "cities_requested": len(slugs)}

    frame = cities_mod.scrape_cities(slugs)
    with_ids = db.store_cities(frame, eng)
    summary["cities_written"] = len(with_ids)
    summary["population_rows"] = db.store_population(with_ids, eng)

    if with_weather:
        try:
            wx = weather.forecasts(with_ids)
            summary["weather_rows"] = db.upsert(
                wx, "weather", eng,
                update_columns=["temperature_c", "feels_like_c", "humidity_pct",
                                "wind_speed_ms", "rain_mm_3h", "condition_main",
                                "condition_desc", "retrieved_at"])
        except Exception as exc:                       # noqa: BLE001
            # Reported, not raised: a weather outage should not cost the day's
            # flight data. The scheduler sees a 200 with a named failure, which
            # is a different signal from "the function crashed".
            summary["weather_error"] = f"{type(exc).__name__}: {exc}"

    if with_flights:
        try:
            fl = flights.arrivals(with_ids)
            summary["flight_rows"] = db.upsert(
                fl, "flights", eng, update_columns=["retrieved_at"])
        except Exception as exc:                       # noqa: BLE001
            summary["flights_error"] = f"{type(exc).__name__}: {exc}"

    summary["table_counts"] = db.table_counts(eng).set_index("table")["rows"].to_dict()
    # The freshness check. Everything above reports what this run attempted;
    # this reports what the database actually holds for today, which is the
    # only number that distinguishes a pipeline that runs from one that is
    # merely deployed. Callers turn it into an exit code or an HTTP status.
    try:
        summary["rows_today"] = db.rows_today(eng)
    except Exception as exc:                           # noqa: BLE001
        summary["rows_today_error"] = f"{type(exc).__name__}: {exc}"

    # The public snapshot is written last, so it always describes a completed
    # run. Writing it first would publish a state that a later failure makes
    # untrue, and a page has no way to tell.
    try:
        summary["snapshot"] = snapshot.publish(snapshot.build(eng))
    except Exception as exc:                           # noqa: BLE001
        summary["snapshot_error"] = f"{type(exc).__name__}: {exc}"

    return summary
