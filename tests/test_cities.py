"""The scraping decisions, pinned against the page shapes that caused them.

The fixtures are hand-built minimal infoboxes rather than saved Wikipedia
pages: a real page is 1.7 MB, changes weekly, and would make these tests fail
for reasons that have nothing to do with this code.
"""
import os
import sys
import unittest

import lxml.html

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from gans import cities  # noqa: E402


def page(geo: str, rows: str) -> lxml.html.HtmlElement:
    return lxml.html.fromstring(
        f"""<html><body>
        <span class="geo">{geo}</span>
        <table class="infobox"><tbody>{rows}</tbody></table>
        </body></html>""")


def label_row(label: str, value: str) -> str:
    return (f'<tr><th class="infobox-label">{label}</th>'
            f'<td class="infobox-data">{value}</td></tr>')


def header_row(text: str) -> str:
    return f'<tr><th colspan="2" class="infobox-header">{text}</th></tr>'


class TestCoordinates(unittest.TestCase):
    def test_decimal_pair_is_read_from_the_geo_span(self):
        doc = page("52.52000; 13.40500", "")
        self.assertEqual(cities._coordinates(doc), (52.52, 13.405))

    def test_southern_and_western_hemispheres_keep_their_sign(self):
        """São Paulo. A DMS parser gets this wrong unless it handles S and W."""
        doc = page("-23.550; -46.633", "")
        lat, lon = cities._coordinates(doc)
        self.assertLess(lat, 0)
        self.assertLess(lon, 0)

    def test_a_page_without_coordinates_yields_none_not_zero(self):
        doc = lxml.html.fromstring("<html><body><p>no coords</p></body></html>")
        self.assertEqual(cities._coordinates(doc), (None, None))


class TestPopulationLabels(unittest.TestCase):
    """Four labels across five cities, measured. Each one is a real page."""

    def _pop(self, rows):
        doc = page("1.0; 1.0", rows)
        return cities._population(cities._infobox(doc))

    def test_hamburg_and_munich_use_city(self):
        pop, label, as_of = self._pop(
            header_row("Population (2024-12-31)") + label_row("• City", "1,973,896"))
        self.assertEqual((pop, label, as_of), (1973896, "city", "2024-12-31"))

    def test_berlin_uses_city_slash_state(self):
        pop, label, _ = self._pop(
            header_row("Population (2022 census)") + label_row("• City/State", "3,596,999"))
        self.assertEqual((pop, label), (3596999, "city/state"))

    def test_tokyo_uses_total(self):
        pop, label, _ = self._pop(
            header_row("Population (May 2025)") + label_row("• Total", "14,254,039"))
        self.assertEqual((pop, label), (14254039, "total"))

    def test_sao_paulo_uses_municipality(self):
        pop, label, _ = self._pop(
            header_row("Population (2025)") + label_row("• Municipality", "11,904,961"))
        self.assertEqual((pop, label), (11904961, "municipality"))

    def test_an_unknown_label_is_reported_not_dropped(self):
        """Lagos says "Metropolitan city". Returning None would hide that the
        page had a number and we failed to recognise its name."""
        pop, label, _ = self._pop(
            header_row("Population (2006 census)")
            + label_row("• Metropolitan city", "8,048,430"))
        self.assertEqual(pop, 8048430)
        self.assertEqual(label, "metropolitan city")

    def test_the_narrower_figure_wins_over_the_metro_figure(self):
        """Munich lists City 1.5M, Urban 2.6M and Metro 6.0M. Picking the first
        number on the page, or the largest, reports a metro area as a city."""
        pop, label, _ = self._pop(
            header_row("Population (2025-12-31)")
            + label_row("• City", "1,505,036")
            + label_row("• Urban", "2,606,021")
            + label_row("• Metro", "5,991,144"))
        self.assertEqual((pop, label), (1505036, "city"))

    def test_the_reference_date_comes_from_the_page_not_the_clock(self):
        """Measured range across seven cities: a 2006 census for Lagos against
        2026 for Reykjavík. Recording only the scrape time would present a
        twenty-year spread as one comparable column."""
        _, _, as_of = self._pop(
            header_row("Population (2006 census)[12]")
            + label_row("• Metropolitan city", "8,048,430"))
        self.assertEqual(as_of, "2006 census")

    def test_footnote_markers_do_not_end_up_in_the_number(self):
        pop, _, _ = self._pop(
            header_row("Population (2024)") + label_row("• City", "1,973,896[3]"))
        self.assertEqual(pop, 1973896)


class TestCountry(unittest.TestCase):
    def test_country_is_read_from_its_own_row(self):
        doc = page("1.0; 1.0", label_row("Country", "Germany")
                   + label_row("State", "Berlin"))
        self.assertEqual(cities._country(cities._infobox(doc)), "Germany")

    def test_a_missing_country_is_none(self):
        doc = page("1.0; 1.0", label_row("State", "Bavaria"))
        self.assertIsNone(cities._country(cities._infobox(doc)))


class TestPoliteness(unittest.TestCase):
    def test_the_user_agent_is_contactable(self):
        """Wikipedia blocks anonymous bulk clients. A UA with a way to reach
        the operator is the difference between throttling and a block."""
        ua = cities.HEADERS["User-Agent"]
        self.assertIn("@", ua)
        self.assertNotIn("python-requests/", ua.split()[0])

    def test_there_is_a_pause_between_requests(self):
        self.assertGreaterEqual(cities.PAUSE_SECONDS, 0.5)


if __name__ == "__main__":
    unittest.main(verbosity=2)
