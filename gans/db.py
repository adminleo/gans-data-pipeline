"""Getting DataFrames into MySQL, repeatably.

`DataFrame.to_sql` is the obvious tool and it has one shape that does not fit a
scheduled pipeline: every `if_exists` option is wrong for it. "append"
duplicates on the second run, "replace" drops the table and takes the history
with it, and "fail" stops the scheduler. What a pipeline needs is "insert what
is new, leave what is there", which `to_sql` does not offer.

So writes go through `INSERT ... ON DUPLICATE KEY UPDATE` against the unique
keys declared in sql/schema.sql. The result is a pipeline that can run twice in
a minute, or be replayed after a failure, without changing the data.
"""
from __future__ import annotations

import os
from urllib.parse import quote_plus

import pandas as pd
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine


def connection_url() -> str:
    """Read connection details from the environment, never from the source.

    `.env` is gitignored and `.env.example` documents the keys. The password
    reaching this function from an environment variable rather than a literal
    is the difference between a credential and a commit.
    """
    host = os.environ.get("MYSQL_HOST", "127.0.0.1")
    port = os.environ.get("MYSQL_PORT", "3307")
    user = os.environ.get("MYSQL_USER", "gans")
    password = os.environ.get("MYSQL_PASSWORD", "")
    database = os.environ.get("MYSQL_DATABASE", "gans")
    quoted = quote_plus(password)

    # Cloud Run and Cloud Functions reach Cloud SQL through a unix socket
    # mounted at /cloudsql/<instance connection name>, not over TCP. Passing
    # that path as a hostname produces a DNS lookup for a string with slashes
    # in it, and the error names the host rather than the mistake.
    if host.startswith("/"):
        return (f"mysql+pymysql://{user}:{quoted}@/{database}"
                f"?unix_socket={host}&charset=utf8mb4")
    return f"mysql+pymysql://{user}:{quoted}@{host}:{port}/{database}?charset=utf8mb4"


def engine() -> Engine:
    # pool_pre_ping because a scheduled job may reconnect after the server has
    # dropped an idle connection; without it the first statement of the run
    # fails with "MySQL server has gone away" roughly once a day.
    return create_engine(connection_url(), pool_pre_ping=True, future=True)


def upsert(df: pd.DataFrame, table: str, eng: Engine,
           update_columns: list[str] | None = None) -> int:
    """Insert rows, updating the named columns when a unique key already exists.

    Returns the number of rows sent, not the number changed — MySQL's affected
    row count conflates "inserted" with "updated" (it reports 2 for an update),
    so a caller that wants a real count should query it.
    """
    if df.empty:
        return 0
    cols = list(df.columns)
    placeholders = ", ".join(f":{c}" for c in cols)
    collist = ", ".join(f"`{c}`" for c in cols)
    updates = update_columns if update_columns is not None else cols
    # Without an updatable column MySQL rejects the clause, so fall back to a
    # self-assignment, which makes the statement a no-op on conflict.
    if updates:
        setclause = ", ".join(f"`{c}` = VALUES(`{c}`)" for c in updates)
    else:
        setclause = f"`{cols[0]}` = `{cols[0]}`"
    sql = text(f"INSERT INTO `{table}` ({collist}) VALUES ({placeholders}) "
               f"ON DUPLICATE KEY UPDATE {setclause}")
    # `df.where(pd.notna(df), None)` looks like it does this and does not: on a
    # float column pandas keeps the dtype and puts NaN back, so the NaN reaches
    # the driver and MySQL rejects the whole batch with "nan can not be used".
    # One missing value in one row therefore loses every row in the run — which
    # is what happened to the flights leg: some arrivals carry no departure
    # airport. Sanitised per value instead, after the frame is already dicts.
    records = [{k: (None if v is not None and pd.isna(v) else v) for k, v in row.items()}
               for row in df.to_dict(orient="records")]
    with eng.begin() as conn:
        conn.execute(sql, records)
    return len(records)


def store_cities(cities: pd.DataFrame, eng: Engine) -> pd.DataFrame:
    """Write the dimension, then hand back the same cities with their ids.

    The ids have to come back out of the database rather than being generated
    here, because the fact tables reference them and a second run must reuse the
    ids the first run created.
    """
    dim = cities[["city", "country", "latitude", "longitude"]].drop_duplicates("city")
    upsert(dim, "cities", eng, update_columns=["country", "latitude", "longitude"])
    with eng.begin() as conn:
        ids = pd.read_sql(text("SELECT city_id, city FROM cities"), conn)
    return cities.merge(ids, on="city", how="left")


def store_population(cities_with_ids: pd.DataFrame, eng: Engine) -> int:
    """One row per city per reference period, not per scrape.

    See the comment on `city_population` in sql/schema.sql: keyed on the time
    of scraping this table grew by one row per city per run. `last_seen_at` is
    the only column a re-run touches, so re-running confirms a figure instead
    of duplicating it.
    """
    pop = cities_with_ids.dropna(subset=["city_id"]).copy()
    pop["population_as_of"] = pop["population_as_of"].fillna("unknown")
    pop["first_seen_at"] = pop["scraped_at"]
    pop["last_seen_at"] = pop["scraped_at"]
    pop = pop[["city_id", "population_as_of", "population", "population_label",
               "first_seen_at", "last_seen_at"]]
    # first_seen_at is omitted from the update list on purpose: it must keep the
    # value the first run wrote, or "when did we first see this figure?" becomes
    # "when did we last run the pipeline?".
    return upsert(pop, "city_population", eng,
                  update_columns=["population", "population_label", "last_seen_at"])


def target() -> str:
    """Which database a run is about to write to, as a line a human can read.

    Without this the summary is ambiguous in the one way that matters: the same
    code writes to a Docker container on a laptop and to Cloud SQL, and the
    only difference is an environment variable. Reading a row count out of one
    and drawing a conclusion about the other is a mistake that looks exactly
    like a measurement, and it cost this project an article that had to be
    withdrawn an hour before publication.

    No credentials: host, port and database name only.
    """
    host = os.environ.get("MYSQL_HOST", "127.0.0.1")
    name = os.environ.get("MYSQL_DATABASE", "gans")
    if host.startswith("/cloudsql/"):
        return f"{name} via Cloud SQL socket {host.rsplit('/', 1)[-1]}"
    port = os.environ.get("MYSQL_PORT", "3306")
    where = "local container" if host in ("127.0.0.1", "localhost", "::1") else "remote host"
    return f"{name} at {host}:{port} ({where})"


def rows_today(eng: Engine) -> dict[str, int]:
    """How many rows this pipeline wrote today, per source table.

    `table_counts` answers "how much is in there", which grows forever and
    therefore cannot tell you that nothing arrived this morning. This answers
    the only question a daily pipeline has to answer about itself, and it is
    the one the console cannot: did today happen?

    Counted on `retrieved_at`, the time we fetched, not on the forecast or
    arrival time — a run that fetches tomorrow's flights still happened today.
    """
    out: dict[str, int] = {}
    with eng.begin() as conn:
        for t in ("weather", "flights"):
            n = conn.execute(text(
                f"SELECT COUNT(*) FROM `{t}` WHERE DATE(retrieved_at) = CURDATE()")).scalar()
            out[t] = int(n)
    return out


def table_counts(eng: Engine) -> pd.DataFrame:
    rows = []
    with eng.begin() as conn:
        for t in ("cities", "city_population", "weather", "flights"):
            n = conn.execute(text(f"SELECT COUNT(*) FROM `{t}`")).scalar()
            rows.append({"table": t, "rows": int(n)})
    return pd.DataFrame(rows)
