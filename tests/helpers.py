"""Shared test pieces: muse-connector's real client (when checked out next to this
repo), a stand-in bridge that speaks its HTTP protocol, and canned Craigslist answers."""

from __future__ import annotations

import json
import sys
import threading
import unittest
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scout"))

import connectors  # noqa: E402

CLIENT_KEY = "c" * 40

try:
    mpbridge = connectors.load("muse", {})
except connectors.ConnectorMissing:
    mpbridge = None

needs_muse_connector = unittest.skipUnless(mpbridge, "muse-connector isn't checked out next to listing-scout")


class StandInBridge:
    """Just enough of the Worker's client API: queue a job, read it. Tests finish jobs
    by editing self.jobs. Like the Worker, it refuses a limit over 20."""

    def __init__(self):
        self.jobs: dict[str, dict] = {}
        bridge = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _send(self, status, body):
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _ok(self):
                return self.headers.get("Authorization") == f"Bearer {CLIENT_KEY}"

            def do_GET(self):
                parts = [p for p in self.path.split("/") if p]
                if not self._ok():
                    return self._send(401, {"error": "unauthorized"})
                job = bridge.jobs.get(parts[2]) if parts[:2] == ["v1", "jobs"] and len(parts) == 3 else None
                self._send(200, job) if job else self._send(404, {"error": "not found"})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                if not self._ok():
                    return self._send(401, {"error": "unauthorized"})
                if self.path != "/v1/jobs":
                    return self._send(404, {"error": "not found"})
                if body.get("limit", 1) > 20:
                    return self._send(400, {"error": "limit must be 1 to 20"})
                jid = str(uuid.uuid4())
                bridge.jobs[jid] = {"id": jid, "status": "queued", "job": body, "result": None, "error": None}
                self._send(201, {"id": jid, "status": "queued"})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def finish(self, job_id: str | None, result: dict) -> None:
        """Mark a job done with this result; with no ID, serve it for any job ID."""
        if job_id is None:
            job_id = str(uuid.UUID(int=1))
        self.jobs[job_id] = {"id": job_id, "status": "done", "job": {}, "result": result, "error": None}

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class FakeCraigslist:
    """Stands in for cl_scan.run_search: records searches, answers with canned postings."""

    def __init__(self, posts=None, fail=None):
        self.searches: list[dict] = []
        self.posts = posts if posts is not None else [POST]
        self.fail = fail

    def __call__(self, search: dict) -> dict:
        self.searches.append(search)
        if self.fail:
            raise self.fail
        return {"site": "denver", "browser_url": "https://denver.craigslist.org/search/sss?query=ssd",
                "total_reported": len(self.posts), "results": [dict(p) for p in self.posts]}


# Shaped like cl_scan.decode_item's output; made up.
POST = {"id": 8000012345, "title": "Samsung 870 EVO 500GB SSD", "price": 35, "price_text": "$35",
        "updated": "2026-12-20T15:00:00+00:00", "url": "https://www.craigslist.org/view/d/example-ssd/KEY123",
        "site": "denver", "subarea": None, "neighborhood": "Downtown", "latitude": 39.74, "longitude": -105.02,
        "image_count": 1, "image_url": "https://images.craigslist.org/00L0L_abc_0lM0CI_300x300.jpg",
        "image_urls": ["https://images.craigslist.org/00L0L_abc_0lM0CI_600x450.jpg"], "distance_miles": 3.4}
