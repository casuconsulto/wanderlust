#!/usr/bin/env python3
"""wanderlust service: walking telemetry ui + json api, python stdlib only.

environment:
  PORT                 listen port (default 8148)
  HOST                 listen host (default 127.0.0.1)
  WANDERLUST_DB        sqlite path (default ./wanderlust.db)
  WANDERLUST_DEMO      "1" seeds synthetic data and disables import
  WANDERLUST_TZ        timezone for day boundaries (default UTC)
  WANDERLUST_TOKEN_FILE  deploy token file served at /.deploy-token

private use is a local/self-hosted copy: your health and timeline files
import into your own store and never leave the box.
"""

import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from wanderlust import __version__
from wanderlust.db import counts, import_batch, open_db
from wanderlust.demo import seed_demo
from wanderlust.export import export_fhir, export_healthkit, export_json
from wanderlust.importers import parse_import
from wanderlust.legs import rebuild_legs
from wanderlust.queries import days, journeys, patterns
from wanderlust.render import render_days, render_import, render_patterns, render_trips

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.environ.get("WANDERLUST_DB", os.path.join(ROOT, "wanderlust.db"))
DEMO = os.environ.get("WANDERLUST_DEMO") == "1"
TOKEN_FILE = os.environ.get("WANDERLUST_TOKEN_FILE", "")
MAX_IMPORT_BYTES = 64 * 1024 * 1024

_db = None
_lock = threading.Lock()


def db():
    global _db
    if _db is None:
        _db = open_db(DB_PATH)
        if DEMO:
            seed_demo(_db)
    return _db


STATIC_FILES = {
    "/style.css": ("public/style.css", "text/css; charset=utf-8"),
    "/themes.css": ("public/themes.css", "text/css; charset=utf-8"),
    "/material.css": ("public/material.css", "text/css; charset=utf-8"),
    "/fonts.css": ("public/fonts.css", "text/css; charset=utf-8"),
    "/app.js": ("public/app.js", "text/javascript; charset=utf-8"),
    "/og.png": ("assets/og.png", "image/png"),
    "/assets/og.png": ("assets/og.png", "image/png"),
    "/assets/favicon.svg": ("assets/favicon.svg", "image/svg+xml"),
    "/assets/icon-192.png": ("assets/icon-192.png", "image/png"),
    "/assets/icon-512.png": ("assets/icon-512.png", "image/png"),
    "/assets/manifest.webmanifest": ("assets/manifest.webmanifest",
                                     "application/manifest+json"),
    "/favicon.ico": ("assets/favicon.svg", "image/svg+xml"),
}


class Handler(BaseHTTPRequestHandler):
    server_version = f"wanderlust/{__version__}"

    def log_message(self, fmt, *args):
        sys.stderr.write("%s %s\n" % (self.address_string(), fmt % args))

    def _send(self, status, body, content_type="text/html; charset=utf-8"):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status, payload):
        self._send(status, json.dumps(payload), "application/json; charset=utf-8")

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        try:
            with _lock:
                self._route_get(path, parse_qs(parsed.query))
        except Exception as exc:  # keep the service up; name the failure
            self._json(500, {"ok": False, "error": str(exc)})

    def _route_get(self, path, query):
        conn = db()
        if path == "/healthz":
            return self._json(200, {"ok": True, "service": "wanderlust",
                                    "version": __version__, "demo": DEMO,
                                    "counts": counts(conn)})
        if path == "/.deploy-token":
            if TOKEN_FILE and os.path.exists(TOKEN_FILE):
                with open(TOKEN_FILE, encoding="utf-8") as fh:
                    return self._send(200, fh.read().strip(), "text/plain; charset=utf-8")
            return self._json(404, {"ok": False, "error": "no deploy token"})
        if path.startswith("/fonts/") and path.endswith(".woff2"):
            name = os.path.basename(path)
            full = os.path.join(ROOT, "public", "fonts", name)
            if not os.path.exists(full):
                return self._json(404, {"ok": False, "error": "not found"})
            with open(full, "rb") as fh:
                return self._send(200, fh.read(), "font/woff2")
        if path in STATIC_FILES:
            rel, content_type = STATIC_FILES[path]
            full = os.path.join(ROOT, rel)
            if not os.path.exists(full):
                return self._json(404, {"ok": False, "error": "not found"})
            with open(full, "rb") as fh:
                return self._send(200, fh.read(), content_type)
        if path == "/":
            return self._send(200, render_days(days(conn), DEMO))
        if path == "/trips":
            return self._send(200, render_trips(journeys(conn), DEMO))
        if path == "/patterns":
            return self._send(200, render_patterns(patterns(conn), DEMO))
        if path == "/import":
            return self._send(200, render_import(DEMO))
        if path == "/api/days":
            return self._json(200, {"days": days(conn)})
        if path == "/api/journeys":
            limit = min(200, int(query.get("limit", ["60"])[0]))
            return self._json(200, {"journeys": journeys(conn, limit)})
        if path == "/api/patterns":
            return self._json(200, patterns(conn))
        if path == "/api/export/json":
            return self._json(200, export_json(conn))
        if path == "/api/export/fhir":
            return self._json(200, export_fhir(conn))
        if path == "/api/export/healthkit":
            return self._json(200, export_healthkit(conn))
        return self._json(404, {"ok": False, "error": "not found"})

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        if path != "/api/import":
            return self._json(404, {"ok": False, "error": "not found"})
        if DEMO:
            return self._json(403, {
                "ok": False,
                "error": "this deployment runs on synthetic data; "
                         "run your own copy to import yours",
            })
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > MAX_IMPORT_BYTES:
            return self._json(413, {"ok": False,
                                    "error": f"import size must be 1..{MAX_IMPORT_BYTES} bytes"})
        filename = parse_qs(parsed.query).get("filename", ["import.json"])[0]
        text = self.rfile.read(length).decode("utf-8", errors="replace")
        try:
            parsed_import = parse_import(filename, text)
        except Exception as exc:
            return self._json(400, {"ok": False, "error": str(exc)})
        with _lock:
            conn = db()
            result = import_batch(
                conn, parsed_import["source"], filename, text,
                samples=parsed_import["samples"], segments=parsed_import["segments"],
            )
            rebuilt = rebuild_legs(conn)
        return self._json(200, {"ok": True, **result, **rebuilt})


def main():
    port = int(os.environ.get("PORT", "8148"))
    host = os.environ.get("HOST", "127.0.0.1")
    db()  # open + seed before accepting traffic
    server = ThreadingHTTPServer((host, port), Handler)
    print(f"wanderlust {__version__} listening on {host}:{port} demo={DEMO}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
