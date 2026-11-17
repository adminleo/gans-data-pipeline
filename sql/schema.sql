-- Phase 1 data model.
--
-- Four tables: one dimension (cities) and three fact tables that all point at
-- it. The shape is driven by how the data arrives — cities change rarely,
-- weather and flights arrive on a schedule and are never updated afterwards.

CREATE TABLE IF NOT EXISTS cities (
    city_id          INT AUTO_INCREMENT PRIMARY KEY,
    city             VARCHAR(100) NOT NULL,
    country          VARCHAR(100),
    latitude         DECIMAL(9,6),
    longitude        DECIMAL(9,6),
    UNIQUE KEY uq_cities_city (city)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
-- DECIMAL(9,6) and not FLOAT: six decimal places is about 11 cm at the
-- equator, which is far finer than a city centroid needs, and DECIMAL compares
-- exactly. A FLOAT latitude that round-trips through Python and MySQL can come
-- back as 52.519999999999996, so an upsert keyed on coordinates would insert a
-- duplicate every run.

-- Population is a measurement with a date attached, not a property of the
-- city, so it gets its own table rather than a column that silently overwrites.
CREATE TABLE IF NOT EXISTS city_population (
    city_id          INT NOT NULL,
    population_as_of VARCHAR(60) NOT NULL DEFAULT 'unknown',
    population       BIGINT,
    population_label VARCHAR(60),
    first_seen_at    DATETIME NOT NULL,
    last_seen_at     DATETIME NOT NULL,
    PRIMARY KEY (city_id, population_as_of),
    CONSTRAINT fk_pop_city FOREIGN KEY (city_id) REFERENCES cities(city_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
-- The key is (city, reference period), not (city, time of scraping. That
-- distinction was found by running the pipeline twice: keyed on `scraped_at`
-- the table went from 3 rows to 6, because the clock had moved even though
-- Wikipedia still reported the same figure for the same census. Two identical
-- measurements with different timestamps are noise dressed as history.
--
-- Keyed on the reference period a re-run updates `last_seen_at` and the row
-- count holds at 3, while a genuinely new figure — a fresh census, a revised
-- estimate — arrives as a new row. `first_seen_at` then records when we first
-- observed that figure and `last_seen_at` when we last confirmed it, which is
-- the pair a question like "when did this change?" actually needs.
--
-- NOT NULL DEFAULT 'unknown' on the key column is deliberate: MySQL treats
-- NULLs in a unique key as distinct from each other, so a city whose infobox
-- carries no date would append a row on every single run — the same bug,
-- surviving in the one case nobody tests.
-- `population_label` and `population_as_of` are stored, not discarded, because
-- Wikipedia labels this figure differently per city ("City", "City/State",
-- "Total", "Municipality", "Metropolitan city", "Capital city") and dates it
-- differently too — measured range so far: a 2006 census for Lagos against
-- 2026 for Reykjavík. Without those two columns the population column looks
-- comparable across cities and is not.

CREATE TABLE IF NOT EXISTS weather (
    weather_id       BIGINT AUTO_INCREMENT PRIMARY KEY,
    city_id          INT NOT NULL,
    forecast_time    DATETIME NOT NULL,
    temperature_c    DECIMAL(5,2),
    feels_like_c     DECIMAL(5,2),
    humidity_pct     SMALLINT,
    wind_speed_ms    DECIMAL(5,2),
    rain_mm_3h       DECIMAL(6,2),
    condition_main   VARCHAR(40),
    condition_desc   VARCHAR(120),
    retrieved_at     DATETIME NOT NULL,
    UNIQUE KEY uq_weather_city_time (city_id, forecast_time),
    CONSTRAINT fk_weather_city FOREIGN KEY (city_id) REFERENCES cities(city_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
-- The unique key on (city_id, forecast_time) is what makes the pipeline safe to
-- run twice. A forecast API returns overlapping windows on every call, so an
-- unconstrained append duplicates most rows each time the scheduler fires —
-- a table that grows fast and averages wrong.

CREATE TABLE IF NOT EXISTS flights (
    flight_id        BIGINT AUTO_INCREMENT PRIMARY KEY,
    city_id          INT NOT NULL,
    airport_icao     VARCHAR(8),
    flight_number    VARCHAR(16),
    departure_icao   VARCHAR(8),
    scheduled_arrival DATETIME,
    retrieved_at     DATETIME NOT NULL,
    UNIQUE KEY uq_flight (airport_icao, flight_number, scheduled_arrival),
    CONSTRAINT fk_flights_city FOREIGN KEY (city_id) REFERENCES cities(city_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
