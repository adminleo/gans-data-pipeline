"""Run the full pipeline locally — the same function the Cloud Function calls.

    ./.venv/bin/python scripts/run_pipeline.py              # all three sources
    ./.venv/bin/python scripts/run_pipeline.py --no-flights # while the key is pending

Exits 1 when the database holds no rows retrieved today, so a run that wrote
nothing fails instead of printing a tidy summary of nothing. `--no-weather`
together with `--no-flights` switches the check off, because a cities-only run
is not meant to write to those tables.
"""
from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dotenv import load_dotenv  # noqa: E402

load_dotenv()

from gans.pipeline import run  # noqa: E402

if __name__ == "__main__":
    argv = sys.argv[1:]
    slugs = [a for a in argv if not a.startswith("--")]
    wanted_weather = "--no-weather" not in argv
    wanted_flights = "--no-flights" not in argv
    out = run(slugs or None,
              with_weather=wanted_weather,
              with_flights=wanted_flights)
    print(json.dumps(out, indent=2, default=str))

    if wanted_weather or wanted_flights:
        today = out.get("rows_today") or {}
        if sum(today.values()) == 0:
            print("nothing was written today — the run produced no rows",
                  file=sys.stderr)
            sys.exit(1)
