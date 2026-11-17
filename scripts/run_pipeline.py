"""Run the full pipeline locally — the same function the Cloud Function calls.

    ./.venv/bin/python scripts/run_pipeline.py              # all three sources
    ./.venv/bin/python scripts/run_pipeline.py --no-flights # while the key is pending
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
    out = run(slugs or None,
              with_weather="--no-weather" not in argv,
              with_flights="--no-flights" not in argv)
    print(json.dumps(out, indent=2, default=str))
