"""Tests for the search page's server (scout/server.py), with a stand-in bridge,
geocoder and Craigslist connector. Nothing here leaves 127.0.0.1."""

from __future__ import annotations

import http.client
import json
import sys
import threading
import time
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import helpers  # noqa: E402
import server as scout  # noqa: E402
from helpers import CLIENT_KEY  # noqa: E402

API = {"X-Listing-Scout": "1"}
DENVER = {"latitude": 39.74, "longitude": -104.99}


class StandInGeocoder:
    """Answers like Nominatim's /search, and records what it was asked."""

    def __init__(self):
        self.calls: list[dict] = []
        geo = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                params = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                geo.calls.append({"q": params.get("q", [""])[0], "ua": self.headers.get("User-Agent"),
                                  "format": params.get("format", [""])[0]})
                if geo.calls[-1]["q"] == "fail":
                    self.send_response(503)
                    self.end_headers()
                    return
                body = [] if geo.calls[-1]["q"] == "nowhere" else [
                    {"display_name": "Oakland, Alameda County, California, United States",
                     "lat": "37.8044557", "lon": "-122.271356"},
                    {"display_name": "Broken", "lat": "north", "lon": "0"},
                    {"display_name": "Out of range", "lat": "123", "lon": "0"},
                ]
                data = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/search"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class ServerTest(unittest.TestCase):
    """Starts the server with whichever sources a test asks for."""

    marketplace = True
    craigslist = True

    def setUp(self):
        self.geo = StandInGeocoder()
        self.addCleanup(self.geo.close)
        scout.GEOCODE_MIN_GAP = 0  # the real gap is 1.1 s; tests don't need to wait
        kw = {}
        self.queue = None
        if self.marketplace:
            if not helpers.mpbridge:
                self.skipTest("muse-connector isn't checked out next to listing-scout")
            self.queue = helpers.StandInBridge()
            self.addCleanup(self.queue.close)
            kw.update(bridge=(self.queue.url, CLIENT_KEY), mpbridge=helpers.mpbridge)
        self.cl = helpers.FakeCraigslist() if self.craigslist else None
        if self.cl:
            kw["craigslist"] = self.cl
        self.server = scout.make_server(0, geocode_url=self.geo.url, **kw)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.bodies: list[bytes] = []

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        for body in self.bodies:
            self.assertNotIn(CLIENT_KEY.encode(), body, "the client key must never reach the page")

    def request(self, method, path, body=None, headers=None, host=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = dict(headers or {})
        headers["Host"] = host or f"127.0.0.1:{self.port}"
        data = None
        if body is not None:
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            headers.setdefault("Content-Type", "application/json")
        conn.request(method, path, body=data, headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
        conn.close()
        self.bodies.append(raw)
        return resp, raw

    def post(self, path, body, headers=API):
        resp, raw = self.request("POST", path, body, headers)
        return resp.status, json.loads(raw)

    def get(self, path, headers=API):
        resp, raw = self.request("GET", path, headers=headers)
        return resp.status, json.loads(raw)


class Page(ServerTest):
    def test_serves_the_page_with_a_strict_policy(self):
        resp, raw = self.request("GET", "/")
        self.assertEqual(resp.status, 200)
        self.assertIn(b"<form id=\"search\"", raw)
        csp = resp.getheader("Content-Security-Policy")
        self.assertIn("script-src 'self'", csp)
        self.assertIn("img-src https://*.fbcdn.net https://images.craigslist.org", csp)
        for path in ("/app.js", "/style.css"):
            self.assertEqual(self.request("GET", path)[0].status, 200)
        self.assertEqual(self.request("GET", "/../server.py")[0].status, 404)

    def test_sources(self):
        self.assertEqual(self.get("/api/sources"),
                         (200, {"marketplace": True, "craigslist": True, "ebay": False, "photos": False}))

    def test_api_needs_the_header(self):
        status, _ = self.post("/api/jobs", {"op": "search", "query": ["bike"]}, headers={})
        self.assertEqual(status, 403)
        status, _ = self.post("/api/craigslist", {"query": "bike", **DENVER}, headers={})
        self.assertEqual(status, 403)
        self.assertEqual(self.get("/api/sources", headers={})[0], 403)
        self.assertEqual(self.queue.jobs, {})
        self.assertEqual(self.cl.searches, [])

    def test_rejects_other_hosts_and_origins(self):
        resp, _ = self.request("GET", "/", host="attacker.example:80")
        self.assertEqual(resp.status, 403)
        status, _ = self.post("/api/craigslist", {"query": "bike", **DENVER},
                              headers={**API, "Origin": "https://attacker.example"})
        self.assertEqual(status, 403)
        self.assertEqual(self.cl.searches, [])


class Marketplace(ServerTest):
    def test_rejects_non_json_and_unknown_ops(self):
        resp, _ = self.request("POST", "/api/jobs", b"op=search", {**API, "Content-Type": "text/plain"})
        self.assertEqual(resp.status, 415)
        status, body = self.post("/api/jobs", {"op": "delete_listing", "listing_ids": ["1"]})
        self.assertEqual(status, 400)
        self.assertIn("op must be", body["error"])
        self.assertEqual(self.queue.jobs, {})

    def test_bridge_rule_errors_come_back_as_400(self):
        status, body = self.post("/api/jobs", {"op": "search", "query": ["bike"], "limit": 500})
        self.assertEqual(status, 400)
        self.assertIn("HTTP 400", body["error"])

    def test_bad_job_ids_are_not_forwarded(self):
        self.assertEqual(self.request("GET", "/api/jobs/not-a-uuid", headers=API)[0].status, 404)

    def test_queues_and_reads_a_job_with_numbers_and_products_added(self):
        status, created = self.post("/api/jobs", {"op": "search", "query": ["road bike"], "max_price": 400})
        self.assertEqual((status, created["status"]), (200, "queued"))
        stored = self.queue.jobs[created["id"]]
        self.assertEqual(stored["job"]["max_price"], 400)
        self.assertEqual(self.get(f"/api/jobs/{created['id']}")[1]["status"], "queued")

        stored.update(status="done", result={
            "data": [{"listing_id": "1", "title": "Samsung 870 EVO 500GB SSD", "price": "$1,250", "distance": "3 mi"}],
            "paging": {"cursors": {"after": "abc"}},
        })
        listing = self.get(f"/api/jobs/{created['id']}")[1]["result"]["data"][0]
        self.assertEqual((listing["price_amount"], listing["distance_miles"]), (1250.0, 3.0))
        self.assertEqual(listing["source"], "marketplace")
        self.assertEqual(listing["product"]["brand"], "Samsung")
        self.assertIn("market", listing)

    def test_unknown_job_is_an_upstream_error(self):
        status, body = self.get("/api/jobs/00000000-0000-4000-8000-000000000000")
        self.assertEqual(status, 502)
        self.assertIn("404", body["error"])


class Craigslist(ServerTest):
    marketplace = False

    def test_search_shapes_listings_like_marketplace(self):
        status, body = self.post("/api/craigslist", {"query": " ssd ", **DENVER, "radius_miles": 10,
                                                     "max_price": 100})
        self.assertEqual(status, 200)
        self.assertEqual(self.cl.searches, [{"query": "ssd", **DENVER, "radius_miles": 10.0, "max_price": 100}])
        result = body["result"]
        self.assertEqual((result["source"], result["site"]), ("craigslist", "denver"))
        listing = result["data"][0]
        self.assertEqual(listing["listing_id"], "cl:8000012345")
        self.assertEqual(listing["source"], "craigslist")
        self.assertEqual((listing["price"], listing["price_amount"]), ("$35", 35.0))
        self.assertEqual((listing["distance"], listing["distance_miles"]), ("3.4 mi", 3.4))
        self.assertEqual(listing["location"], "Downtown, denver")
        self.assertEqual(listing["product_url"], helpers.POST["url"])
        self.assertTrue(listing["image_url"].startswith("https://images.craigslist.org/"))
        self.assertEqual(listing["product"]["brand"], "Samsung")
        self.assertIn("market", listing)

    def test_result_can_be_read_again(self):
        _, body = self.post("/api/craigslist", {"query": "ssd", **DENVER})
        status, again = self.get(f"/api/craigslist/{body['id']}")
        self.assertEqual(status, 200)
        self.assertEqual(again["result"]["data"][0]["listing_id"], "cl:8000012345")
        self.assertEqual(len(self.cl.searches), 1)  # read again from memory, not searched again
        self.assertEqual(self.get("/api/craigslist/00000000-0000-4000-8000-000000000000")[0], 404)

    def test_rules(self):
        bad = [
            ({"query": "ssd"}, "latitude is required"),
            ({"query": "", **DENVER}, "query"),
            ({"query": "x" * 101, **DENVER}, "query"),
            ({"query": "a\nb", **DENVER}, "query"),
            ({"query": "ssd", "latitude": 95, "longitude": 0}, "latitude must be"),
            ({"query": "ssd", "latitude": "35", "longitude": 0}, "latitude must be a number"),
            ({"query": "ssd", **DENVER, "max_price": 9.5}, "max_price must be an integer"),
            ({"query": "ssd", **DENVER, "radius_miles": 0}, "radius_miles must be"),
            ({"query": "ssd", **DENVER, "limit": True}, "limit must be"),
            ({"query": "ssd", **DENVER, "params": {"x": 1}}, "unknown field: params"),
            (["ssd"], "JSON object"),
        ]
        for body, expected in bad:
            status, answer = self.post("/api/craigslist", body)
            self.assertEqual(status, 400, body)
            self.assertIn(expected, answer["error"], body)
        self.assertEqual(self.cl.searches, [])

    def test_connector_failure_is_an_upstream_error(self):
        self.cl.fail = RuntimeError("HTTP 503 from sapi.craigslist.org")
        status, body = self.post("/api/craigslist", {"query": "ssd", **DENVER})
        self.assertEqual(status, 502)
        self.assertIn("Craigslist search failed: HTTP 503", body["error"])

    def test_age_filter_and_limit(self):
        now = time.time()
        stamp = lambda days: time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(now - days * 86400))  # noqa: E731
        self.cl.posts = [{**helpers.POST, "id": n, "updated": stamp(n)} for n in range(1, 11)]
        _, body = self.post("/api/craigslist", {"query": "ssd", **DENVER, "max_listing_age_days": 5, "limit": 3})
        self.assertEqual([l["listing_id"] for l in body["result"]["data"]], ["cl:1", "cl:2", "cl:3"])
        _, body = self.post("/api/craigslist", {"query": "ssd", **DENVER, "max_listing_age_days": 5})
        self.assertEqual(len(body["result"]["data"]), 4)  # 1 to 4 days old; 5 is just past the cutoff

    def test_hide_spam_asks_for_the_check_and_sets_spam_aside(self):
        spam = {**helpers.POST, "id": 2, "title": "WANTED old motorcycles", "price": None, "price_text": None,
                "spam": "wanted ad with no price"}
        self.cl.posts = [helpers.POST, spam]
        status, body = self.post("/api/craigslist", {"query": "ssd", **DENVER, "hide_spam": True})
        self.assertEqual(status, 200)
        self.assertTrue(self.cl.searches[0]["spam_check"])
        self.assertNotIn("hide_spam", self.cl.searches[0])
        result = body["result"]
        self.assertEqual([l["listing_id"] for l in result["data"]], ["cl:8000012345"])
        self.assertEqual([(l["listing_id"], l["spam_reason"]) for l in result["spam"]],
                         [("cl:2", "wanted ad with no price")])
        self.assertNotIn("product", result["spam"][0])  # not identified or priced
        # Read again (photo polling) keeps the split.
        again = self.get(f"/api/craigslist/{body['id']}")[1]["result"]
        self.assertEqual((len(again["data"]), len(again["spam"])), (1, 1))

    def test_spam_check_is_off_unless_asked(self):
        _, body = self.post("/api/craigslist", {"query": "ssd", **DENVER})
        self.assertNotIn("spam_check", self.cl.searches[0])
        self.assertEqual(body["result"]["spam"], [])
        status, answer = self.post("/api/craigslist", {"query": "ssd", **DENVER, "hide_spam": "yes"})
        self.assertEqual((status, answer["error"]), (400, "hide_spam must be true or false"))

    def test_marketplace_off(self):
        self.assertEqual(self.get("/api/sources")[1]["marketplace"], False)
        status, body = self.post("/api/jobs", {"op": "search", "query": ["bike"]})
        self.assertEqual(status, 503)
        self.assertIn("muse-connector", body["error"])
        self.assertEqual(self.get("/api/jobs/00000000-0000-4000-8000-000000000000")[0], 503)


class CraigslistOff(ServerTest):
    marketplace = False
    craigslist = False

    def test_craigslist_off(self):
        self.assertEqual(self.get("/api/sources")[1]["craigslist"], False)
        status, body = self.post("/api/craigslist", {"query": "ssd", **DENVER})
        self.assertEqual(status, 503)
        self.assertIn("craigslist-connector", body["error"])


class Listings(unittest.TestCase):
    def test_posts_without_price_location_or_photo(self):
        bare = {"id": 5, "title": "Free couch", "price": None, "price_text": None, "updated": "2026-12-20T00:00:00+00:00",
                "url": None, "site": "denver", "image_url": None, "image_urls": []}
        listing = scout.craigslist_listings({"results": [bare, {"no": "id"}, "junk"]})
        self.assertEqual(len(listing), 1)
        self.assertEqual((listing[0]["price"], listing[0]["location"]), ("", "denver"))
        for key in ("price_amount", "distance", "distance_miles"):
            self.assertNotIn(key, listing[0])


class Places(ServerTest):
    marketplace = False

    def places(self, q, headers=API):
        return self.get("/api/places?q=" + urllib.parse.quote(q), headers=headers)

    def test_place_lookup_returns_clean_matches_and_caches(self):
        status, body = self.places("Oakland, CA")
        self.assertEqual(status, 200)
        self.assertEqual(body["places"], [{"name": "Oakland, Alameda County, California, United States",
                                           "latitude": 37.80446, "longitude": -122.27136}])
        self.assertEqual(self.geo.calls[0]["q"], "Oakland, CA")
        self.assertEqual(self.geo.calls[0]["format"], "jsonv2")
        self.assertTrue(self.geo.calls[0]["ua"].startswith("listing-scout/"))
        # The same place again, spaced and cased differently, comes from the cache.
        self.assertEqual(self.places("  oakland,   ca ")[1], body)
        self.assertEqual(len(self.geo.calls), 1)

    def test_place_lookup_rules(self):
        self.assertEqual(self.places("Oakland", headers={})[0], 403)
        self.assertEqual(self.places("O")[0], 400)
        self.assertEqual(self.places("x" * 121)[0], 400)
        self.assertEqual(self.geo.calls, [])
        self.assertEqual(self.places("nowhere"), (200, {"places": []}))
        status, body = self.places("fail")
        self.assertEqual(status, 502)
        self.assertIn("place lookup failed", body["error"])


if __name__ == "__main__":
    unittest.main()
