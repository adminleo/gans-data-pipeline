# Gans — an automated data pipeline

Gans is a (fictional) e-scooter-sharing company that wants to know when its
scooters will be needed: weather keeps people off them, and arriving flights
bring people who need them. This repository is the pipeline that collects the
data — city facts from Wikipedia, weather and arriving flights from APIs — and
loads it into SQL on a schedule.

**All of it is built.** Scraping, weather, flights, the loader and the Cloud
Function entry point. Local and cloud call the same `gans.pipeline.run()`; what
differs is who invokes it and where the connection URL points. The two API keys
go in `.env` and the pipeline reports a missing one by name instead of failing
the run.

| | |
|---|---|
| Cities scraped | Berlin, Hamburg, Munich, plus any slug you pass |
| Store | MySQL 8.4 in Docker, four tables, foreign keys enforced |
| Re-runnable | yes — three consecutive runs leave the row counts unchanged |
| Tests | 38, of which 33 run offline |
| Live page | `docs/` — static, reads the published snapshot |

```bash
docker compose up -d                                   # MySQL on 127.0.0.1:3307
python3 -m venv .venv && ./.venv/bin/pip install -r requirements.txt
cp .env.example .env                                   # fill in API keys later
set -a; . .env; set +a
./.venv/bin/python scripts/run_pipeline.py             # all three sources
./.venv/bin/python scripts/run_pipeline.py --no-flights  # while a key is pending
./.venv/bin/python scripts/run_phase1.py Tokyo Lagos   # cities only, anywhere
./.venv/bin/python -m unittest discover -s tests -v
```

A complete run, all three sources, 24 November 2026:

```json
{ "cities_written": 3, "population_rows": 3,
  "weather_rows": 120, "flight_rows": 676,
  "table_counts": { "cities": 3, "city_population": 3,
                    "weather": 264, "flights": 676 } }
```

676 arrivals at Berlin, Hamburg and Munich for the following day, in two
twelve-hour windows per airport — six API calls in total.

A run with a key missing still loads everything else and says exactly what it
could not reach:

```json
{ "cities_written": 3, "population_rows": 3,
  "weather_error": "RuntimeError: OPENWEATHER_API_KEY is not set. ...",
  "flights_error": "RuntimeError: RAPIDAPI_KEY is not set. ...",
  "table_counts": { "cities": 3, "city_population": 3, "weather": 0, "flights": 0 } }
```

Partial success is the normal state of a pipeline with three sources, so a
weather outage does not cost the day's flight data.

## How it fits together

```
  en.wikipedia.org          OpenWeather              AeroDataBox
  (city facts, scraped)     (5-day forecast)         (arrivals, 2x12h)
          │                        │                        │
          └────────────┬───────────┴────────────┬───────────┘
                       ▼                        ▼
              ┌─────────────────────────────────────────┐
   Cloud      │  gans.pipeline.run()                    │   same function
   Scheduler →│  scrape → fetch → upsert → snapshot     │   runs locally
   04:15 CET  └─────────────────────────────────────────┘   and in the cloud
                       │                        │
                       ▼                        ▼
            Cloud SQL (MySQL 8)         Cloud Storage
            4 tables, no public IP      snapshot.json, public, ~1.6 KB
                                                 │
                                                 ▼
                                    GitHub Pages — the live page
```

**One function, two environments.** `gans/pipeline.py` is called by
`scripts/run_pipeline.py` locally and by `main.py` in the Cloud Function. The
difference is who calls it and what the connection URL points at, so a problem
reproduces on a laptop instead of only in a log.

**The page never touches the database.** The obvious way to show results is a
Streamlit app querying Cloud SQL — which means database credentials inside a
public app and an instance with a public IP, and an instance with a public IP
starts collecting login attempts within days. Instead the pipeline writes about
1.6 KB of JSON to a public bucket at the end of each run, and the page reads
only that. Nothing in the browser holds a credential and the database keeps no
public route.

Two consequences worth naming. The snapshot is written **last**, so it always
describes a finished run — written first, a later failure would leave a
published state that is untrue and a page with no way to tell. And the page
**says when the data is old**: past 36 hours it reports the age instead of
presenting stale numbers as current, because a pipeline that silently stops is
the failure mode that costs you a week.

## The five decisions a reviewer should check

| Decision | Why not the obvious thing |
|---|---|
| `INSERT … ON DUPLICATE KEY UPDATE`, not `to_sql` | all three `if_exists` modes are wrong for a scheduled job: `append` duplicates, `replace` drops the history, `fail` stops the scheduler |
| population keyed on `(city, reference period)` | keyed on scrape time the table went 3 rows → 6 on the second run; the clock had moved, the figures had not |
| two 12-hour windows for arrivals | the endpoint caps a window at 12 h; one midnight-to-midnight call returns 400, and asking for the first half drops every afternoon arrival |
| dry weather stored as `0.0`, not NULL | OpenWeather omits `rain` rather than sending zero — 71 of 120 slots in the first live run — and NULL would merge "it did not rain" with "no reading" |
| a run that writes nothing fails | for three weeks the schedule existed and the tables stayed empty, because no part of the system turned "no rows today" into something a human would see |

Each is asserted in `tests/`, so the reasoning survives a future edit that only
reads the code.

## The population column is not what it looks like

The brief asks for city population as a bonus, and suggests adding a timestamp
because "this information changes over time". Scraping seven cities shows the
harder problem: Wikipedia labels that figure differently on nearly every page,
and dates it differently too.

| city | label in the infobox | population | as of |
|---|---|---:|---|
| Berlin | • City/**State** | 3,596,999 | **2022 census** |
| Hamburg | • City | 1,973,896 | 2024-12-31 |
| Munich | • City | 1,505,036 | 2025-12-31 |
| Tokyo | • **Total** | 14,254,039 | May 2025 |
| São Paulo | • **Municipality** | 11,904,961 | 2025 |
| Lagos | • **Metropolitan city** | 8,048,430 | **2006 census** |
| Reykjavík | • **Capital city** | 138,753 | 2026 |

Six labels for seven cities, and reference years spanning **two decades**. Three
consequences the scraper is built around:

**A hardcoded `• City` returns nothing for four of these seven** — and returns
it as a missing value, not an error. The scraper tries a preference list and,
when it meets a label it has never seen, reports the number together with the
label it found rather than discarding it. That is how Lagos and Reykjavík above
came back at all.

**The narrower figure has to win.** Munich's infobox lists City 1.5 M, Urban
2.6 M and Metro 6.0 M. Taking the first number on the page, or the largest,
reports a metropolitan area as a city — quietly, and off by a factor of four.

**The useful timestamp is Wikipedia's, not ours.** Recording when we scraped
says nothing about the figure; Lagos's number is from 2006 whenever you fetch
it. Both are stored, in separate columns, because they answer different
questions.

## The bug that only a second run reveals

The population table was first keyed on `(city_id, scraped_at)` — the obvious
reading of "add a timestamp". Running the pipeline a second time took it from
3 rows to **6**. Nothing about the cities had changed; only the clock had. Two
identical measurements with different timestamps are noise wearing the costume
of history.

Re-keyed on `(city_id, population_as_of)`, three consecutive runs hold at 3
rows, `first_seen_at` keeps the value the first run wrote, and `last_seen_at`
advances — so a re-run *confirms* a figure, and a genuinely new census arrives
as a new row. Verified in `tests/test_db.py`.

One detail worth stating because it is the same bug in hiding: the key column is
`NOT NULL DEFAULT 'unknown'`. MySQL treats NULLs in a unique key as distinct
from one another, so a city whose infobox carries no date would have kept
appending a row per run — in the one case nobody thinks to test.

## Other decisions

**Coordinates come from the `geo` span, not the DMS string.** Every geotagged
article publishes `<span class="geo">52.52000; 13.40500</span>` in decimal
degrees. Parsing `52°31′12″N 13°24′18″E` instead means four hemisphere letters,
two unicode prime variants, and the pages that print decimals there anyway — for
the same number. Negative values come through correctly, which a DMS parser
manages only if it remembers S and W. São Paulo is in the test suite for that
reason.

**Latitude and longitude are `DECIMAL(9,6)`, not `FLOAT`.** Six decimals is
about 11 cm, far finer than a city centroid needs, and DECIMAL compares exactly.
A FLOAT round-tripping through Python and MySQL can return 52.519999999999996,
and an upsert keyed on coordinates then inserts a duplicate every run.

**Writes are `INSERT ... ON DUPLICATE KEY UPDATE`, not `to_sql`.** All three
`if_exists` options are wrong for a scheduled job: `append` duplicates,
`replace` drops the table and the history with it, `fail` stops the scheduler.
What a pipeline needs — insert what is new, leave what is there — `to_sql` does
not offer.

**The scraper identifies itself and pauses a second between pages.** Wikipedia
asks automated clients for a contactable User-Agent, and a test asserts the one
here has an address in it. The alternative to being throttled is being blocked.

## Layout

```
gans/cities.py        the scraper, and the label variants it is built for
gans/weather.py       OpenWeather 5-day forecast; parsing split from fetching
gans/flights.py       AeroDataBox arrivals, two windows per day
gans/pipeline.py      run() — the one function local and cloud both call
gans/db.py            connection from the environment, upserts, id lookup
main.py               Cloud Function entry point and its deploy command
sql/schema.sql        four tables; the comments carry the design reasoning
scripts/run_pipeline.py  the whole thing, locally
scripts/run_phase1.py    cities only, for scraping any city you name
docker-compose.yml    MySQL 8.4 on port 3307 (3306 is usually taken)
tests/                33 offline, 5 against the running database
```

## Two API shapes that mislead

**OpenWeather omits `rain` instead of sending zero.** On a dry three-hour slot
the key is absent from the payload entirely. `entry["rain"]["3h"]` therefore
raises on most slots, and the usual fix — `.get("rain", {}).get("3h")` — returns
`None`, which stores "it did not rain" and "we have no reading" as the same
value. Dry weather is a measurement; it is recorded as `0.0`, and a test asserts
the column has no missing values.

**AeroDataBox caps an arrivals window at 12 hours.** "Flights arriving
tomorrow" is 24, so a single midnight-to-midnight call returns 400 — and the
tempting repair, asking for the first twelve hours, quietly discards every
afternoon arrival, which is most of them. `tomorrow_windows()` returns the two
windows, with tests for month-end and leap-day rollover and for the format the
endpoint accepts (no seconds, no `Z`).

The same flight can appear in both windows when its schedule shifts across the
boundary, so the frame is de-duplicated on the database's own key before loading
rather than leaving it to the upsert — otherwise the row count a run reports is
larger than what it actually wrote.

## Phase 2: the cloud

`main.py` is the Cloud Function entry point and carries the deploy command.
Three choices in it are worth stating:

`--no-allow-unauthenticated`, because a public HTTP endpoint that writes to your
database and spends your API quota is a bill waiting to happen. Cloud Scheduler
invokes it with a service-account token instead.

`--set-secrets` rather than `--set-env-vars` for the three credentials.
Environment variables are visible to anyone who can describe the function;
Secret Manager versions are not.

`europe-west3` (Frankfurt), in the same region as the Cloud SQL instance. Data
stays in the EU, and a cross-region hop would cost egress and latency on every
row.

The function returns 200 with its summary on partial failure, so the scheduler
does not retry a run that already loaded two of three sources.

## Did it actually run?

Every run reports `rows_today`, counted on `retrieved_at` in the database
rather than on what the run believes it did:

```json
{ "weather_rows": 120, "flight_rows": 681,
  "table_counts": { "weather": 441, "flights": 5624 },
  "rows_today": { "weather": 120, "flights": 682 } }
```

`table_counts` grows forever and therefore cannot tell you that nothing arrived
this morning. `rows_today` can, and both callers act on it: the local runner
exits 1, and the Cloud Function returns 500 so Cloud Scheduler records a failed
attempt.

It exists because of a failure the 200 was hiding. The schedule fires every
morning at 04:15 and the function answers 200 in about ten seconds, which is
all Cloud Scheduler ever sees. Inside that 200, the flights leg had been dying
on a single missing value — `nan can not be used with MySQL` — and losing all
680 rows of the day while the weather leg kept writing. Partial failure
reported in a body nobody reads is indistinguishable from success.

A second lesson, cheaper to learn from someone else: the first version of this
section claimed the pipeline had not run for three weeks. It had. The database
that looked untouched was the Docker container on the laptop
(`MYSQL_HOST=127.0.0.1:3307`), not the Cloud SQL instance the function writes
to. The query was right, the conclusion was wrong, and the mistake was reading
the number without checking which system it described.

Which is why every run now opens with the answer to "written where?":

```json
{ "target": "gans at 127.0.0.1:3307 (local container)", "weather_rows": 120 }
```

Host, port and database name, no credentials. The same code writes to a laptop
container and to Cloud SQL, the difference is one environment variable, and a
row count from the wrong one looks exactly like a measurement.
