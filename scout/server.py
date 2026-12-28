#!/usr/bin/env python3
"""listing-scout's search page: Facebook Marketplace (through your Muse, via
muse-connector) and Craigslist (via craigslist-connector), with each listing
identified and priced against eBay and the rest of the search.

    python scout/server.py            # then open http://127.0.0.1:8765/
    python scout/server.py --port 9000

Marketplace needs muse-connector set up (its .mpbridge.json or MPBRIDGE_URL and
MPBRIDGE_CLIENT_KEY); the server holds that key, so the page never sees it.
Craigslist needs only craigslist-connector. Either can be missing; the page then
offers the other. It listens on 127.0.0.1 only.

The place box sends what you type to OpenStreetMap's Nominatim (through this
server) to turn a city, ZIP or address into coordinates. Otherwise only the
searches themselves leave your machine: Marketplace jobs to your bridge,
Craigslist searches to craigslist.org, and eBay lookups when you've added keys.

Other websites can send requests to localhost, so /api/ requests must carry the
X-Listing-Scout header (a cross-site page can't add one without a CORS
preflight, which this server never answers), and the Host header must name this
server (which blocks DNS rebinding).
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import socket
import sys
import threading
import time
import urllib.parse
import urllib.request
import uuid
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import ModuleType
from typing import Callable

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import connectors  # noqa: E402
import identify  # noqa: E402
import market  # noqa: E402
import photos  # noqa: E402
import scout_config  # noqa: E402

STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
}
UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
JOB_PATH_RE = re.compile(rf"^/api/jobs/({UUID})$")
CL_PATH_RE = re.compile(rf"^/api/craigslist/({UUID})$")
OPS = {"search", "listing_details", "seller_info"}
MAX_BODY = 16 * 1024
API_HEADER = "X-Listing-Scout"
# Listing photos come from Facebook's and Craigslist's image servers; nothing else loads from outside.
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; "
       "img-src https://*.fbcdn.net https://images.craigslist.org; "
       "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")

# Place search uses OpenStreetMap's Nominatim. Its usage policy asks for at most one
# request a second, an identifying User-Agent, cached results and no search-as-you-type,
# so lookups run only when the user presses Find, one at a time, and repeat queries
# are answered from memory.
GEOCODE_URL = "https://nominatim.openstreetmap.org/search"
GEOCODE_UA = "listing-scout/1.0 (personal, low-volume place lookup)"
GEOCODE_MIN_GAP = 1.1
PLACE_QUERY_MAX = 120

# Craigslist searches: what the page may ask for, and how many results it keeps.
CL_FIELDS = {"query", "min_price", "max_price", "latitude", "longitude", "radius_miles",
             "max_listing_age_days", "limit", "hide_spam"}
CL_LOCAL = {"max_listing_age_days", "limit", "hide_spam"}  # handled here, not by the connector
CL_DEFAULT_LIMIT = 60
CL_MAX_LIMIT = 120
CL_KEEP = 20  # recent Craigslist results kept, so the page can poll for photo text


class Geocoder:
    def __init__(self, url: str = GEOCODE_URL):
        self.url = url
        self.lock = threading.Lock()
        self.last = 0.0
        self.cache: OrderedDict[str, list[dict]] = OrderedDict()

    def search(self, query: str) -> list[dict]:
        key = " ".join(query.lower().split())
        with self.lock:
            if key in self.cache:
                self.cache.move_to_end(key)
                return self.cache[key]
            wait = self.last + GEOCODE_MIN_GAP - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            params = urllib.parse.urlencode({"q": query, "format": "jsonv2", "limit": 6})
            req = urllib.request.Request(f"{self.url}?{params}", headers={
                "User-Agent": GEOCODE_UA, "Accept": "application/json", "Accept-Language": "en"})
            try:
                with urllib.request.urlopen(req, timeout=15) as resp:
                    raw = json.loads(resp.read().decode("utf-8"))
            except (OSError, ValueError) as err:  # URLError, timeouts and dropped connections are OSErrors
                raise LookupError(f"place lookup failed: {getattr(err, 'reason', err)}") from None
            finally:
                self.last = time.monotonic()
            places = []
            for item in raw if isinstance(raw, list) else []:
                try:
                    lat, lon = float(item["lat"]), float(item["lon"])
                except (KeyError, TypeError, ValueError):
                    continue
                if -90 <= lat <= 90 and -180 <= lon <= 180:
                    places.append({"name": str(item.get("display_name") or query)[:200],
                                   "latitude": round(lat, 5), "longitude": round(lon, 5)})
            self.cache[key] = places
            if len(self.cache) > 200:
                self.cache.popitem(last=False)
            return places


# ---------------------------------------------------------------- Craigslist


def check_craigslist(body: object) -> dict:
    """The page's Craigslist search, checked. Raises ValueError with the reason."""
    if not isinstance(body, dict):
        raise ValueError("send a JSON object")
    extra = set(body) - CL_FIELDS
    if extra:
        raise ValueError(f"unknown field: {sorted(extra)[0]}")

    def number(name, lo, hi, integer=False, required=False):
        value = body.get(name)
        if value is None:
            if required:
                raise ValueError(f"{name} is required")
            return None
        if isinstance(value, bool) or not isinstance(value, (int, float)) or (integer and value != int(value)):
            raise ValueError(f"{name} must be a{'n integer' if integer else ' number'}")
        if not lo <= value <= hi:
            raise ValueError(f"{name} must be {lo} to {hi}")
        return int(value) if integer else float(value)

    query = body.get("query")
    if not isinstance(query, str) or not 1 <= len(query.strip()) <= 100 or any(ord(c) < 32 for c in query):
        raise ValueError("query must be 1 to 100 characters")
    search = {
        "query": query.strip(),
        "latitude": number("latitude", -90, 90, required=True),
        "longitude": number("longitude", -180, 180, required=True),
        "radius_miles": number("radius_miles", 1, 500),
        "min_price": number("min_price", 0, 10_000_000, integer=True),
        "max_price": number("max_price", 0, 10_000_000, integer=True),
        "max_listing_age_days": number("max_listing_age_days", 1, 365, integer=True),
        "limit": number("limit", 1, CL_MAX_LIMIT, integer=True) or CL_DEFAULT_LIMIT,
    }
    hide_spam = body.get("hide_spam", False)
    if not isinstance(hide_spam, bool):
        raise ValueError("hide_spam must be true or false")
    if hide_spam:
        search["hide_spam"] = True
    return {k: v for k, v in search.items() if v is not None}


def craigslist_listings(found: dict, max_age_days: int | None = None, now: float | None = None) -> list[dict]:
    """craigslist-connector's postings, in the listing shape the page and the identifier use."""
    cutoff = (now or time.time()) - max_age_days * 86400 if max_age_days else None
    out = []
    for post in found.get("results") or []:
        if not isinstance(post, dict) or not post.get("id"):
            continue
        updated = post.get("updated")
        if cutoff is not None:
            try:
                if dt.datetime.fromisoformat(str(updated)).timestamp() < cutoff:
                    continue
            except ValueError:
                continue
        price = post.get("price")
        price = price if isinstance(price, (int, float)) and not isinstance(price, bool) else None
        miles = post.get("distance_miles")
        listing = {
            "listing_id": f"cl:{post['id']}",
            "source": "craigslist",
            "title": str(post.get("title") or ""),
            "price": post.get("price_text") or (f"${price:,.0f}" if price is not None else ""),
            "product_url": post.get("url"),
            "image_url": post.get("image_url"),
            "image_urls": post.get("image_urls") or [],
            "location": ", ".join(str(p) for p in (post.get("neighborhood"), post.get("site")) if p),
            # When the post was last posted or renewed: Craigslist doesn't give the first post date.
            "creation_date": updated,
            "description": "",
        }
        if price is not None:
            listing["price_amount"] = float(price)
        if isinstance(miles, (int, float)):
            listing["distance_miles"] = float(miles)
            listing["distance"] = f"{miles:g} mi"
        if post.get("spam"):
            listing["spam_reason"] = str(post["spam"])[:200]
        out.append(listing)
    return out


# ---------------------------------------------------------------- the server


class Handler(BaseHTTPRequestHandler):
    server_version = "listing-scout"
    bridge: tuple[str, str] | None = None
    mpbridge: ModuleType | None = None
    craigslist: Callable[[dict], dict] | None = None
    geocoder: Geocoder | None = None
    ebay: market.Ebay | None = None
    photos: photos.PhotoReader | None = None
    cl_results: OrderedDict | None = None
    cl_lock: threading.Lock | None = None
    allowed_hosts: set[str] = set()
    allowed_origins: set[str] = set()

    def log_message(self, fmt, *args):
        # Method, path and status only; job IDs are fine to log, keys never reach here.
        sys.stderr.write("%s\n" % (fmt % args))

    # ---- responses

    def _send(self, status: int, body: bytes, ctype: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, obj: object) -> None:
        self._send(status, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    # ---- checks

    def _host_ok(self) -> bool:
        return self.headers.get("Host", "") in self.allowed_hosts

    def _api_ok(self) -> bool:
        if self.headers.get(API_HEADER) != "1":
            return False
        origin = self.headers.get("Origin")
        return origin is None or origin in self.allowed_origins

    def _bridge_error(self, err: Exception) -> None:
        text = str(err)
        # The bridge's own rule errors (HTTP 400) are the user's to fix; anything else is upstream.
        self._json(400 if text.startswith("HTTP 400") else 502, {"error": text})

    def _enrich(self, result: dict) -> dict:
        """Identify each listing, fill in photo text read so far, and add market values."""
        identify.add_products(result)
        if self.photos:
            # Photos are read in the background; the page asks again while any are pending.
            result["photos"] = self.photos.apply(result, wait=False)
            if result["photos"]["read"]:
                identify.add_products(result)
        market.add_market(result, self.ebay)
        return result

    # ---- routes

    def do_GET(self) -> None:
        if not self._host_ok():
            return self._json(403, {"error": "unexpected Host header"})
        path, _, query = self.path.partition("?")
        if path in STATIC:
            name, ctype = STATIC[path]
            return self._send(200, (HERE / "static" / name).read_bytes(), ctype)
        if not path.startswith("/api/"):
            return self._json(404, {"error": "not found"})
        if not self._api_ok():
            return self._json(403, {"error": "forbidden"})
        if path == "/api/places":
            return self._places(query)
        if path == "/api/sources":
            return self._json(200, {"marketplace": self.bridge is not None, "craigslist": self.craigslist is not None,
                                    "ebay": self.ebay is not None, "photos": self.photos is not None})
        match = JOB_PATH_RE.match(path)
        if match:
            return self._marketplace_job(match.group(1))
        match = CL_PATH_RE.match(path)
        if match:
            return self._craigslist_again(match.group(1))
        self._json(404, {"error": "not found"})

    def _marketplace_job(self, job_id: str) -> None:
        if self.bridge is None:
            return self._json(503, {"error": "Marketplace isn't set up (see muse-connector)"})
        try:
            job = self.mpbridge.api(*self.bridge, "GET", f"/v1/jobs/{job_id}")
        except self.mpbridge.BridgeError as err:
            return self._bridge_error(err)
        if job.get("status") == "done" and isinstance(job.get("result"), dict):
            result = job["result"]
            self.mpbridge.add_numbers(result)
            for listing in result.get("data") or []:
                if isinstance(listing, dict):
                    listing.setdefault("source", "marketplace")
            self._enrich(result)
        self._json(200, job)

    def _craigslist_again(self, result_id: str) -> None:
        with self.cl_lock:
            result = self.cl_results.get(result_id)
        if result is None:
            return self._json(404, {"error": "that Craigslist search is no longer kept; search again"})
        self._json(200, {"id": result_id, "result": self._enrich(result)})

    def _places(self, query: str) -> None:
        q = " ".join((urllib.parse.parse_qs(query).get("q") or [""])[0].split())
        if not 2 <= len(q) <= PLACE_QUERY_MAX:
            return self._json(400, {"error": f"type 2 to {PLACE_QUERY_MAX} characters"})
        try:
            places = self.geocoder.search(q)
        except LookupError as err:
            return self._json(502, {"error": str(err)})
        self._json(200, {"places": places})

    def _drain(self) -> None:
        """Read a small request body we're about to reject. Closing with it unread makes Windows
        reset the connection, and the client sees an abort instead of our answer."""
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return
        if 0 < length <= MAX_BODY:
            self.rfile.read(length)

    def _read_json(self) -> tuple[object, str | None]:
        if not (self.headers.get("Content-Type") or "").startswith("application/json"):
            self._drain()
            return None, "send JSON"
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if not 0 < length <= MAX_BODY:
            return None, f"body must be 1 to {MAX_BODY} bytes"
        try:
            return json.loads(self.rfile.read(length).decode("utf-8")), None
        except (ValueError, UnicodeDecodeError):
            return None, "body isn't JSON"

    def do_POST(self) -> None:
        if not self._host_ok():
            self._drain()
            return self._json(403, {"error": "unexpected Host header"})
        if self.path not in ("/api/jobs", "/api/craigslist"):
            self._drain()
            return self._json(404, {"error": "not found"})
        if not self._api_ok():
            self._drain()
            return self._json(403, {"error": "forbidden"})
        body, problem = self._read_json()
        if problem:
            return self._json(415 if problem == "send JSON" else 400, {"error": problem})
        if self.path == "/api/jobs":
            return self._queue_marketplace(body)
        return self._search_craigslist(body)

    def _queue_marketplace(self, job: object) -> None:
        if self.bridge is None:
            return self._json(503, {"error": "Marketplace isn't set up (see muse-connector)"})
        if not isinstance(job, dict) or job.get("op") not in OPS:
            return self._json(400, {"error": "op must be search, listing_details or seller_info"})
        # The bridge checks every field itself; this server only forwards.
        try:
            created = self.mpbridge.api(*self.bridge, "POST", "/v1/jobs", job)
        except self.mpbridge.BridgeError as err:
            return self._bridge_error(err)
        self._json(200, {"id": created.get("id"), "status": created.get("status")})

    def _search_craigslist(self, body: object) -> None:
        if self.craigslist is None:
            return self._json(503, {"error": "Craigslist isn't set up (see craigslist-connector)"})
        try:
            search = check_craigslist(body)
        except ValueError as err:
            return self._json(400, {"error": str(err)})
        started = time.monotonic()
        try:
            wanted = {k: v for k, v in search.items() if k not in CL_LOCAL}
            if search.get("hide_spam"):
                wanted["spam_check"] = True
            found = self.craigslist(wanted)
        except Exception as err:  # the connector's ScanError, network errors, or an API change
            return self._json(502, {"error": f"Craigslist search failed: {err}"})
        listings = craigslist_listings(found, search.get("max_listing_age_days"))[:search["limit"]]
        # Likely spam is set aside (not identified, priced or photo-read); the page can still show it.
        spam = [x for x in listings if x.get("spam_reason")]
        result = {"data": [x for x in listings if not x.get("spam_reason")], "spam": spam,
                  "source": "craigslist", "site": found.get("site"),
                  "browser_url": found.get("browser_url"), "total_reported": found.get("total_reported"),
                  "seconds": round(time.monotonic() - started, 1)}
        result_id = str(uuid.uuid4())
        with self.cl_lock:
            self.cl_results[result_id] = result
            while len(self.cl_results) > CL_KEEP:
                self.cl_results.popitem(last=False)
        self._json(200, {"id": result_id, "result": self._enrich(result)})

    def do_PUT(self) -> None:
        self._json(405, {"error": "method not allowed"})

    do_DELETE = do_PATCH = do_PUT


class ExclusiveServer(ThreadingHTTPServer):
    """Fails when the port is taken. HTTPServer sets SO_REUSEADDR, which on Windows lets
    a second server bind a port another program is already listening on, so both get
    connections."""

    allow_reuse_address = False

    def server_bind(self) -> None:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):  # Windows only
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def make_server(port: int = 8765, *, bridge: tuple[str, str] | None = None, mpbridge: ModuleType | None = None,
                craigslist: Callable[[dict], dict] | None = None, geocode_url: str = GEOCODE_URL,
                ebay: market.Ebay | None = None, reader: photos.PhotoReader | None = None) -> ThreadingHTTPServer:
    """A server bound to 127.0.0.1. Pass port 0 to pick a free one. Marketplace needs both
    bridge (URL, client key) and the mpbridge module; craigslist is cl_scan.run_search."""
    if (bridge is None) != (mpbridge is None):
        raise ValueError("pass bridge and mpbridge together")
    handler = type("BoundHandler", (Handler,), {
        "bridge": bridge, "mpbridge": mpbridge, "craigslist": staticmethod(craigslist) if craigslist else None,
        "geocoder": Geocoder(geocode_url), "ebay": ebay, "photos": reader,
        "cl_results": OrderedDict(), "cl_lock": threading.Lock()})
    server = ExclusiveServer(("127.0.0.1", port), handler)
    real = server.server_address[1]
    handler.allowed_hosts = {f"127.0.0.1:{real}", f"localhost:{real}"}
    handler.allowed_origins = {f"http://{h}" for h in handler.allowed_hosts}
    return server


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="listing-scout: search Marketplace and Craigslist in one page.")
    p.add_argument("--port", type=int, default=8765, help="port on 127.0.0.1 (default 8765)")
    p.add_argument("--config", help="listing-scout settings file (default listing-scout.json in the project "
                                    "folder, else ~/.listing-scout.json)")
    p.add_argument("--mpbridge-config", help="muse-connector's config file (default: wherever mpbridge.py "
                                             "looks: its .mpbridge.json, else ~/.mpbridge.json)")
    p.add_argument("--no-photos", action="store_true", help="don't read the text in listing photos")
    args = p.parse_args(argv)
    log = lambda msg: print(msg, file=sys.stderr)  # noqa: E731
    cfg = scout_config.load(args.config)

    bridge = mpbridge = None
    try:
        mpbridge = connectors.load("muse", cfg)
        bridge = mpbridge.load_config(args.mpbridge_config)
        log(f"Marketplace: on, through {bridge[0]}")
    except connectors.ConnectorMissing as err:
        log(f"Marketplace: off ({err})")
    except Exception as err:  # mpbridge.BridgeError: muse-connector isn't configured
        mpbridge = None
        log(f"Marketplace: off (muse-connector isn't set up: {err}. Run its bridge/setup/wizard.py)")

    craigslist = None
    try:
        craigslist = connectors.load("craigslist", cfg).run_search
        log("Craigslist: on")
    except connectors.ConnectorMissing as err:
        log(f"Craigslist: off ({err})")

    if bridge is None and craigslist is None:
        log("error: neither Marketplace nor Craigslist is available; run python scout/configure.py")
        return 1

    ebay = market.load_ebay(args.config)
    log("market prices: eBay and local listings" if ebay else
        "market prices: local listings only (add eBay keys with python scout/configure.py --ebay)")
    reader = None
    if not args.no_photos:
        reader = photos.PhotoReader(log=log)
        reader = reader if reader.available else None
    log("text in photos: read with PaddleOCR" if reader else
        "text in photos: not read (run with the Python that has PaddleOCR; see README)")
    try:
        server = make_server(args.port, bridge=bridge, mpbridge=mpbridge, craigslist=craigslist,
                             ebay=ebay, reader=reader)
    except OSError as err:
        log(f"error: can't listen on 127.0.0.1:{args.port} ({err.strerror or err}); "
            f"is something else using it? Try --port")
        return 1
    log(f"listing-scout: http://127.0.0.1:{server.server_address[1]}/  (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
