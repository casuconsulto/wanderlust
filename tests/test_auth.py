"""private-mode unified-auth tests: synthetic IdP stub, oidc
redirect/callback, scope guard, csrf import, old cookie refused,
public demo untouched."""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..",
                                "server", "wanderlust"))
import oidc_auth  # noqa: F401

# synthetic IdP stub for unified-auth tests: authorize/token/
# userinfo/introspect/jwks over local http, es256 id_tokens signed
# with a fixed test key (pure-python sign; the helper verifies).
# grant_scopes=None grants everything requested; set a list to
# simulate a read-only principal. revoke() flips introspection.
import base64, hashlib, json, secrets, threading, time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import oidc_auth

_D = 0x1F2E3D4C5B6A79880123456789ABCDEF0F1E2D3C4B5A69788796A5B4C3D2E1F0
_PRIME, _A, _GX, _GY, _N = oidc_auth._P256
_PUB = oidc_auth._ec_mul(_D, (_GX, _GY), _PRIME, _A)


def _b64u(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _sign_id_token(issuer, client_id, nonce, principal_id, username):
    head = _b64u(json.dumps({"alg": "ES256", "kid": "stub1",
                             "typ": "JWT"}).encode())
    now = int(time.time())
    pay = _b64u(json.dumps({
        "iss": issuer, "sub": principal_id, "aud": client_id,
        "exp": now + 600, "iat": now, "nonce": nonce,
        "preferred_username": username, "name": username}).encode())
    z = int.from_bytes(
        hashlib.sha256(f"{head}.{pay}".encode()).digest(), "big")
    while True:
        k = secrets.randbelow(_N - 1) + 1
        r = oidc_auth._ec_mul(k, (_GX, _GY), _PRIME, _A)[0] % _N
        if r:
            s = pow(k, -1, _N) * (z + r * _D) % _N
            if s:
                break
    sig = _b64u(r.to_bytes(32, "big") + s.to_bytes(32, "big"))
    return f"{head}.{pay}.{sig}"


class StubIdP:
    def __init__(self, client_id, client_secret,
                 principal_id="principal-test-1", username="oz"):
        self.client_id = client_id
        self.client_secret = client_secret
        self.principal_id = principal_id
        self.username = username
        self.grant_scopes = None
        self.codes = {}
        self.tokens = {}
        stub = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _json(self, code, obj):
                body = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                u = urllib.parse.urlparse(self.path)
                q = {k: v[0] for k, v in
                     urllib.parse.parse_qs(u.query).items()}
                if u.path == "/authorize":
                    code = secrets.token_urlsafe(24)
                    stub.codes[code] = {
                        "challenge": q.get("code_challenge"),
                        "nonce": q.get("nonce"),
                        "scope": q.get("scope", ""),
                        "redirect_uri": q.get("redirect_uri"),
                        "client_id": q.get("client_id")}
                    loc = q["redirect_uri"] + "?" + \
                        urllib.parse.urlencode(
                            {"code": code, "state": q.get("state", "")})
                    self.send_response(303)
                    self.send_header("location", loc)
                    self.send_header("content-length", "0")
                    self.end_headers()
                elif u.path == "/jwks.json":
                    self._json(200, {"keys": [{
                        "kty": "EC", "crv": "P-256", "kid": "stub1",
                        "alg": "ES256", "use": "sig",
                        "x": _b64u(_PUB[0].to_bytes(32, "big")),
                        "y": _b64u(_PUB[1].to_bytes(32, "big"))}]})
                elif u.path == "/userinfo":
                    tok = (self.headers.get("authorization") or "")[7:]
                    if tok not in stub.tokens:
                        return self._json(401, {"error": "invalid_token"})
                    self._json(200, {
                        "sub": stub.principal_id,
                        "preferred_username": stub.username,
                        "name": stub.username, "roles": ["admin"]})
                else:
                    self._json(404, {"error": "not found"})

            def do_POST(self):
                n = int(self.headers.get("content-length") or 0)
                form = {k: v[0] for k, v in urllib.parse.parse_qs(
                    self.rfile.read(n).decode()).items()}
                u = urllib.parse.urlparse(self.path)
                if u.path == "/token":
                    row = stub.codes.pop(form.get("code"), None)
                    challenge = _b64u(hashlib.sha256(
                        form.get("code_verifier", "").encode()).digest())
                    if (not row or form.get("client_id") != stub.client_id
                            or form.get("client_secret")
                            != stub.client_secret
                            or form.get("redirect_uri")
                            != row["redirect_uri"]
                            or challenge != row["challenge"]):
                        return self._json(400, {"error": "invalid_grant"})
                    requested = row["scope"].split()
                    granted = requested if stub.grant_scopes is None \
                        else [s for s in requested
                              if s in stub.grant_scopes
                              or s in ("openid", "profile")]
                    access = secrets.token_urlsafe(32)
                    stub.tokens[access] = {"scope": " ".join(granted),
                                           "active": True}
                    self._json(200, {
                        "access_token": access, "token_type": "Bearer",
                        "expires_in": 3600, "scope": " ".join(granted),
                        "id_token": _sign_id_token(
                            stub.issuer, stub.client_id, row["nonce"],
                            stub.principal_id, stub.username)})
                elif u.path == "/introspect":
                    if form.get("client_secret") != stub.client_secret:
                        return self._json(401,
                                          {"error": "invalid_client"})
                    row = stub.tokens.get(form.get("token"))
                    if not row or not row["active"]:
                        return self._json(200, {"active": False})
                    self._json(200, {
                        "active": True, "sub": stub.principal_id,
                        "client_id": stub.client_id,
                        "scope": row["scope"]})
                else:
                    self._json(404, {"error": "not found"})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.server.daemon_threads = True
        self.issuer = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever,
                         daemon=True).start()

    def revoke_all(self):
        for row in self.tokens.values():
            row["active"] = False

    def stop(self):
        self.server.shutdown()


# ---- app under test -------------------------------------------------
import importlib.util
import os, sys, tempfile, threading, unittest
import urllib.error, urllib.parse, urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "server"))
_spec = importlib.util.spec_from_file_location(
    "wanderlust_app",
    os.path.join(os.path.dirname(__file__), "..", "server", "app.py"))
app = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(app)

HOST = "wanderlust-private.casuconsulto.click"
ORIGIN = f"https://{HOST}"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


class HttpFixture:
    def __init__(self, env):
        self.server = app.make_server(env, host="127.0.0.1", port=0)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(
            target=self.server.serve_forever,
            kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()
        self.opener = urllib.request.build_opener(NoRedirect)

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def call(self, path, method="GET", body=None, raw=None, headers=None):
        data = raw
        hdrs = dict(headers or {})
        if body is not None:
            data = json.dumps(body).encode()
            hdrs.setdefault("content-type", "application/json")
        if path.startswith("http"):
            url = path
        else:
            url = self.base + path
        req = urllib.request.Request(url, method=method, data=data,
                                     headers=hdrs)
        try:
            with self.opener.open(req, timeout=5) as resp:
                return resp.status, resp.headers, resp.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers, e.read()

    def json(self, path, **kw):
        code, headers, body = self.call(path, **kw)
        return code, headers, json.loads(body or b"{}")


class PrivateOidcTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.stub = StubIdP("wanderlust-private", "test-client-secret")

    @classmethod
    def tearDownClass(cls):
        cls.stub.stop()

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.http = HttpFixture(self.private_env())

    def tearDown(self):
        self.http.close()

    def private_env(self, **overrides):
        env = {
            "WANDERLUST_PRIVATE": "1",
            "WANDERLUST_DB": os.path.join(self.tmp, "w.db"),
            "AUTH_ISSUER": self.stub.issuer,
            "AUTH_CLIENT_WANDERLUST_PRIVATE_SECRET":
                "test-client-secret",
            "WANDERLUST_OIDC_REDIRECT_URI":
                "https://wanderlust-private.casuconsulto.click"
                "/auth/callback",
            "WANDERLUST_OIDC_SESSION_FILE":
                os.path.join(self.tmp, "oidc-sessions.json"),
            "WANDERLUST_ORIGINS": ORIGIN,
        }
        env.update(overrides)
        return {k: v for k, v in env.items() if v is not None}

    def login(self, grant_scopes=None):
        self.stub.grant_scopes = grant_scopes
        code, headers, _ = self.http.call("/login?next=/trips")
        self.assertEqual(code, 303)
        pending = headers["set-cookie"].split(";")[0]
        self.assertTrue(
            pending.startswith("__Host-wanderlust_session_pending="))
        loc = headers["location"]
        q = urllib.parse.parse_qs(urllib.parse.urlparse(loc).query)
        self.assertEqual(q["client_id"], ["wanderlust-private"])
        self.assertEqual(q["code_challenge_method"], ["S256"])
        self.assertIn("wanderlust:private:read", q["scope"][0])
        code, headers, _ = self.http.call(loc)
        self.assertEqual(code, 303)
        cb = headers["location"]
        path = cb[cb.index("/auth/callback"):]
        code, headers, _ = self.http.call(
            path, headers={"cookie": pending})
        self.assertEqual(code, 303)
        self.assertEqual(headers["location"], "/trips")
        cookies = headers.get_all("set-cookie")
        sess = [c for c in cookies
                if c.startswith("__Host-wanderlust_session=")][0]
        self.assertIn("HttpOnly", sess)
        self.assertIn("Secure", sess)
        self.assertIn("SameSite=Lax", sess)
        self.assertIn("Max-Age=86400", sess)
        self.assertTrue(any(c.startswith("wanderlust_session=;")
                            for c in cookies))
        cookie = sess.split(";")[0]
        code, _h, out = self.http.json(
            "/api/auth/status", headers={"cookie": cookie})
        self.assertEqual(out["principal_id"], "principal-test-1")
        return cookie, out["csrf"]

    def test_unauth_gates_no_data_no_counts(self):
        for pane in ("/", "/trips", "/patterns", "/import"):
            code, headers, body = self.http.call(pane)
            self.assertEqual(code, 303, pane)
            self.assertEqual(
                headers.get("location"),
                f"/login?next={urllib.parse.quote(pane, safe='/')}")
            self.assertNotIn(b"days recorded", body)
        for path in ("/api/days", "/api/journeys", "/api/patterns",
                     "/api/export/json", "/api/export/fhir",
                     "/api/export/healthkit"):
            code, _h, out = self.http.json(path)
            self.assertEqual(code, 401, path)
            self.assertNotIn("counts", out)
        code, _h, out = self.http.json(
            "/api/import?filename=x.json", method="POST", raw=b"{}")
        self.assertEqual(code, 401)
        code, _h, out = self.http.json("/healthz")
        self.assertEqual(code, 200)
        self.assertTrue(out["auth_configured"])
        self.assertNotIn("counts", out)
        # old cookie never accepted
        code, _h, _b = self.http.call(
            "/", headers={"cookie": "wanderlust_session=whatever"})
        self.assertEqual(code, 303)
        # static assets for theme stay open
        for asset in ("/style.css", "/app.js", "/themes.css",
                      "/fonts.css"):
            self.assertEqual(self.http.call(asset)[0], 200, asset)

    def test_doctor_probe_contract(self):
        code, _h, out = self.http.json("/api/auth")
        self.assertEqual(code, 200)
        self.assertTrue(out["configured"])
        self.assertEqual(out["enrolled_by_rp"], {})
        self.assertTrue(out["auth"]["configured"])
        self.assertEqual(out["auth"]["oidc_client"],
                         "wanderlust-private")
        # passcode/passkey posts are gone
        for path in ("/api/auth", "/api/auth/passkey"):
            code, _h, _o = self.http.json(
                path, method="POST", body={"passcode": "x"})
            self.assertIn(code, (401, 404, 405), path)

    def test_login_chrome_logout_and_csrf_import(self):
        cookie, csrf = self.login()
        code, _h, body = self.http.call("/", headers={"cookie": cookie})
        self.assertEqual(code, 200)
        self.assertIn(b"log out", body)
        self.assertNotIn(b"enroll passkey", body)
        self.assertNotIn(b"auth-passcode", body)
        payload = json.dumps({"samples": [
            {"kind": "steps", "start": "2026-12-01T00:00:00Z",
             "end": "2026-12-02T00:00:00Z", "value": 8432,
             "unit": "count"}], "segments": []}).encode()
        # import without csrf token: refused
        code, _h, _o = self.http.json(
            "/api/import?filename=x.json", method="POST", raw=payload,
            headers={"cookie": cookie, "origin": ORIGIN})
        self.assertEqual(code, 403)
        # csrf but evil origin: refused
        code, _h, _o = self.http.json(
            "/api/import?filename=x.json", method="POST", raw=payload,
            headers={"cookie": cookie, "x-csrf-token": csrf,
                     "origin": "https://evil.example"})
        self.assertEqual(code, 403)
        # csrf + allowlisted origin: import runs
        code, _h, out = self.http.json(
            "/api/import?filename=x.json", method="POST", raw=payload,
            headers={"cookie": cookie, "x-csrf-token": csrf,
                     "origin": ORIGIN})
        self.assertEqual(code, 200, out)
        self.assertTrue(out["ok"])
        # logout needs csrf, then gates again
        code, _h, _o = self.http.json(
            "/api/auth/logout", method="POST", body={},
            headers={"cookie": cookie, "origin": ORIGIN})
        self.assertEqual(code, 403)
        code, headers, _o = self.http.json(
            "/api/auth/logout", method="POST", body={},
            headers={"cookie": cookie, "x-csrf-token": csrf,
                     "origin": ORIGIN})
        self.assertIn(code, (200, 303))
        code, _h, _b = self.http.call("/", headers={"cookie": cookie})
        self.assertEqual(code, 303)

    def test_no_scope_no_read(self):
        # principal granted nothing beyond openid/profile: session
        # mints but the read scope guard refuses data.
        cookie, csrf = self.login(grant_scopes=[])
        code, _h, out = self.http.json(
            "/api/days", headers={"cookie": cookie})
        self.assertEqual(code, 401)

    def test_unconfigured_fails_closed(self):
        http = HttpFixture(self.private_env(
            AUTH_CLIENT_WANDERLUST_PRIVATE_SECRET=None))
        try:
            code, _h, _b = http.call("/login")
            self.assertEqual(code, 503)
            code, _h, out = http.json("/api/days")
            self.assertEqual(code, 503)
            code, _h, out = http.json("/healthz")
            self.assertFalse(out["auth_configured"])
        finally:
            http.close()

    def test_public_demo_untouched(self):
        http = HttpFixture({
            "WANDERLUST_DEMO": "1",
            "WANDERLUST_DB": os.path.join(self.tmp, "demo.db")})
        try:
            code, _h, body = http.call("/")
            self.assertEqual(code, 200)
            code, headers, _b = http.call("/login")
            self.assertEqual(code, 302)
            code, _h, out = http.json("/api/auth/status")
            self.assertFalse(out["private"])
        finally:
            http.close()


if __name__ == "__main__":
    unittest.main()
