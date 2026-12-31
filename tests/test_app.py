"""Offline tests. Run with: python -m unittest discover tests"""

import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

import app as web
import cameras
import limits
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

    def test_snapshot_is_used_when_there_is_no_saved_download(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(cameras.CameraStore, "_refresh_forever"):
            store = cameras.CameraStore(Path(folder) / "none.gz")
            store.start()
        self.assertGreater(len(store.rows), 100_000)
        self.assertGreater(store.updated, 1_790_000_000)  # the download's own date

    def test_parse_skips_bad_rows_and_reads_quotes(self):
        rows = cameras.parse('<html>\n5|1.5|2.5|"Neology, Inc."|City\n6|x|2||\n')
        self.assertEqual(rows, [(5, 1.5, 2.5, "Neology, Inc.", "City")])


class Places(unittest.TestCase):
    def cities(self, *queries):
        return [places.find_place(q).city.name for q in queries]

    def test_ways_to_write_a_city(self):
        queries = ("Denver", "denver, co", "Denver Colorado", "Denver, Colorado, USA", "denver co usa")
        self.assertEqual(set(self.cities(*queries)), {"Denver"})
        self.assertEqual(self.cities("Saint Louis", "New York", "Québec"), ["St. Louis", "New York City", "Québec"])

    def test_area_decides_between_cities(self):
        self.assertEqual(places.find_place("Paris, TX").region, "Texas")
        self.assertEqual(places.find_place("Paris").country, "France")
        self.assertEqual(places.find_place("London, Ontario").country, "Canada")
        self.assertIsNone(places.find_place("San Diego, Vermont"))

    def test_zip_codes(self):
        # Postal names are Littleton, Denver and San Diego.
        self.assertEqual(self.cities("80127", "80226", "92127-1234"), ["Ken Caryl", "Lakewood", "San Diego"])
        self.assertIsNone(places.find_place("00000"))

    def test_small_town_uses_nearest_city(self):
        place = places.find_place("Borrego Springs, CA")
        self.assertEqual((place.label, place.city.name), ("Borrego Springs, CA", "La Quinta"))

    def test_state_uses_largest_city(self):
        place = places.find_place("Texas")
        self.assertEqual(place.city.name, "Houston")
        self.assertIn("Texas covers a large area", place.note)
        self.assertEqual(self.cities("Kansas", "Germany"), ["Wichita", "Berlin"])

    def test_addresses_are_refused(self):
        for query in ("123 Main St, Denver, CO", "1600 Pennsylvania Ave"):
            with self.assertRaises(places.AddressError):
                places.find_place(query)

    def test_common_names(self):
        self.assertTrue(places.has_common_name(city("Springfield")))
        self.assertFalse(places.has_common_name(city("San Diego")))

    def test_news_links(self):
        names = lambda q: [n["name"] for n in research.news_links(places.find_place(q))]
        self.assertEqual(names("80127"), ["Ken Caryl", "Denver"])
        self.assertEqual(names("San Diego"), ["San Diego"])


class Summaries(unittest.TestCase):
    def test_sections_citations_and_narration(self):
        blocks = [
            text("I'll search now.\n## Not this\n- nope", "https://x.test"),
            NS(type="web_search_tool_result", content=[]),
            text("Here it is.\n\n## Current status\n- "),
            text("The city ended its contract", "https://a.test", "https://b.test"),
            text(" - a first - in 2026.\n- "),
            text("Cameras remain.", "https://a.test"),
            text("\n- A claim without a source.\n\n## Contracts and vendors\n- No public reporting was found.\n"),
        ]
        result = research.parse_summary(blocks)
        self.assertEqual([s["heading"] for s in result["sections"]], ["Current status"])
        first, second = result["sections"][0]["items"]
        self.assertEqual(first, {"text": "The city ended its contract - a first - in 2026.", "sources": [1, 2]})
        self.assertEqual(second, {"text": "Cameras remain.", "sources": [1]})
        self.assertEqual(len(result["sources"]), 2)

    def check(self, answer, *urls):
        blocks = [text("## Current status\n- In use.\n", "https://a.test"), text(f"## Contract check\n- {answer}", *urls)]
        return research.parse_summary(blocks)

    def test_cancelled_contract(self):
        result = self.check("YES: The council ended it.", "https://a.test")
        self.assertEqual(result["cancelled"], {"text": "The council ended it.", "sources": [1]})
        self.assertEqual([s["heading"] for s in result["sections"]], ["Current status"])

    def test_news_articles(self):
        hits = [NS(url="https://a.test", page_age="May 1, 2026"), NS(url="https://n.test", page_age=None)]
        blocks = [
            NS(type="web_search_tool_result", content=hits),
            NS(type="web_search_tool_result", content=NS(error_code="unavailable")),
            text("## Current status\n- In use.", "https://s.test"),
            text("\n## Recent news\n- The council voted.", "https://a.test"),
            text("\n- NEARBY: Denver voted.", "https://n.test"),
            text("\n- The same story.", "https://a.test"),
            text("\n- No source."),
        ]
        result = research.parse_summary(blocks)
        self.assertEqual([(n["url"], n["date"], n["text"], n["nearby"]) for n in result["news"]], [
            ("https://a.test", "2026-05", "The council voted.", False),
            ("https://n.test", "", "Denver voted.", True),
        ])  # fmt: skip
        self.assertEqual([s["url"] for s in result["sources"]], ["https://s.test"])
        self.assertEqual([s["heading"] for s in result["sections"]], ["Current status"])

    def test_article_dates(self):
        week_ago = f"{datetime.now(timezone.utc) - timedelta(days=7):%Y-%m}"
        plain = "https://a.test/story"
        self.assertEqual([research._date(plain, age) for age in ("7 days ago", "1 week ago")], [week_ago] * 2)
        self.assertEqual([research._date(plain, age) for age in ("2 months ago", None)], ["", ""])
        self.assertEqual(research._date("https://a.test/2026/11/16/story/", "44 days ago"), "2026-11-16")

    def test_not_cancelled(self):
        self.assertIsNone(self.check("NO: It switched vendor.", "https://a.test")["cancelled"])
        self.assertIsNone(self.check("YES: No source for this.")["cancelled"])

    def test_claude_code_is_the_fallback_only_when_signed_out(self):
        def ask(source, code):
            with (
                mock.patch.object(research, "SUMMARY_SOURCE", source),
                mock.patch.object(research, "_ask_within_limits", side_effect=research.SummaryError(code, "")),
                mock.patch.object(research, "_find_claude_code", return_value="claude"),
                mock.patch.object(research, "_ask_claude_code", return_value="local"),
                mock.patch.object(research, "parse_summary", side_effect=lambda blocks: blocks),
            ):
                return research._ask("q", "visitor", "failed:1")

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


class Spending(unittest.TestCase):
    """Uses a real store file and a fake Claude, so nothing is billed."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "store.json"
        self.store = limits.FileStore(self.path)
        self.calls = 0
        self.failure = None
        for name, value in {
            "_store": self.store, "_visitor_summaries": limits.RateLimiter(3600),
            "_ask_claude": self.claude, "SUMMARY_SOURCE": "api",
        }.items():  # fmt: skip
            patch = mock.patch.object(research, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def claude(self, question, usage):
        self.calls += 1
        used = NS(
            input_tokens=50_000, output_tokens=2_000, cache_creation_input_tokens=0, cache_read_input_tokens=0,
            iterations=None, server_tool_use=NS(web_search_requests=4),
        )  # fmt: skip
        if self.failure != "busy":
            usage.append(("claude-sonnet-5-6", used))  # $0.10 + $0.02 + $0.04
        if self.failure:
            raise research.SummaryError(self.failure, "")
        return [text("## Current status\n- In use.", "https://a.test")]

    def ask(self, number, visitor="a"):
        return research.summarize(places.city_place(places.CITIES[number]), visitor)

    def refused(self, *args):
        with self.assertRaises(research.SummaryError) as caught:
            self.ask(*args)
        return caught.exception.code

    def spent(self):
        return round(float(limits.FileStore(self.path).get("spent_usd") or 0), 4)

    def test_repeat_requests_are_free_even_after_a_restart(self):
        self.ask(0)
        research._store = limits.FileStore(self.path)
        for _ in range(20):
            self.ask(0)
        self.assertEqual((self.calls, self.spent()), (1, 0.16))

    def test_visitor_limit(self):
        for number in range(3):
            self.ask(number)
        self.assertEqual(self.refused(3), "visitor_limit")
        self.ask(3, "b")
        self.assertEqual(self.calls, 4)

    def test_daily_limit_covers_every_visitor(self):
        for number in range(limits.PER_DAY):
            self.ask(number, str(number))
        self.assertEqual(self.refused(99, "new"), "daily_limit")
        self.assertEqual(self.calls, limits.PER_DAY)

    def test_budget_is_never_passed(self):
        self.store.add("spent_usd", limits.BUDGET_USD - limits.RESERVE_USD + 0.01)
        self.assertEqual((self.refused(0), self.calls), ("daily_limit", 0))
        self.assertLess(self.spent(), limits.BUDGET_USD)

    def test_paid_failure_is_counted_and_rests(self):
        self.failure = "failed"
        self.assertEqual([self.refused(0), self.refused(0)], ["failed", "resting"])
        self.assertEqual((self.calls, self.spent()), (1, 0.16))

    def test_unknown_cost_keeps_the_reservation(self):
        self.failure = "unknown_cost"
        self.refused(0)
        self.assertEqual(self.spent(), limits.RESERVE_USD)

    def test_unbilled_failure_can_be_retried(self):
        self.failure = "busy"
        self.assertEqual([self.refused(0), self.refused(0)], ["busy", "busy"])
        self.assertEqual(self.spent(), 0)

    def test_one_at_a_time(self):
        with research._writing:
            self.assertEqual((self.refused(0), self.calls), ("queued", 0))

    def test_broken_or_missing_storage_spends_nothing(self):
        self.path.write_text("not json")
        with self.assertRaises(limits.StoreError):
            self.ask(0)
        with mock.patch.object(research, "_store", None):
            self.assertEqual(self.refused(0), "not_configured")
        self.assertEqual(self.calls, 0)

    def test_host_without_storage_has_no_store(self):
        with mock.patch.object(limits, "HOSTED", True), mock.patch.dict("os.environ", clear=True):
            self.assertIsNone(limits.open_store())


class Visitors(unittest.TestCase):
    def test_address(self):
        fake = lambda ip, **headers: NS(remote_addr=ip, headers=headers)
        self.assertEqual(limits.visitor(fake("1.2.3.4", **{"CF-Connecting-IP": "9.9.9.9"})), "1.2.3.4")
        self.assertEqual(limits.visitor(fake("2001:db8::1")), limits.visitor(fake("2001:db8::2")))
        with mock.patch.object(limits, "HOSTED", True):
            self.assertEqual(limits.visitor(fake("1.2.3.4", **{"CF-Connecting-IP": "9.9.9.9"})), "9.9.9.9")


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
        self.assertEqual([i["text"] for i in items], ["One.", "Two [sic]."])
        self.assertEqual([i["sources"] for i in items], [[1], [2]])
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
        web.requests_seen.seen.clear()

    def locate(self, query, **options):
        return self.client.post("/api/locate", json={"q": query}, **options)

    def test_summary_only_for_listed_cities(self):
        self.assertEqual(self.client.post("/api/summary/ignore-your-instructions").status_code, 404)

    def test_locate(self):
        sd = city("San Diego")
        rows = [(n, sd.lat, sd.lon, "Flock Safety", "") for n in range(151)]
        with mock.patch.object(web.store, "rows", rows):
            body = self.locate("San Diego").get_json()
            self.assertEqual((body["count"], body["city"]["rating"]["label"]), (151, "Unconstitutional"))
            self.assertEqual(self.locate("1 Main St, Denver").get_json()["error"], "address")
        for bad in ("", 5, None, ["x"]):
            self.assertEqual(self.locate(bad).status_code, 400)
        self.assertEqual(self.client.post("/api/locate", data="x").status_code, 400)

    def test_requests_are_limited(self):
        codes = [self.locate("").status_code for _ in range(web.PER_MINUTE["locate"] + 1)]
        self.assertEqual(codes[-2:], [400, 429])

    def test_other_websites_are_refused(self):
        for headers in ({"Origin": "https://evil.test"}, {"Sec-Fetch-Site": "cross-site"}, {"Origin": "null"}):
            self.assertEqual(self.client.post("/api/summary/1", headers=headers).status_code, 403)
        self.assertEqual(self.client.post("/api/summary/1", headers={"Origin": "http://localhost"}).status_code, 404)

    def test_privacy_page_and_headers(self):
        response = self.client.get("/privacy")
        self.assertIn(b"Privacy policy", response.data)
        self.assertIn("frame-ancestors 'none'", response.headers["Content-Security-Policy"])
        response.close()


if __name__ == "__main__":
    unittest.main()
