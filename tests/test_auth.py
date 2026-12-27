"""private-mode auth tests: synthetic ES256 authenticator adapted
from casu tests/test_preview_server.py, plus http gate flow.
all credentials here are synthetic test values."""

import hashlib
import importlib.util
import json
import os
import socket
import stat
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "server"))

from wanderlust import auth as auth_mod
from wanderlust.auth import Auth, AuthStoreError
from wanderlust.render import render_login

_spec = importlib.util.spec_from_file_location(
    "wanderlust_app",
    os.path.join(os.path.dirname(__file__), "..", "server", "app.py"))
app = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(app)

HOST = "wanderlust-private.casuconsulto.click"
ORIGIN = f"https://{HOST}"
PASSCODE = "test-passcode-123"


def private_env(tmp, **overrides):
    env = {
        "WANDERLUST_PRIVATE": "1",
        "WANDERLUST_DB": ":memory:",
        "WANDERLUST_PASSCODE_HASH": hashlib.sha256(
            PASSCODE.encode()).hexdigest(),
        "WANDERLUST_SECRET": "test-secret-not-real",
        "WANDERLUST_AUTH_STORE": os.path.join(tmp, "passkeys.json"),
        "WANDERLUST_ORIGINS": ORIGIN,
    }
    env.update(overrides)
    return {k: v for k, v in env.items() if v is not None}


# synthetic ES256 authenticator (casu pattern) -------------------------------

def _cbor(v):
    if isinstance(v, int):
        return _cbor_head(0, v) if v >= 0 else _cbor_head(1, -1 - v)
    if isinstance(v, bytes):
        return _cbor_head(2, len(v)) + v
    if isinstance(v, str):
        b = v.encode()
        return _cbor_head(3, len(b)) + b
    if isinstance(v, dict):
        out = _cbor_head(5, len(v))
        for k, val in v.items():
            out += _cbor(k) + _cbor(val)
        return out
    raise TypeError(v)


def _cbor_head(major, arg):
    mt = major << 5
    if arg < 24:
        return bytes([mt | arg])
    if arg < 256:
        return bytes([mt | 24, arg])
    if arg < 65536:
        return bytes([mt | 25]) + arg.to_bytes(2, "big")
    return bytes([mt | 26]) + arg.to_bytes(4, "big")


class SyntheticAuthenticator:
    def __init__(self, rp_id=HOST, origin=ORIGIN,
                 cred_id=b"wanderlust-test-credential-1"):
        prime, a, _b, gx, gy, n = auth_mod._P256
        self.prime, self.a, self.n = prime, a, n
        self.d = 0xC0FFEE1234567890ABCDEF1234567890ABCDEF1234567890ABCDEF12345678 % n
        self.q = auth_mod._ec_mul(self.d, (gx, gy), prime, a)
        self.cred_id = cred_id
        self.counter = 0
        self.rp_id, self.origin = rp_id, origin

    def _auth_data(self, flags, attested=False):
        out = hashlib.sha256(self.rp_id.encode()).digest() + bytes([flags]) \
            + self.counter.to_bytes(4, "big")
        if attested:
            cose = {1: 2, 3: -7, -1: 1,
                    -2: self.q[0].to_bytes(32, "big"),
                    -3: self.q[1].to_bytes(32, "big")}
            out += b"\x00" * 16 + len(self.cred_id).to_bytes(2, "big") \
                + self.cred_id + _cbor(cose)
        return out

    def _client_data(self, typ, challenge, origin=None):
        return json.dumps({"type": typ, "challenge": challenge,
                           "origin": origin or self.origin,
                           "crossOrigin": False}).encode()

    def register_credential(self, challenge, origin=None):
        self.counter += 1
        att = _cbor({"fmt": "none", "attStmt": {},
                     "authData": self._auth_data(0x41, attested=True)})
        return {"id": auth_mod.b64u(self.cred_id), "response": {
            "clientDataJSON": auth_mod.b64u(
                self._client_data("webauthn.create", challenge, origin)),
            "attestationObject": auth_mod.b64u(att)}}

    def login_credential(self, challenge, origin=None, bad_sig=False):
        self.counter += 1
        auth_data = self._auth_data(0x01)
        client = self._client_data("webauthn.get", challenge, origin)
        signed = auth_data + hashlib.sha256(client).digest()
        z = int.from_bytes(hashlib.sha256(signed).digest(), "big")
        k = 0xABCDEF1234567890ABCDEF1234567890ABCDEF1234567890ABCDEF1234567890 % self.n
        prime, a, _b, gx, gy, n = auth_mod._P256
        r = auth_mod._ec_mul(k, (gx, gy), prime, a)[0] % n
        s = pow(k, -1, n) * (z + r * self.d) % n
        if bad_sig:
            s = (s + 1) % n

        def der_int(x):
            b = x.to_bytes((x.bit_length() + 7) // 8 or 1, "big")
            if b[0] & 0x80:
                b = b"\x00" + b
            return b"\x02" + bytes([len(b)]) + b

        body = der_int(r) + der_int(s)
        sig = b"\x30" + bytes([len(body)]) + body
        return {"id": auth_mod.b64u(self.cred_id), "response": {
            "clientDataJSON": auth_mod.b64u(client),
            "authenticatorData": auth_mod.b64u(auth_data),
            "signature": auth_mod.b64u(sig)}}


def enroll(auth, authn=None):
    """register-options -> register on an Auth object; returns authn."""
    authn = authn or SyntheticAuthenticator()
    code, opts = auth.passkey_action({"action": "register-options"},
                                     authed=True, origin=ORIGIN)
    assert code == 200, opts
    cred = authn.register_credential(opts["options"]["challenge"])
    code, out = auth.passkey_action(
        {"action": "register", "token": opts["token"], "credential": cred,
         "transports": ["internal", "hybrid"]}, authed=True, origin=ORIGIN)
    assert code == 200, out
    return authn


class AuthUnitTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.auth = Auth(env=private_env(self.tmp))

    def test_configured_and_default_origin_rp(self):
        self.assertTrue(self.auth.configured)
        self.assertEqual(self.auth.missing(), [])
        env = private_env(self.tmp, WANDERLUST_ORIGINS=None)
        defaulted = Auth(env=env)
        self.assertEqual(defaulted.origins, [ORIGIN])
        self.assertEqual(defaulted.rp_for(), HOST)
        self.assertEqual(defaulted.rp_for(host=HOST), HOST)

    def test_casu_env_fallback_names(self):
        env = private_env(
            self.tmp, WANDERLUST_PASSCODE_HASH=None, WANDERLUST_SECRET=None,
            CASU_UI_PASSCODE_HASH=hashlib.sha256(PASSCODE.encode()).hexdigest(),
            CASU_UI_SECRET="test-secret-not-real")
        auth = Auth(env=env)
        self.assertTrue(auth.configured)
        self.assertTrue(auth.passcode_matches(PASSCODE))

    def test_each_missing_piece_fails_closed(self):
        for drop in ("WANDERLUST_PASSCODE_HASH", "WANDERLUST_SECRET",
                     "WANDERLUST_AUTH_STORE"):
            auth = Auth(env=private_env(self.tmp, **{drop: None}))
            self.assertFalse(auth.configured, drop)
            self.assertTrue(auth.missing(), drop)
            self.assertEqual(
                auth.passkey_action({"action": "login-options"}, False)[0],
                503, drop)
        bad_origins = Auth(env=private_env(
            self.tmp, WANDERLUST_ORIGINS="https://evil.example/path"))
        self.assertFalse(bad_origins.configured)
        bad_hash = Auth(env=private_env(
            self.tmp, WANDERLUST_PASSCODE_HASH="not-a-hash"))
        self.assertFalse(bad_hash.configured)
        # no secret fallback to the passcode hash
        no_secret = Auth(env=private_env(self.tmp, WANDERLUST_SECRET=None))
        self.assertFalse(no_secret.passcode_matches(PASSCODE) and
                         no_secret.configured)

    def test_passcode_session_cookie(self):
        self.assertTrue(self.auth.passcode_matches(f" {PASSCODE} "))
        self.assertFalse(self.auth.passcode_matches("wrong"))
        token, _exp = self.auth.sign_session()
        self.assertTrue(self.auth.verify_session(token))
        self.assertFalse(self.auth.verify_session(token + "x"))
        self.assertTrue(self.auth.authed(
            {"Cookie": f"wanderlust_session={token}"}))
        self.assertFalse(self.auth.authed({"Cookie": "wanderlust_session=no"}))
        https_cookie = self.auth.cookie(token, https=True)
        for flag in ("HttpOnly", "SameSite=Strict", "Secure", "Path=/",
                     "Max-Age=86400"):
            self.assertIn(flag, https_cookie)
        self.assertNotIn("Secure", self.auth.cookie(token, https=False))
        self.assertIn("Max-Age=0", self.auth.clear_cookie(https=True))

    def test_rate_limit_brake(self):
        for _ in range(10):
            self.auth.note_fail("1.2.3.4")
        self.assertTrue(self.auth.rate_limited("1.2.3.4"))
        self.assertFalse(self.auth.rate_limited("5.6.7.8"))
        self.auth.note_success("1.2.3.4")
        self.assertFalse(self.auth.rate_limited("1.2.3.4"))

    def test_register_options_shape(self):
        code, _ = self.auth.passkey_action(
            {"action": "register-options"}, authed=False, origin=ORIGIN)
        self.assertEqual(code, 401)  # enrollment is session-only
        code, opts = self.auth.passkey_action(
            {"action": "register-options"}, authed=True, origin=ORIGIN)
        self.assertEqual(code, 200)
        o = opts["options"]
        self.assertEqual(o["rp"], {"id": HOST, "name": HOST})
        self.assertEqual(o["user"]["name"], f"oz@{HOST}")
        self.assertEqual(o["user"]["displayName"], f"oz@{HOST}")
        self.assertEqual(
            o["user"]["id"],
            auth_mod.b64u(hashlib.sha256(f"oz:{HOST}".encode()).digest()[:16]))
        sel = o["authenticatorSelection"]
        self.assertEqual(sel["residentKey"], "required")
        self.assertTrue(sel["requireResidentKey"])
        self.assertEqual([p["alg"] for p in o["pubKeyCredParams"]],
                         [-7, -8, -257])
        enroll(self.auth)
        code, opts = self.auth.passkey_action(
            {"action": "register-options"}, authed=True, origin=ORIGIN)
        excluded = opts["options"]["excludeCredentials"]
        self.assertEqual(len(excluded), 1)
        self.assertTrue({"internal", "hybrid"} <= set(excluded[0]["transports"]))

    def test_passkey_register_login_flow_and_store_mode(self):
        authn = enroll(self.auth)
        store = os.path.join(self.tmp, "passkeys.json")
        self.assertEqual(stat.S_IMODE(os.stat(store).st_mode), 0o600)
        code, opts = self.auth.passkey_action(
            {"action": "login-options"}, authed=False, origin=ORIGIN)
        self.assertEqual(code, 200)
        self.assertEqual(opts["options"]["rpId"], HOST)
        self.assertEqual(opts["options"]["allowCredentials"], [])
        cred = authn.login_credential(opts["options"]["challenge"])
        code, out = self.auth.passkey_action(
            {"action": "login", "token": opts["token"], "credential": cred},
            authed=False, origin=ORIGIN)
        self.assertEqual(code, 200, out)
        self.assertTrue(out["login"])
        self.assertEqual(self.auth.summary()["enrolled_by_rp"], {HOST: 1})
        self.assertEqual(
            self.auth.passkey_action({"action": "list"}, False)[0], 401)
        code, out = self.auth.passkey_action(
            {"action": "list"}, True, origin=ORIGIN)
        self.assertEqual(len(out["credentials"]), 1)
        code, out = self.auth.passkey_action(
            {"action": "remove", "id": out["credentials"][0]["id"]},
            True, origin=ORIGIN)
        self.assertEqual(out["count"], 0)

    def test_passkey_refusals(self):
        authn = SyntheticAuthenticator()
        code, opts = self.auth.passkey_action(
            {"action": "register-options"}, True, origin=ORIGIN)
        cred = authn.register_credential(opts["options"]["challenge"],
                                         origin="https://evil.example")
        code, out = self.auth.passkey_action(
            {"action": "register", "token": opts["token"], "credential": cred},
            True, origin=ORIGIN)
        self.assertEqual(code, 400)
        self.assertIn("origin", out["error"])

        authn = enroll(self.auth)
        # bad signature
        code, opts = self.auth.passkey_action(
            {"action": "login-options"}, False, origin=ORIGIN)
        cred = authn.login_credential(opts["options"]["challenge"],
                                      bad_sig=True)
        code, out = self.auth.passkey_action(
            {"action": "login", "token": opts["token"], "credential": cred},
            False, origin=ORIGIN)
        self.assertEqual(code, 401)
        # unknown credential
        code, opts = self.auth.passkey_action(
            {"action": "login-options"}, False, origin=ORIGIN)
        cred = authn.login_credential(opts["options"]["challenge"])
        cred["id"] = auth_mod.b64u(b"unknown-credential")
        code, out = self.auth.passkey_action(
            {"action": "login", "token": opts["token"], "credential": cred},
            False, origin=ORIGIN)
        self.assertEqual(code, 401)
        self.assertIn("enroll passkey on this device", out["error"])
        # good login, then counter replay refused
        code, opts = self.auth.passkey_action(
            {"action": "login-options"}, False, origin=ORIGIN)
        cred = authn.login_credential(opts["options"]["challenge"])
        code, _ = self.auth.passkey_action(
            {"action": "login", "token": opts["token"], "credential": cred},
            False, origin=ORIGIN)
        self.assertEqual(code, 200)
        authn.counter -= 1  # replay the same counter value
        code, opts = self.auth.passkey_action(
            {"action": "login-options"}, False, origin=ORIGIN)
        cred = authn.login_credential(opts["options"]["challenge"])
        code, out = self.auth.passkey_action(
            {"action": "login", "token": opts["token"], "credential": cred},
            False, origin=ORIGIN)
        self.assertEqual(code, 401)
        self.assertIn("counter", out["error"])
        # challenge token binds purpose: login token cannot register
        code, opts = self.auth.passkey_action(
            {"action": "login-options"}, False, origin=ORIGIN)
        other = SyntheticAuthenticator(cred_id=b"wanderlust-test-credential-2")
        cred = other.register_credential(opts["options"]["challenge"])
        code, out = self.auth.passkey_action(
            {"action": "register", "token": opts["token"], "credential": cred},
            True, origin=ORIGIN)
        self.assertEqual(code, 400)
        self.assertIn("challenge", out["error"])

    def test_corrupt_store_fails_closed_never_overwritten(self):
        store = os.path.join(self.tmp, "passkeys.json")
        with open(store, "w", encoding="utf-8") as fh:
            fh.write("{not json")
        auth = Auth(env=private_env(self.tmp))
        self.assertFalse(auth.configured)
        with self.assertRaises(AuthStoreError):
            auth.load_creds()
        self.assertEqual(
            auth.passkey_action({"action": "login-options"}, False)[0], 503)
        self.assertEqual(
            auth.passkey_action({"action": "register-options"}, True)[0], 503)
        with open(store, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "{not json")
        # valid json, wrong shape is corrupt too
        with open(store, "w", encoding="utf-8") as fh:
            fh.write('{"id": "x"}')
        self.assertFalse(Auth(env=private_env(self.tmp)).configured)

    def test_login_html_shape(self):
        page = render_login("/trips")
        self.assertIn("unlock with passkey", page)
        self.assertIn('autocomplete="current-password"', page)
        self.assertNotIn('autocomplete="off"', page)
        self.assertIn('aria-live="polite"', page)
        self.assertIn('data-next="/trips"', page)
        self.assertNotIn("/api/export/", page)
        # open redirect attempts collapse to /
        self.assertIn('data-next="/"', render_login("https://evil.example"))


# http flow -------------------------------------------------------------------

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


class HttpFixture:
    def __init__(self, env):
        self.server = app.make_server(env, host="127.0.0.1", port=0)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(
            target=self.server.serve_forever, kwargs={"poll_interval": 0.05},
            daemon=True)
        self.thread.start()
        self.opener = urllib.request.build_opener(_NoRedirect)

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
        req = urllib.request.Request(self.base + path, method=method,
                                     data=data, headers=hdrs)
        try:
            with self.opener.open(req, timeout=5) as resp:
                return resp.status, resp.headers, resp.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers, e.read()

    def json(self, path, **kw):
        code, headers, body = self.call(path, **kw)
        return code, headers, json.loads(body or b"{}")

    def passcode_cookie(self, headers=None):
        code, resp_headers, out = self.json(
            "/api/auth", method="POST", body={"passcode": PASSCODE},
            headers=headers)
        assert code == 200, out
        return resp_headers.get("set-cookie").split(";")[0]


class HttpPrivateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.http = HttpFixture(private_env(self.tmp))

    def tearDown(self):
        self.http.close()

    def test_unauth_gates_no_data_no_counts(self):
        for pane in ("/", "/trips", "/patterns", "/import"):
            code, headers, body = self.http.call(pane)
            self.assertEqual(code, 302, pane)
            self.assertEqual(headers.get("location"),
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
        self.assertEqual(out, {"ok": True, "service": "wanderlust",
                               "version": app.__version__, "demo": False,
                               "auth_configured": True})
        code, _h, out = self.http.json("/api/auth/status")
        self.assertEqual((out["authed"], out["auth_configured"]),
                         (False, True))
        self.assertNotIn("enrolled", out)
        # login + static assets for login/theme stay open
        code, _h, body = self.http.call("/login?next=/trips")
        self.assertEqual(code, 200)
        self.assertIn(b"unlock with passkey", body)
        self.assertIn(b'autocomplete="current-password"', body)
        self.assertNotIn(b'autocomplete="off"', body)
        for asset in ("/style.css", "/app.js", "/themes.css", "/fonts.css"):
            self.assertEqual(self.http.call(asset)[0], 200, asset)

    def test_doctor_probe_contract(self):
        code, _h, out = self.http.json("/api/auth")
        self.assertEqual(code, 200)
        self.assertTrue(out["configured"])
        self.assertEqual(out["enrolled_by_rp"], {})
        self.assertTrue(out["auth"]["configured"])
        self.assertIn("enrolled_by_rp", out["auth"])
        code, _h, out = self.http.json(
            "/api/auth/passkey", method="POST",
            body={"action": "login-options"},
            headers={"host": HOST})
        self.assertEqual(code, 200)
        self.assertEqual(out["options"]["rpId"], HOST)

    def test_passcode_login_cookie_and_chrome_state(self):
        code, _h, _out = self.http.json(
            "/api/auth", method="POST", body={"passcode": "wrong"})
        self.assertEqual(code, 401)
        code, headers, out = self.http.json(
            "/api/auth", method="POST", body={"passcode": PASSCODE})
        self.assertEqual(code, 200)
        cookie_header = headers.get("set-cookie")
        self.assertIn("wanderlust_session=", cookie_header)
        self.assertIn("HttpOnly", cookie_header)
        self.assertIn("SameSite=Strict", cookie_header)
        self.assertNotIn("Secure", cookie_header)  # plain http loopback
        cookie = cookie_header.split(";")[0]
        code, _h, body = self.http.call("/", headers={"cookie": cookie})
        self.assertEqual(code, 200)
        self.assertIn(b"enroll passkey on this device", body)
        self.assertIn(b"log out", body)
        self.assertNotIn(b"auth-passcode", body)  # field absent logged in
        code, _h, out = self.http.json("/healthz", headers={"cookie": cookie})
        self.assertNotIn("counts", out)
        self.assertTrue(out["auth_configured"])
        self.assertFalse(out["demo"])
        # logout clears and gates again
        code, headers, _out = self.http.json(
            "/api/auth/logout", method="POST", body={},
            headers={"cookie": cookie, "origin": ORIGIN})
        self.assertEqual(code, 200)
        self.assertIn("Max-Age=0", headers.get("set-cookie"))
        code, _h, _b = self.http.call(
            "/", headers={"cookie": "wanderlust_session="})
        self.assertEqual(code, 302)

    def test_secure_cookie_on_https(self):
        code, headers, _out = self.http.json(
            "/api/auth", method="POST", body={"passcode": PASSCODE},
            headers={"origin": ORIGIN, "x-forwarded-proto": "https",
                     "host": HOST})
        self.assertEqual(code, 200)
        self.assertIn("Secure", headers.get("set-cookie"))

    def test_csrf_origin_brake_and_import_gate(self):
        cookie = self.http.passcode_cookie()
        payload = json.dumps({"samples": [
            {"kind": "steps", "start": "2026-12-01T00:00:00Z",
             "end": "2026-12-02T00:00:00Z", "value": 8432,
             "unit": "count"}], "segments": []}).encode()
        # cookie-authenticated post without origin/referer: refused
        code, _h, _o = self.http.json(
            "/api/import?filename=x.json", method="POST", raw=payload,
            headers={"cookie": cookie})
        self.assertEqual(code, 403)
        # evil origin: refused even with the session cookie
        code, _h, _o = self.http.json(
            "/api/import?filename=x.json", method="POST", raw=payload,
            headers={"cookie": cookie, "origin": "https://evil.example"})
        self.assertEqual(code, 403)
        # allowlisted origin: import runs
        code, _h, out = self.http.json(
            "/api/import?filename=x.json", method="POST", raw=payload,
            headers={"cookie": cookie, "origin": ORIGIN})
        self.assertEqual(code, 200, out)
        self.assertTrue(out["ok"])
        # passcode login from an evil origin refused outright
        code, _h, _o = self.http.json(
            "/api/auth", method="POST", body={"passcode": PASSCODE},
            headers={"origin": "https://evil.example"})
        self.assertEqual(code, 403)

    def test_passkey_http_register_then_login_mints_cookie(self):
        cookie = self.http.passcode_cookie()
        authn = SyntheticAuthenticator()
        code, _h, _o = self.http.json(
            "/api/auth/passkey", method="POST",
            body={"action": "register-options"}, headers={"origin": ORIGIN})
        self.assertEqual(code, 401)  # enrollment needs the session
        code, _h, opts = self.http.json(
            "/api/auth/passkey", method="POST",
            body={"action": "register-options"},
            headers={"cookie": cookie, "origin": ORIGIN})
        self.assertEqual(code, 200, opts)
        self.assertEqual(opts["options"]["rp"]["name"], HOST)
        cred = authn.register_credential(opts["options"]["challenge"])
        code, _h, out = self.http.json(
            "/api/auth/passkey", method="POST",
            body={"action": "register", "token": opts["token"],
                  "credential": cred, "transports": ["internal", "hybrid"]},
            headers={"cookie": cookie, "origin": ORIGIN})
        self.assertEqual((code, out["count"]), (200, 1), out)
        code, _h, out = self.http.json("/api/auth")
        self.assertEqual(out["enrolled_by_rp"], {HOST: 1})
        # logged-out passkey login mints the identical session cookie
        code, _h, opts = self.http.json(
            "/api/auth/passkey", method="POST",
            body={"action": "login-options"}, headers={"origin": ORIGIN})
        cred = authn.login_credential(opts["options"]["challenge"])
        code, headers, out = self.http.json(
            "/api/auth/passkey", method="POST",
            body={"action": "login", "token": opts["token"],
                  "credential": cred}, headers={"origin": ORIGIN})
        self.assertEqual(code, 200, out)
        self.assertIn("wanderlust_session=", headers.get("set-cookie"))
        self.assertIn("HttpOnly", headers.get("set-cookie"))

    def test_passcode_rate_limit_http(self):
        http = HttpFixture(private_env(tempfile.mkdtemp()))
        try:
            for _ in range(10):
                code, _h, _o = http.json(
                    "/api/auth", method="POST", body={"passcode": "wrong"})
                self.assertEqual(code, 401)
            code, _h, _o = http.json(
                "/api/auth", method="POST", body={"passcode": PASSCODE})
            self.assertEqual(code, 429)
        finally:
            http.close()


class HttpDemoTest(unittest.TestCase):
    def test_demo_stays_open_synthetic_import_refused(self):
        http = HttpFixture({"WANDERLUST_DEMO": "1", "WANDERLUST_DB": ":memory:"})
        try:
            code, _h, body = http.call("/")
            self.assertEqual(code, 200)
            self.assertIn(b"synthetic data", body)
            self.assertNotIn(b"auth-passkey-enroll", body)
            code, _h, out = http.json("/healthz")
            self.assertTrue(out["demo"])
            self.assertIn("counts", out)  # preview health shape kept
            self.assertNotIn("auth_configured", out)
            self.assertEqual(http.json("/api/days")[0], 200)
            code, _h, out = http.json(
                "/api/import?filename=x.json", method="POST", raw=b"{}")
            self.assertEqual(code, 403)
            self.assertIn("synthetic", out["error"])
            code, headers, _b = http.call("/login")
            self.assertEqual((code, headers.get("location")), (302, "/"))
            code, _h, _o = http.json(
                "/api/auth", method="POST", body={"passcode": PASSCODE})
            self.assertEqual(code, 404)
            code, _h, out = http.json("/api/auth")
            self.assertFalse(out["configured"])
        finally:
            http.close()


class HttpUnconfiguredTest(unittest.TestCase):
    def test_private_unconfigured_fails_closed_503(self):
        http = HttpFixture({"WANDERLUST_PRIVATE": "1",
                            "WANDERLUST_DB": ":memory:"})
        try:
            code, _h, out = http.json("/healthz")
            self.assertEqual(code, 200)
            self.assertEqual(out["auth_configured"], False)
            self.assertEqual(out["demo"], False)
            self.assertNotIn("counts", out)
            for pane in ("/", "/trips", "/login"):
                self.assertEqual(http.call(pane)[0], 503, pane)
            self.assertEqual(http.json("/api/days")[0], 503)
            self.assertEqual(http.json(
                "/api/auth", method="POST",
                body={"passcode": PASSCODE})[0], 503)
            self.assertEqual(http.json(
                "/api/auth/passkey", method="POST",
                body={"action": "login-options"})[0], 503)
            self.assertEqual(http.call("/style.css")[0], 200)
            code, _h, out = http.json("/api/auth")
            self.assertFalse(out["configured"])
        finally:
            http.close()

    def test_private_corrupt_store_503(self):
        tmp = tempfile.mkdtemp()
        store = os.path.join(tmp, "passkeys.json")
        with open(store, "w", encoding="utf-8") as fh:
            fh.write("garbage")
        http = HttpFixture(private_env(tmp))
        try:
            code, _h, out = http.json("/healthz")
            self.assertEqual(out["auth_configured"], False)
            self.assertEqual(http.call("/")[0], 503)
            self.assertEqual(http.json(
                "/api/auth", method="POST",
                body={"passcode": PASSCODE})[0], 503)
            with open(store, encoding="utf-8") as fh:
                self.assertEqual(fh.read(), "garbage")
        finally:
            http.close()


class IdleSocketTest(unittest.TestCase):
    def test_idle_defaults_and_override(self):
        self.assertEqual(app.resolve_idle_exit({}, private=True), 600)
        self.assertEqual(app.resolve_idle_exit({}, private=False), 0)
        self.assertEqual(app.resolve_idle_exit(
            {"WANDERLUST_IDLE_EXIT_SECONDS": "30"}, private=False), 30)
        self.assertEqual(app.resolve_idle_exit(
            {"WANDERLUST_IDLE_EXIT_SECONDS": "0"}, private=True), 0)
        with self.assertRaises(ValueError):
            app.resolve_idle_exit(
                {"WANDERLUST_IDLE_EXIT_SECONDS": "-5"}, private=True)

    def test_tracker_never_exits_mid_request(self):
        now = [1000.0]
        tracker = app.IdleTracker(clock=lambda: now[0])
        now[0] += 601
        self.assertTrue(tracker.should_exit(600))
        tracker.begin()
        now[0] += 3600
        self.assertFalse(tracker.should_exit(600))  # active request
        tracker.end()
        self.assertFalse(tracker.should_exit(600))  # clock restarted
        now[0] += 600
        self.assertTrue(tracker.should_exit(600))
        self.assertFalse(tracker.should_exit(0))  # disabled

    def test_socket_activation_serves_on_passed_fd(self):
        sock = socket.socket()
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", 0))
        sock.listen(5)
        port = sock.getsockname()[1]
        env = {"WANDERLUST_DEMO": "1", "WANDERLUST_DB": ":memory:",
               "LISTEN_FDS": "1"}
        server = app.make_server(env, listen_fd=sock.fileno())
        sock.close()
        thread = threading.Thread(target=server.serve_forever,
                                  kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        try:
            with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/healthz", timeout=5) as resp:
                out = json.loads(resp.read())
            self.assertTrue(out["ok"])
            self.assertTrue(out["demo"])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_idle_exit_actually_exits(self):
        env = {"WANDERLUST_DEMO": "1", "WANDERLUST_DB": ":memory:",
               "WANDERLUST_IDLE_EXIT_SECONDS": "0.4"}
        server = app.make_server(env, host="127.0.0.1", port=0)
        port = server.server_address[1]
        thread = threading.Thread(target=app.serve, args=(server,),
                                  daemon=True)
        thread.start()
        with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/healthz", timeout=5) as resp:
            self.assertTrue(json.loads(resp.read())["ok"])
        thread.join(timeout=5)
        self.assertFalse(thread.is_alive())


if __name__ == "__main__":
    unittest.main()
