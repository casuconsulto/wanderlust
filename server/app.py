#!/usr/bin/env python3
"""wanderlust service: walking telemetry ui + json api, python stdlib only.

environment:
  PORT                 listen port (default 8148)
  HOST                 listen host (default 127.0.0.1)
  WANDERLUST_DB        sqlite path (default ./wanderlust.db)
  WANDERLUST_DEMO      "1" seeds synthetic data and disables import;
                       the public preview demo stays open, no auth
  WANDERLUST_TZ        timezone for day boundaries (default UTC)
  WANDERLUST_TOKEN_FILE  deploy token file served at /.deploy-token

private mode (WANDERLUST_PRIVATE=1) gates every pane/api/export/
import behind passcode+passkey auth (wanderlust/auth.py, casu
shape). it fails closed 503 when auth is unconfigured. env:
  WANDERLUST_PASSCODE_HASH  sha256 hex of the passcode
                            (or CASU_UI_PASSCODE_HASH)
  WANDERLUST_SECRET         session/challenge hmac secret
                            (or CASU_UI_SECRET)
  WANDERLUST_AUTH_STORE     passkey credential store path (mode 600)
  WANDERLUST_ORIGINS        comma list of allowlisted origins; the
                            passkey rp is each origin's host
                            (default https://wanderlust-private.casuconsulto.click)
  WANDERLUST_IDLE_EXIT_SECONDS
                            exit after this long with no request and
                            none active (default 600 private, 0 =
                            never for demo/preview/local)

laziness: with systemd socket activation (LISTEN_FDS>=1) the
listening socket is fd 3 and no port is bound here, so the service
only runs when a request arrives and exits when idle.
"""

import json
import math
import os
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlparse, urlsplit

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from wanderlust import __version__
from wanderlust.auth import Auth
from wanderlust.db import counts, import_batch, open_db
from wanderlust.demo import seed_demo
from wanderlust.export import export_fhir, export_healthkit, export_json
from wanderlust.importers import dedupe_batches, parse_import_bytes
from wanderlust.legs import rebuild_legs
from wanderlust.queries import day_detail, days, journeys, patterns
from wanderlust.render import (
    render_day,
    render_days,
    render_import,
    render_login,
    render_patterns,
    render_trips,
    safe_next_path,
)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MAX_IMPORT_BYTES = 256 * 1024 * 1024
MAX_AUTH_BYTES = 256 * 1024
PANE_PATHS = ("/", "/trips", "/patterns", "/import")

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


def resolve_idle_exit(env, private):
    raw = env.get("WANDERLUST_IDLE_EXIT_SECONDS")
    if raw is None or str(raw).strip() == "":
        return 600.0 if private else 0.0
    try:
        value = float(raw)
    except (TypeError, ValueError):
        raise ValueError(
            "WANDERLUST_IDLE_EXIT_SECONDS must be a number >= 0") from None
    if not math.isfinite(value) or value < 0:
        raise ValueError("WANDERLUST_IDLE_EXIT_SECONDS must be a number >= 0")
    return value


class Config:
    def __init__(self, env=None):
        e = os.environ if env is None else env
        self.env = e
        self.demo = e.get("WANDERLUST_DEMO") == "1"
        self.auth = Auth(env=e)
        self.private = self.auth.private
        self.db_path = e.get("WANDERLUST_DB") or os.path.join(
            ROOT, "wanderlust.db")
        self.token_file = e.get("WANDERLUST_TOKEN_FILE", "")
        self.host = e.get("HOST", "127.0.0.1")
        self.port = int(e.get("PORT", "8148"))
        self.idle_exit_seconds = resolve_idle_exit(e, self.private)


class IdleTracker:
    """request activity for idle exit: an active request is never
    killed; the idle clock restarts when a request finishes."""

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._active = 0
        self._last = clock()

    def begin(self):
        with self._lock:
            self._active += 1
            self._last = self._clock()

    def end(self):
        with self._lock:
            self._active = max(0, self._active - 1)
            self._last = self._clock()

    def should_exit(self, idle_seconds):
        if idle_seconds <= 0:
            return False
        with self._lock:
            return (self._active == 0
                    and self._clock() - self._last >= idle_seconds)


def _origin_of(url):
    """scheme://host[:port] of an Origin/Referer value, normalized."""
    if not url:
        return None
    parts = urlsplit(url.strip())
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("http", "https") or not host:
        return None
    netloc = f"[{host}]" if ":" in host else host
    try:
        if parts.port:
            netloc = f"{netloc}:{parts.port}"
    except ValueError:
        return None
    return f"{parts.scheme}://{netloc}"


def make_handler(config, conn, tracker):
    db_lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        server_version = f"wanderlust/{__version__}"

        def log_message(self, fmt, *args):
            sys.stderr.write("%s %s\n" % (self.address_string(), fmt % args))

        # plumbing ----------------------------------------------------
        def _send(self, status, body, content_type="text/html; charset=utf-8",
                  headers=()):
            if isinstance(body, str):
                body = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            if config.private:
                self.send_header("Cache-Control", "no-store")
            for name, value in headers:
                self.send_header(name, value)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _json(self, status, payload, headers=()):
            self._send(status, json.dumps(payload),
                       "application/json; charset=utf-8", headers)

        def _redirect(self, location):
            self._send(302, b"", "text/plain; charset=utf-8",
                       headers=[("Location", location)])

        def _is_https(self):
            origin = _origin_of(self.headers.get("Origin") or "")
            if origin and origin.startswith("https://"):
                return True
            proto = (self.headers.get("X-Forwarded-Proto") or "")
            proto = proto.split(",")[0].strip().lower()
            if proto:
                return proto == "https"
            host = (self.headers.get("Host") or "").split(":")[0].lower()
            return host not in ("", "localhost", "127.0.0.1", "::1", "[::1]")

        def _authed(self):
            return (config.private and config.auth.configured
                    and config.auth.authed(self.headers))

        def _csrf_ok(self, require):
            """same-origin brake beside SameSite=Strict: an Origin or
            Referer, when present, must be allowlisted; cookie-
            authenticated posts must carry one of them."""
            origin = self.headers.get("Origin")
            if origin:
                return _origin_of(origin) in config.auth.origins
            referer = self.headers.get("Referer")
            if referer:
                return _origin_of(referer) in config.auth.origins
            return not require

        def _read_json(self):
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0 or length > MAX_AUTH_BYTES:
                raise ValueError("invalid body size")
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict):
                raise ValueError("invalid json")
            return body

        # entry points --------------------------------------------------
        def do_GET(self):
            self._dispatch()

        def do_HEAD(self):
            self._dispatch()

        def do_POST(self):
            self._dispatch()

        def do_PUT(self):
            self._dispatch()

        def do_DELETE(self):
            self._dispatch()

        def do_PATCH(self):
            self._dispatch()

        def _dispatch(self):
            tracker.begin()
            try:
                parsed = urlparse(self.path)
                path = parsed.path.rstrip("/") or "/"
                query = parse_qs(parsed.query)
                try:
                    self._route(path, query)
                except (BrokenPipeError, ConnectionResetError):
                    pass
                except Exception as exc:  # keep the service up; name it
                    try:
                        self._json(500, {"ok": False, "error": str(exc)})
                    except Exception:
                        pass
            finally:
                tracker.end()

        # routing -------------------------------------------------------
        def _route(self, path, query):
            method = self.command
            if method in ("GET", "HEAD"):
                if path == "/healthz":
                    return self._healthz()
                if path == "/.deploy-token":
                    return self._deploy_token()
                if path == "/login":
                    return self._login_page(query)
                if path == "/api/auth/status":
                    return self._auth_status()
                if path == "/api/auth":
                    return self._auth_summary()
                if self._static(path):
                    return
            if method == "POST" and path in (
                    "/api/auth", "/api/auth/passkey", "/api/auth/logout"):
                return self._auth_post(path)

            # everything below is data: panes, api, export, import.
            if config.private:
                if not config.auth.configured:
                    return self._unconfigured(path)
                if not self._authed():
                    if path.startswith("/api/"):
                        return self._json(401, {"ok": False,
                                                "error": "unauthorized"})
                    return self._redirect(
                        "/login?next=" + quote(path, safe="/"))
            if method in ("GET", "HEAD"):
                return self._route_get(path, query)
            if method == "POST" and path == "/api/import":
                return self._import(query)
            return self._json(404, {"ok": False, "error": "not found"})

        def _unconfigured(self, path):
            # private mode fails closed: no pane, no api, no login
            # form until hash/secret/store/origins are all in place.
            if path.startswith("/api/"):
                return self._json(503, {"ok": False,
                                        "error": "auth not configured"})
            return self._send(
                503,
                "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
                "<meta name=\"viewport\" content=\"width=device-width, "
                "initial-scale=1\"><title>wanderlust</title></head><body>"
                "<main><h1>wanderlust</h1>"
                "<p>▲ auth not configured</p></main></body></html>")

        def _healthz(self):
            payload = {"ok": True, "service": "wanderlust",
                       "version": __version__, "demo": config.demo}
            if config.private:
                # minimal in private, authed or not: no counts.
                payload["auth_configured"] = config.auth.configured
                return self._json(200, payload)
            with db_lock:
                payload["counts"] = counts(conn)
            return self._json(200, payload)

        def _deploy_token(self):
            if config.token_file and os.path.exists(config.token_file):
                with open(config.token_file, encoding="utf-8") as fh:
                    return self._send(200, fh.read().strip(),
                                      "text/plain; charset=utf-8")
            return self._json(404, {"ok": False, "error": "no deploy token"})

        def _static(self, path):
            """static assets needed for login/theme stay open in
            private mode; everything else static-shaped is gated."""
            if path.startswith("/fonts/") and path.endswith(".woff2"):
                name = os.path.basename(path)
                full = os.path.join(ROOT, "public", "fonts", name)
                if not os.path.exists(full):
                    self._json(404, {"ok": False, "error": "not found"})
                    return True
                with open(full, "rb") as fh:
                    self._send(200, fh.read(), "font/woff2")
                return True
            if path in STATIC_FILES:
                rel, content_type = STATIC_FILES[path]
                full = os.path.join(ROOT, rel)
                if not os.path.exists(full):
                    self._json(404, {"ok": False, "error": "not found"})
                    return True
                with open(full, "rb") as fh:
                    self._send(200, fh.read(), content_type)
                return True
            return False

        def _login_page(self, query):
            nxt = safe_next_path(query.get("next", ["/"])[0])
            if not config.private:
                return self._redirect(nxt)
            if not config.auth.configured:
                return self._unconfigured("/login")
            if self._authed():
                return self._redirect(nxt)
            return self._send(200, render_login(nxt))

        def _auth_status(self):
            payload = {"ok": True, "private": config.private,
                       "demo": config.demo,
                       "auth_configured": bool(
                           config.private and config.auth.configured),
                       "authed": False}
            if self._authed():
                rp_id = config.auth.rp_for(
                    origin=_origin_of(self.headers.get("Origin") or ""),
                    host=self.headers.get("Host"))
                payload["authed"] = True
                payload["rp_id"] = rp_id
                payload["enrolled"] = config.auth.enrolled_count(rp_id)
            return self._json(200, payload)

        def _auth_summary(self):
            # doctor probe contract: configured + enrolled_by_rp,
            # top-level and under auth (casu summary shape).
            summary = config.auth.summary() if config.private else {
                "configured": False, "enrolled": None, "enrolled_by_rp": {}}
            return self._json(200, {
                "ok": True, "private": config.private, "demo": config.demo,
                "authed": self._authed(),
                "configured": summary["configured"],
                "enrolled_by_rp": summary["enrolled_by_rp"],
                "auth": summary})

        def _auth_post(self, path):
            if not config.private:
                return self._json(404, {"ok": False, "error": "not found"})
            if not config.auth.configured:
                return self._json(503, {"ok": False,
                                        "error": "auth not configured"})
            authed = self._authed()
            # cookie-authenticated posts must prove same-origin;
            # login posts are checked when they carry an origin.
            if not self._csrf_ok(require=authed):
                return self._json(403, {"ok": False,
                                        "error": "origin not allowed"})
            if path == "/api/auth/logout":
                return self._json(
                    200, {"ok": True},
                    headers=[("Set-Cookie",
                              config.auth.clear_cookie(self._is_https()))])
            try:
                body = self._read_json()
            except Exception as exc:
                return self._json(400, {"ok": False, "error": str(exc)})
            if path == "/api/auth":
                return self._passcode_login(body)
            return self._passkey(body, authed)

        def _passcode_login(self, body):
            ip = self.client_address[0] if self.client_address else "?"
            if config.auth.rate_limited(ip):
                return self._json(429, {"ok": False,
                                        "error": "too many attempts"})
            if not config.auth.passcode_matches(body.get("passcode")):
                config.auth.note_fail(ip)
                return self._json(401, {"ok": False,
                                        "error": "unauthorized"})
            config.auth.note_success(ip)
            token, exp = config.auth.sign_session()
            return self._json(
                200, {"ok": True, "exp": exp},
                headers=[("Set-Cookie",
                          config.auth.cookie(token, self._is_https()))])

        def _passkey(self, body, authed):
            code, payload = config.auth.passkey_action(
                body, authed,
                origin=_origin_of(self.headers.get("Origin") or ""),
                host=self.headers.get("Host"))
            headers = []
            if code == 200 and payload.pop("login", False):
                token, exp = config.auth.sign_session()
                payload["exp"] = exp
                headers.append(("Set-Cookie",
                                config.auth.cookie(token, self._is_https())))
            return self._json(code, payload, headers=headers)

        def _route_get(self, path, query):
            auth_state = "private" if config.private else None
            with db_lock:
                if path == "/":
                    return self._send(200, render_days(
                        days(conn), config.demo, auth_state=auth_state))
                if path == "/trips":
                    return self._send(200, render_trips(
                        journeys(conn), config.demo, auth_state=auth_state))
                if path == "/patterns":
                    return self._send(200, render_patterns(
                        patterns(conn), config.demo, auth_state=auth_state))
                if path == "/import":
                    return self._send(200, render_import(
                        config.demo, auth_state=auth_state))
                if path.startswith("/day/") or path.startswith("/api/day/"):
                    date = path.rsplit("/", 1)[1]
                    if len(date) != 10 or date[4] != "-" or date[7] != "-" \
                            or not (date[:4] + date[5:7] + date[8:]).isdigit():
                        return self._json(404, {"ok": False,
                                                "error": "not found"})
                    detail = day_detail(conn, date)
                    if path.startswith("/api/"):
                        return self._json(200, detail)
                    return self._send(200, render_day(
                        detail, config.demo, auth_state=auth_state))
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

        def _import(self, query):
            # private import is cookie-authenticated: same-origin
            # origin/referer required, on top of the session gate
            # already applied in _route.
            if config.private and not self._csrf_ok(require=True):
                return self._json(403, {"ok": False,
                                        "error": "origin not allowed"})
            if config.demo:
                return self._json(403, {
                    "ok": False,
                    "error": "this deployment runs on synthetic data; "
                             "run your own copy to import yours",
                })
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0 or length > MAX_IMPORT_BYTES:
                return self._json(413, {
                    "ok": False,
                    "error": f"import size must be 1..{MAX_IMPORT_BYTES} bytes"})
            filename = query.get("filename", ["import.json"])[0]
            data = self.rfile.read(length)
            try:
                batches = parse_import_bytes(filename, data)
                deduped = dedupe_batches(batches)
            except Exception as exc:
                return self._json(400, {"ok": False, "error": str(exc)})
            with db_lock:
                results = []
                for batch in batches:
                    name = batch["filename"] + (
                        "!" + batch["member"] if batch.get("member") else "")
                    results.append({"file": name, **import_batch(
                        conn, batch["source"], name, batch["content"],
                        samples=batch["samples"],
                        segments=batch["segments"])})
                rebuilt = rebuild_legs(conn)
            total = {k: sum(r.get(k, 0) for r in results)
                     for k in ("inserted", "skipped", "deduped")}
            total["deduped"] = deduped
            return self._json(200, {"ok": True, **total, **rebuilt,
                                    "batches": results})

    return Handler


class _ActivatedServer(ThreadingHTTPServer):
    """socket-activated: systemd already bound + listening on fd 3."""
    daemon_threads = True

    def server_bind(self):
        pass

    def server_activate(self):
        pass


def _listen_fds(env):
    try:
        return int(env.get("LISTEN_FDS") or 0)
    except (TypeError, ValueError):
        return 0


def make_server(env=None, host=None, port=None, listen_fd=None):
    config = Config(env)
    conn = open_db(config.db_path)
    if config.demo:
        seed_demo(conn)
    tracker = IdleTracker()
    handler = make_handler(config, conn, tracker)
    activated = listen_fd is not None or (
        _listen_fds(config.env) >= 1
        and str(config.env.get("LISTEN_PID") or os.getpid()) == str(os.getpid()))
    if activated:
        fd = 3 if listen_fd is None else listen_fd
        sock = socket.socket(fileno=os.dup(fd))
        server = _ActivatedServer(sock.getsockname(), handler,
                                  bind_and_activate=False)
        server.socket.close()  # constructor's placeholder socket
        server.socket = sock
    else:
        server = ThreadingHTTPServer(
            (host or config.host,
             config.port if port is None else port), handler)
        server.daemon_threads = True
    server.config = config
    server.idle_tracker = tracker
    return server


def serve(server, idle_seconds=None):
    if idle_seconds is None:
        idle_seconds = server.config.idle_exit_seconds
    stop = threading.Event()
    monitor = None
    if idle_seconds > 0:
        def watch():
            interval = min(0.5, max(0.05, idle_seconds / 4))
            while not stop.wait(interval):
                if server.idle_tracker.should_exit(idle_seconds):
                    server.shutdown()
                    return
        monitor = threading.Thread(target=watch, daemon=True,
                                   name="wanderlust-idle-exit")
        monitor.start()
    try:
        server.serve_forever(poll_interval=0.2)
    finally:
        stop.set()
        server.server_close()
        if monitor is not None:
            monitor.join(timeout=2)


def main():
    server = make_server()
    config = server.config
    where = "socket-activated fd 3" if isinstance(
        server, _ActivatedServer) else (
            f"{config.host}:{config.port}")
    print(f"wanderlust {__version__} listening on {where} "
          f"demo={config.demo} private={config.private} "
          f"auth_configured={bool(config.private and config.auth.configured)} "
          f"idle_exit={config.idle_exit_seconds:g}s", flush=True)
    if config.private and not config.auth.configured:
        # names only, never values; gated surfaces answer 503.
        print("wanderlust private auth not configured; missing: "
              + "; ".join(config.auth.missing()), flush=True)
    serve(server)


if __name__ == "__main__":
    main()
