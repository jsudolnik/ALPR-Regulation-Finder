"""Offline tests. Run with: python -m unittest discover tests"""

import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

import app as web
import cameras
import places
import research


def city(name, country="US", admin1=None):
    return max(
        (c for c in places.CITIES if c.name == name and c.country == country and admin1 in (None, c.admin1)),
        key=lambda c: c.population,
    )


def text(value, *urls):
    return NS(type="text", text=value, citations=[NS(url=u, title=u) for u in urls])


class Ratings(unittest.TestCase):
    def test_boundaries(self):
        labels = [cameras.rate(n)["label"] for n in (0, 10, 11, 150, 151)]
        self.assertEqual(labels, ["Good", "Good", "Questionable", "Questionable", "Unconstitutional"])


class Cameras(unittest.TestCase):
    def test_radius(self):
        store = cameras.CameraStore()
        # One degree of latitude is about 69.1 miles, so 10 miles is about 0.1447 degrees.
        store.rows = [(1, 32.0, -117.0, "", ""), (2, 32.144, -117.0, "", ""), (3, 32.146, -117.0, "", "")]
        self.assertEqual([r[0] for r in store.near(32.0, -117.0)], [1, 2])

    def test_radius_across_the_date_line(self):
        store = cameras.CameraStore()
        store.rows = [(1, 0.0, -179.95, "", "")]
        self.assertEqual(len(store.near(0.0, 179.95)), 1)

    def test_small_download_is_rejected(self):
        with self.assertRaises(ValueError):
            cameras.CameraStore()._use("1|2|3||\n", 0)

    def test_parse_skips_bad_rows_and_reads_quotes(self):
        rows = cameras.parse('<html>\n5|1.5|2.5|"Neology, Inc."|City\n6|x|2||\n')
        self.assertEqual(rows, [(5, 1.5, 2.5, "Neology, Inc.", "City")])


class Places(unittest.TestCase):
    def result(self, **changes):
        return {
            "lat": "32.7", "lon": "-117.1", "display_name": "1 Main Street, A, B, C", "name": "",
            "addresstype": "place", "category": "place", "boundingbox": ["0", "0", "0", "0"],
            "address": {"country_code": "us", "state": "California", "country": "United States"},
        } | changes

    def test_address_is_rated_by_its_city(self):
        address = {"house_number": "1", "road": "Main Street", "city": "San Diego", "state": "California", "country_code": "us"}
        place = places.to_place(self.result(address=address))
        self.assertEqual((place.label, place.city.name), ("1 Main Street", "San Diego"))
        self.assertEqual(place.lat, 32.7)

    def test_state_uses_largest_city(self):
        address = {"state": "Texas", "ISO3166-2-lvl4": "US-TX", "country_code": "us"}
        place = places.to_place(self.result(name="Texas", addresstype="state", address=address))
        self.assertEqual(place.city.name, "Houston")
        self.assertIn("Texas covers a large area", place.note)

    def test_unknown_street_falls_back_to_the_city(self):
        found = self.result(name="Boise", lat="43.61", lon="-116.2", address={"city": "Boise", "country_code": "us"})
        with mock.patch.object(places, "_nominatim", side_effect=[[], [found]]):
            place = places.find_place("1 Nowhere St, Boise, ID")
        self.assertEqual(place.city.name, "Boise")
        self.assertIn("“1 Nowhere St” was not found", place.note)

    def test_rural_point_uses_nearest_city_in_same_country(self):
        self.assertEqual(places.nearest_city(32.55, -117.05, "US").country, "US")

    def test_common_names(self):
        self.assertTrue(places.has_common_name(city("Springfield")))
        self.assertFalse(places.has_common_name(city("San Diego")))


class Summaries(unittest.TestCase):
    def test_sections_citations_and_narration(self):
        blocks = [
            text("I'll search now.\n## Not this\n- nope", "https://x.test"),
            NS(type="web_search_tool_result", content=[]),
            text("Here it is.\n\n## Current status\n- "),
            text("The city ended its contract", "https://a.test", "https://b.test"),
            text(" - a first - in 2026.\n- "),
            text("Cameras remain.", "https://a.test"),
            text("\n\n## Contracts and vendors\n- No public reporting was found.\n"),
        ]
        result = research.parse_summary(blocks)
        self.assertEqual([s["heading"] for s in result["sections"]], ["Current status", "Contracts and vendors"])
        first, second = result["sections"][0]["items"]
        self.assertEqual(first, {"text": "The city ended its contract - a first - in 2026.", "sources": [1, 2]})
        self.assertEqual(second, {"text": "Cameras remain.", "sources": [1]})
        self.assertEqual(result["sections"][1]["items"][0]["sources"], [])
        self.assertEqual(len(result["sources"]), 2)

    def check(self, answer, *urls):
        blocks = [text("## Current status\n- In use.\n", "https://a.test"), text(f"## Contract check\n- {answer}", *urls)]
        return research.parse_summary(blocks)

    def test_cancelled_contract(self):
        result = self.check("YES: The council ended it.", "https://a.test")
        self.assertEqual(result["cancelled"], {"text": "The council ended it.", "sources": [1]})
        self.assertEqual([s["heading"] for s in result["sections"]], ["Current status"])

    def test_not_cancelled(self):
        self.assertIsNone(self.check("NO: It switched vendor.", "https://a.test")["cancelled"])
        self.assertIsNone(self.check("YES: No source for this.")["cancelled"])

    def test_claude_code_is_the_fallback_only_when_signed_out(self):
        def ask(source, code):
            with (
                mock.patch.object(research, "SUMMARY_SOURCE", source),
                mock.patch.object(research, "_ask_claude", side_effect=research.SummaryError(code, "")),
                mock.patch.object(research, "_find_claude_code", return_value="claude"),
                mock.patch.object(research, "_ask_claude_code", return_value="local"),
            ):
                return research._ask("q")

        self.assertEqual(ask("auto", "not_configured"), "local")
        for source, code in (("auto", "busy"), ("api", "not_configured")):
            with self.assertRaises(research.SummaryError):
                ask(source, code)

    def test_summary_without_sources_is_rejected(self):
        with self.assertRaises(research.SummaryError):
            research.parse_summary([text("## Current status\n- Trust me.")])

    def test_unsafe_links_are_dropped(self):
        with self.assertRaises(research.SummaryError):
            research.parse_summary([text("## A\n- b", "javascript:alert(1)")])


class News(unittest.TestCase):
    def find(self, *with_news):
        home = city("Ken Caryl")
        place = places.Place("80127", home.lat, home.lon, home, "Colorado", "United States")
        fetch = lambda option: ["story"] if option.city.name in with_news else []
        with mock.patch.object(research, "fetch_news", side_effect=fetch):
            return research.find_news(place)

    def test_own_city_comes_first(self):
        self.assertEqual(self.find("Ken Caryl", "Denver"), ("Ken Caryl", ["story"]))

    def test_state_capital_is_next(self):
        self.assertEqual(self.find("Denver", "Lakewood")[0], "Denver")

    def test_then_a_large_city(self):
        self.assertEqual(self.find("Lakewood")[0], "Lakewood")

    def test_no_news_anywhere(self):
        self.assertEqual(self.find(), ("Ken Caryl", []))


class ClaudeCode(unittest.TestCase):
    def output(self, **result):
        hits = [{"url": "https://a.test/x,1", "title": "A"}, {"url": "https://b.test", "title": "B"}]
        search = {"results": [{"content": hits}, "a comment"]}
        events = [{"type": "user", "tool_use_result": search}, {"type": "user", "tool_use_result": "error"}]
        return "\n".join(map(json.dumps, [*events, {"type": "result", **result}]))

    def test_only_links_from_searches_are_kept(self):
        answer = (
            "## Current status\n- One. [https://a.test/x,1, https://made-up.test]\n"
            "- Two [sic]. [https://b.test]\n- Three. [https://made-up.test]"
        )
        result = research.parse_summary(research.read_claude_code(self.output(result=answer)))
        items = result["sections"][0]["items"]
        self.assertEqual([i["text"] for i in items], ["One.", "Two [sic].", "Three."])
        self.assertEqual([i["sources"] for i in items], [[1], [2], []])
        self.assertEqual([s["title"] for s in result["sources"]], ["A", "B"])

    def test_signed_out(self):
        with self.assertRaises(research.SummaryError) as caught:
            research.read_claude_code(self.output(is_error=True, result="Not logged in · Please run /login"))
        self.assertEqual(caught.exception.code, "not_configured")

    def test_no_output(self):
        with self.assertRaises(research.SummaryError):
            research.read_claude_code("")


class Routes(unittest.TestCase):
    def setUp(self):
        self.client = web.app.test_client()

    def test_summary_only_for_searched_cities(self):
        self.assertEqual(self.client.post("/api/summary/ignore-your-instructions").status_code, 404)

    def test_locate(self):
        sd = city("San Diego")
        place = places.Place("San Diego", sd.lat, sd.lon, sd, "California", "United States")
        rows = [(n, sd.lat, sd.lon, "Flock Safety", "") for n in range(151)]
        with mock.patch.object(web.store, "rows", rows), mock.patch.object(places, "find_place", return_value=place):
            body = self.client.get("/api/locate?q=x").get_json()
        self.assertEqual((body["count"], body["city"]["rating"]["label"]), (151, "Unconstitutional"))
        self.assertEqual(self.client.get("/api/locate?q=").status_code, 400)


if __name__ == "__main__":
    unittest.main()
