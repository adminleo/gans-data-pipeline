"""Scrape city facts from Wikipedia.

The brief asks for country, latitude and longitude for Berlin, Hamburg and
Munich, then — as a bonus — population, and then cities worldwide. The third
part is where a scraper written against three German pages falls over, so the
selectors here are chosen for what varies between pages rather than for what
the first three happen to share.
"""
from __future__ import annotations

import datetime as dt
import re
import time
from dataclasses import dataclass, asdict

import lxml.html
import pandas as pd
import requests

WIKI = "https://en.wikipedia.org/wiki/{}"

# Wikipedia asks automated clients to identify themselves and to be gentle.
# A contactable UA is the difference between being rate-limited and being
# blocked outright.
HEADERS = {"User-Agent": "GansPipeline/0.1 (course project; leonardo@creativate.tech)"}
PAUSE_SECONDS = 1.0

# The population row is labelled differently on nearly every page. Measured
# across five cities:
#
#     Berlin      -> "City/State"      Hamburg  -> "City"
#     Munich      -> "City"            Tokyo    -> "Total"
#     São Paulo   -> "Municipality"
#
# Four labels for five cities. A scraper hardcoding "City" returns nothing for
# Tokyo and São Paulo — and returns it silently, as a missing value rather than
# an error. The order below is a preference, not a guess: the narrowest
# definition of "the city itself" first, the broader ones only as a fallback,
# so a metro figure never masquerades as a city figure.
POPULATION_LABELS = ("city/state", "city", "municipality", "total", "city proper")


@dataclass(frozen=True)
class City:
    city: str
    country: str | None
    latitude: float | None
    longitude: float | None
    population: int | None
    population_label: str | None
    population_as_of: str | None
    scraped_at: str


def _fetch(slug: str, session: requests.Session | None = None) -> lxml.html.HtmlElement:
    s = session or requests.Session()
    r = s.get(WIKI.format(slug), headers=HEADERS, timeout=30)
    r.raise_for_status()
    return lxml.html.fromstring(r.content)


def _infobox(doc) -> lxml.html.HtmlElement | None:
    boxes = doc.xpath("//table[contains(@class,'infobox')]")
    return boxes[0] if boxes else None


def _text(el) -> str:
    return " ".join(el.text_content().split())


def _coordinates(doc) -> tuple[float | None, float | None]:
    """Read the decimal pair Wikipedia already publishes.

    Every geotagged article carries a `<span class="geo">lat; lon</span>` in
    decimal degrees. Parsing the human-readable DMS string instead
    ("52°31′12″N 13°24′18″E") means handling four hemisphere letters, two
    unicode prime variants and the pages that print decimals there anyway —
    and it produces the same number. Negative values come through correctly,
    which a DMS parser only does if it remembers S and W.
    """
    for span in doc.xpath("//span[@class='geo']"):
        parts = _text(span).split(";")
        if len(parts) == 2:
            try:
                return float(parts[0]), float(parts[1])
            except ValueError:
                continue
    return None, None


def _labelled_rows(infobox) -> list[tuple[str, str, lxml.html.HtmlElement]]:
    out = []
    for tr in infobox.xpath(".//tr"):
        label = tr.xpath(".//th[contains(@class,'infobox-label')]")
        data = tr.xpath(".//td[contains(@class,'infobox-data')]")
        if label and data:
            out.append((_text(label[0]), _text(data[0]), tr))
    return out


def _country(infobox) -> str | None:
    for label, value, _ in _labelled_rows(infobox):
        if label.lower() == "country":
            return value
    return None


def _population(infobox) -> tuple[int | None, str | None, str | None]:
    """The city's own population, the label it was found under, and its date.

    Returns the reference date Wikipedia states — not the time of scraping.
    Those are different facts and only one of them is about the city: Berlin's
    figure is a 2022 census, Hamburg's is 2024-12-31, Munich's 2025-12-31,
    Tokyo's May 2025. Recording only when *we* looked would present four
    different years as one comparable column.
    """
    as_of = None
    rows = infobox.xpath(".//tr")
    for i, tr in enumerate(rows):
        header = _text(tr)
        if not re.match(r"^population\b", header, re.I):
            continue
        # "Population (2022 census)[2]" -> "2022 census"
        m = re.search(r"\(([^)]+)\)", header)
        as_of = m.group(1) if m else None

        # The sub-rows that follow carry the actual numbers, each with its own
        # label. Collect them, then pick by preference rather than by position.
        found: dict[str, int] = {}
        for sub in rows[i + 1:]:
            label = sub.xpath(".//th[contains(@class,'infobox-label')]")
            if not label:
                break
            key = _text(label[0]).lstrip("• ").strip().lower()
            data = sub.xpath(".//td[contains(@class,'infobox-data')]")
            if not data:
                continue
            digits = re.sub(r"\[.*?\]", "", _text(data[0]))
            m = re.search(r"\d[\d,.\s]*\d", digits)
            if not m:
                continue
            try:
                found[key] = int(re.sub(r"[,.\s]", "", m.group(0)))
            except ValueError:
                continue
        for candidate in POPULATION_LABELS:
            if candidate in found:
                return found[candidate], candidate, as_of
        if found:                       # an unforeseen label: report it, do not drop it
            key = next(iter(found))
            return found[key], key, as_of
    return None, None, as_of


def scrape_city(slug: str, session: requests.Session | None = None) -> City:
    doc = _fetch(slug, session)
    infobox = _infobox(doc)
    lat, lon = _coordinates(doc)
    country = _country(infobox) if infobox is not None else None
    pop, pop_label, pop_as_of = (_population(infobox) if infobox is not None
                                 else (None, None, None))
    return City(city=slug.replace("_", " "), country=country,
                latitude=lat, longitude=lon, population=pop,
                population_label=pop_label, population_as_of=pop_as_of,
                scraped_at=dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"))


def scrape_cities(slugs: list[str]) -> pd.DataFrame:
    """One pass over the list, one row per city, one DataFrame out."""
    session = requests.Session()
    rows = []
    for i, slug in enumerate(slugs):
        if i:
            time.sleep(PAUSE_SECONDS)
        rows.append(asdict(scrape_city(slug, session)))
    return pd.DataFrame(rows)
