# Gans — an automated data pipeline

Gans is a (fictional) e-scooter-sharing company that wants to know when its
scooters will be needed: weather keeps people off them, and arriving flights
bring people who need them. This repository is the pipeline that collects the
data — city facts from Wikipedia, weather and arriving flights from APIs — and
loads it into SQL on a schedule.

**Phase 1 (local) is built.** Phase 2 moves the same code to Google Cloud
Functions behind Cloud SQL; the loader already sits behind a connection URL read
from the environment, so that step is configuration rather than a rewrite.

| | |
|---|---|
| Cities scraped | Berlin, Hamburg, Munich, plus any slug you pass |
| Store | MySQL 8.4 in Docker, four tables, foreign keys enforced |
| Re-runnable | yes — three consecutive runs leave the row counts unchanged |
| Tests | 20, of which 15 run offline |

```bash
docker compose up -d                                   # MySQL on 127.0.0.1:3307
python3 -m venv .venv && ./.venv/bin/pip install -r requirements.txt
cp .env.example .env                                   # fill in API keys later
set -a; . .env; set +a
./.venv/bin/python scripts/run_phase1.py               # Berlin, Hamburg, Munich
./.venv/bin/python scripts/run_phase1.py Tokyo Lagos   # or anywhere
./.venv/bin/python -m unittest discover -s tests -v
```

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
gans/db.py            connection from the environment, upserts, id lookup
sql/schema.sql        four tables; the comments carry the design reasoning
scripts/run_phase1.py scrape -> load -> print the row counts
docker-compose.yml    MySQL 8.4 on port 3307 (3306 is usually taken)
tests/                15 offline, 5 against the running database
```

## Still to come

Weather (OpenWeatherMap) and arriving flights (AeroDataBox) land in the tables
that already exist for them; both need an API key in `.env`, and neither key is
in this repository or its history. Phase 2 deploys the same functions to GCP.
