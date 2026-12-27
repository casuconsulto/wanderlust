"""private-mode auth: passcode + passkey, casu shape adapted.

adapted from casu kb/auth.md + scripts/preview-server.py Auth (the
dashboard pattern), tightened for wanderlust private mode:

- passcode is checked against a sha256 hex hash env
  (WANDERLUST_PASSCODE_HASH, falling back to CASU_UI_PASSCODE_HASH);
  it is the bootstrap + fallback forever.
- the session secret is its own env (WANDERLUST_SECRET, falling back
  to CASU_UI_SECRET). unlike the casu panel there is no fallback to
  the passcode hash: private mode fails closed when any of hash,
  secret, credential store, or origins is unconfigured.
- session is an hmac-signed {v,exp} cookie, 24h, HttpOnly,
  SameSite=Strict, Secure on https (the handler decides https).
- passkey rp is the property host itself, derived server-side from
  the allowlisted origins (WANDERLUST_ORIGINS, comma list; default
  the private host), never from a client field. residentKey
  required, transports internal+hybrid, enrollment session-only,
  rp.name = host, user name/displayName oz@<host>, user handle
  sha256('oz:'+rp)[:16], challenge hmac binds purpose+rp,
  ES256/EdDSA/RS256 verified stdlib-only, counter regression
  refused. one resident-credential slot per rp: enrolling one
  surface must never overwrite another's, and the picker must only
  offer this surface's passkey.
- credential store is WANDERLUST_AUTH_STORE (public keys only),
  written atomically mode 600. a corrupt store fails closed; it is
  never treated as empty and overwritten.
- passcode attempts rate-limited 10 fails / 5 min / ip.

no secret value is ever logged or returned; missing() names env
vars only.
"""

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

SESSION_COOKIE = "wanderlust_session"
SESSION_TTL = 24 * 60 * 60
CHALLENGE_TTL = 5 * 60
PASSKEY_ALGS = [-7, -8, -257]
DEFAULT_ORIGINS = ["https://wanderlust-private.casuconsulto.click"]
RATE_LIMIT_FAILS = 10
RATE_LIMIT_WINDOW = 300

_HASH_RE = re.compile(r"[0-9a-f]{64}")


def b64u(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def unb64u(s):
    if not isinstance(s, str) or len(s) > 16384 or not re.fullmatch(r"[A-Za-z0-9_-]+={0,2}", s or ""):
        raise ValueError("bad base64url")
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _header(headers, name):
    """case-insensitive header read for email.message or plain dict."""
    if headers is None:
        return None
    value = headers.get(name)
    if value is not None:
        return value
    lowered = name.lower()
    try:
        items = headers.items()
    except AttributeError:
        return None
    for key, val in items:
        if str(key).lower() == lowered:
            return val
    return None


def _parse_origins(raw):
    """normalize an origins env value; None when unset, [] when the
    value is present but holds nothing usable (fail closed)."""
    if raw is None:
        return list(DEFAULT_ORIGINS)
    origins = []
    for entry in raw.split(","):
        entry = entry.strip().rstrip("/")
        if not entry:
            continue
        parts = urlsplit(entry)
        host = (parts.hostname or "").lower()
        if not host or parts.username or parts.password:
            return []
        if parts.path not in ("", "/") or parts.query or parts.fragment:
            return []
        if parts.scheme == "https":
            pass
        elif parts.scheme == "http" and host in ("localhost", "127.0.0.1", "::1"):
            pass  # secure-context loopback, local dev only
        else:
            return []
        netloc = f"[{host}]" if ":" in host else host
        try:
            port = parts.port
        except ValueError:
            return []
        if port:
            netloc = f"{netloc}:{port}"
        origin = f"{parts.scheme}://{netloc}"
        if origin not in origins:
            origins.append(origin)
    return origins


class AuthStoreError(Exception):
    """credential store unreadable/corrupt: fail closed, never reset."""


class Auth:
    """passcode+passkey gate for private mode.

    configured only when hash, secret, store, and origins are all
    present and the store (if it exists) parses. private mode is
    WANDERLUST_PRIVATE=1; the handler gates on it, this class only
    knows whether auth itself is usable.
    """

    def __init__(self, env=None):
        e = os.environ if env is None else env
        self.private = (e.get("WANDERLUST_PRIVATE") or "").strip() == "1"
        self.passcode_hash = (
            e.get("WANDERLUST_PASSCODE_HASH")
            or e.get("CASU_UI_PASSCODE_HASH")
            or ""
        ).strip().lower()
        if not _HASH_RE.fullmatch(self.passcode_hash):
            self.passcode_hash = ""
        self.secret = e.get("WANDERLUST_SECRET") or e.get("CASU_UI_SECRET") or ""
        store = (e.get("WANDERLUST_AUTH_STORE") or "").strip()
        self.store = Path(store) if store else None
        self.origins = _parse_origins(e.get("WANDERLUST_ORIGINS"))
        self._fails = {}  # ip -> [timestamps], passcode brute-force brake
        self._lock = threading.RLock()

    # configuration ------------------------------------------------------
    def missing(self):
        """env var names still needed (names only, never values)."""
        out = []
        if not self.passcode_hash:
            out.append("WANDERLUST_PASSCODE_HASH or CASU_UI_PASSCODE_HASH")
        if not self.secret:
            out.append("WANDERLUST_SECRET or CASU_UI_SECRET")
        if not self.store:
            out.append("WANDERLUST_AUTH_STORE")
        if not self.origins:
            out.append("WANDERLUST_ORIGINS")
        if self.store:
            try:
                self.load_creds()
            except AuthStoreError:
                out.append("WANDERLUST_AUTH_STORE (corrupt or unreadable)")
        return out

    @property
    def configured(self):
        return not self.missing()

    def rp_for(self, origin=None, host=None):
        """rp id for a request: the allowlisted origin's hostname,
        else an allowlisted Host, else the first allowlisted
        origin's hostname (direct/local calls)."""
        hosts = [urlsplit(o).hostname for o in self.origins]
        if origin in self.origins:
            return urlsplit(origin).hostname
        h = (host or "").split(":")[0].strip().lower().strip("[]")
        if h in hosts:
            return h
        return hosts[0] if hosts else None

    def creds_for(self, rp_id):
        return [c for c in self.load_creds() if c.get("rp_id") == rp_id]

    def enrolled_count(self, rp_id):
        return len(self.creds_for(rp_id))

    def summary(self):
        """doctor-probe shape (casu summary): configured +
        enrolled_by_rp, public counts only, no credential material.
        enrolled counts are reported only when configured."""
        by_rp = {}
        enrolled = None
        configured = self.configured
        if configured:
            try:
                creds = self.load_creds()
            except AuthStoreError:
                configured = False
                creds = []
            enrolled = len(creds)
            for cred in creds:
                rp = cred.get("rp_id") or "legacy (no rp_id)"
                by_rp[rp] = by_rp.get(rp, 0) + 1
        return {"configured": configured,
                "rp_id": "per-host",
                "rp_ids": [urlsplit(o).hostname for o in self.origins],
                "origins": self.origins,
                "enrolled": enrolled,
                "enrolled_by_rp": by_rp,
                "passcode": "sha256-hash env, fallback + enrollment bootstrap",
                "session": f"{SESSION_COOKIE} hmac cookie {SESSION_TTL // 3600}h"}

    # session ------------------------------------------------------------
    def sign_session(self, exp=None):
        exp = exp or int(time.time()) + SESSION_TTL
        payload = b64u(json.dumps({"v": 1, "exp": exp},
                                  separators=(",", ":")).encode())
        sig = b64u(hmac.new(self.secret.encode(),
                            ("session:" + payload).encode(),
                            hashlib.sha256).digest())
        return f"{payload}.{sig}", exp

    def verify_session(self, token):
        if not token or not self.secret:
            return False
        try:
            payload, sig = str(token).split(".", 1)
        except ValueError:
            return False
        want = b64u(hmac.new(self.secret.encode(),
                             ("session:" + payload).encode(),
                             hashlib.sha256).digest())
        if not hmac.compare_digest(sig, want):
            return False
        try:
            d = json.loads(unb64u(payload))
            return (d.get("v") == 1
                    and isinstance(d.get("exp"), (int, float))
                    and d["exp"] > time.time())
        except Exception:
            return False

    def cookie(self, token, https):
        return (f"{SESSION_COOKIE}={token}; HttpOnly; SameSite=Strict; Path=/; "
                f"Max-Age={SESSION_TTL}" + ("; Secure" if https else ""))

    def clear_cookie(self, https):
        return (f"{SESSION_COOKIE}=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0"
                + ("; Secure" if https else ""))

    def authed(self, headers):
        cookies = {}
        for part in (_header(headers, "cookie") or "").split(";"):
            if "=" in part:
                k, v = part.split("=", 1)
                cookies[k.strip()] = v.strip()
        return self.verify_session(cookies.get(SESSION_COOKIE))

    # passcode -----------------------------------------------------------
    def passcode_matches(self, passcode):
        if not self.passcode_hash or not isinstance(passcode, str):
            return False
        code = passcode.strip()  # dashboard copy-paste hardening
        if not code:
            return False
        digest = hashlib.sha256(code.encode()).hexdigest()
        return hmac.compare_digest(digest, self.passcode_hash)

    def rate_limited(self, ip):
        now = time.time()
        with self._lock:
            self._fails[ip] = [t for t in self._fails.get(ip, [])
                               if now - t < RATE_LIMIT_WINDOW]
            return len(self._fails[ip]) >= RATE_LIMIT_FAILS

    def note_fail(self, ip):
        with self._lock:
            self._fails.setdefault(ip, []).append(time.time())

    def note_success(self, ip):
        with self._lock:
            self._fails.pop(ip, None)

    # credential store (public keys only) --------------------------------
    def load_creds(self):
        if not self.store:
            raise AuthStoreError("auth store not configured")
        if not self.store.exists():
            return []
        try:
            raw = self.store.read_text(encoding="utf-8")
            arr = json.loads(raw)
        except Exception:
            raise AuthStoreError("auth store corrupt or unreadable") from None
        self._validate_creds(arr)
        # public keys only, but the store is still private state:
        # tighten a loose mode best-effort, never fail the read on it.
        try:
            if self.store.stat().st_mode & 0o077:
                os.chmod(self.store, 0o600)
        except OSError:
            pass
        return arr

    @staticmethod
    def _validate_creds(arr):
        if not isinstance(arr, list):
            raise AuthStoreError("auth store corrupt or unreadable")
        seen = set()
        for cred in arr:
            if not isinstance(cred, dict):
                raise AuthStoreError("auth store corrupt or unreadable")
            cid = cred.get("id")
            if not isinstance(cid, str) or not cid:
                raise AuthStoreError("auth store corrupt or unreadable")
            if cred.get("alg") not in PASSKEY_ALGS:
                raise AuthStoreError("auth store corrupt or unreadable")
            counter = cred.get("counter", 0)
            if not isinstance(counter, int) or isinstance(counter, bool) \
                    or counter < 0:
                raise AuthStoreError("auth store corrupt or unreadable")
            rp_id = cred.get("rp_id")
            if rp_id is not None and not isinstance(rp_id, str):
                raise AuthStoreError("auth store corrupt or unreadable")
            key = (cid, rp_id)
            if key in seen:
                raise AuthStoreError("auth store corrupt or unreadable")
            seen.add(key)

    def save_creds(self, creds):
        if not self.store:
            raise AuthStoreError("auth store not configured")
        self._validate_creds(creds)
        parent = self.store.parent
        parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd, tmp = tempfile.mkstemp(dir=str(parent),
                                   prefix=".passkeys-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(json.dumps(creds, indent=2) + "\n")
                fh.flush()
                os.fsync(fh.fileno())
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.store)
            os.chmod(self.store, 0o600)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        try:  # make the rename itself durable, best-effort
            dir_fd = os.open(str(parent), os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except OSError:
            pass

    # challenge (stateless hmac token, dashboard pattern) -----------------
    def challenge_token(self, purpose, rp_id):
        nonce = secrets.token_bytes(32)
        payload = b64u(json.dumps(
            {"v": 1, "purpose": purpose, "rp": rp_id,
             "exp": int(time.time()) + CHALLENGE_TTL,
             "n": b64u(nonce)}, separators=(",", ":")).encode())
        sig = b64u(hmac.new(self.secret.encode(),
                            ("passkey:" + payload).encode(),
                            hashlib.sha256).digest())
        return b64u(nonce), f"{payload}.{sig}"

    def verify_challenge(self, token, purpose, challenge, rp_id):
        if not token or not self.secret:
            return False
        try:
            payload, sig = str(token).split(".", 1)
        except ValueError:
            return False
        want = b64u(hmac.new(self.secret.encode(),
                             ("passkey:" + payload).encode(),
                             hashlib.sha256).digest())
        if not hmac.compare_digest(sig, want):
            return False
        try:
            d = json.loads(unb64u(payload))
            return (d.get("v") == 1 and d.get("purpose") == purpose
                    and d.get("exp", 0) > time.time()
                    and d.get("rp") == rp_id
                    and hmac.compare_digest(str(d.get("n")), str(challenge)))
        except Exception:
            return False

    # webauthn ------------------------------------------------------------
    def check_client_data(self, client_data, typ, token, purpose):
        cd = json.loads(client_data)
        if cd.get("type") != typ:
            raise ValueError("wrong clientdata type")
        if cd.get("origin") not in self.origins:
            raise ValueError("origin not allowed")
        if cd.get("crossOrigin"):
            raise ValueError("cross-origin ceremony refused")
        # rp is the clientData origin's host: the ceremony the
        # browser actually ran, bound into the challenge token.
        rp_id = self.rp_for(origin=cd.get("origin"))
        if not self.verify_challenge(token, purpose, cd.get("challenge"), rp_id):
            raise ValueError("challenge invalid or expired")
        return cd, rp_id

    def check_rp_flags(self, auth_data, rp_id):
        want = hashlib.sha256(rp_id.encode()).digest()
        if not hmac.compare_digest(auth_data["rp_id_hash"], want):
            raise ValueError("rp id mismatch")
        if not auth_data["flags"] & 0x01:
            raise ValueError("user presence missing")

    def passkey_action(self, body, authed, origin=None, host=None):
        """returns (status, payload). register/list/remove need session;
        a successful login payload carries login=True for the handler
        to mint the session cookie."""
        if not isinstance(body, dict):
            return 400, {"ok": False, "error": "invalid request"}
        with self._lock:
            return self._passkey_action(body, authed, origin, host)

    def _passkey_action(self, body, authed, origin, host):
        if not self.configured:
            return 503, {"ok": False, "error": "auth not configured"}
        action = body.get("action")
        rp_id = self.rp_for(origin=origin, host=host)
        try:
            if action == "login-options":
                challenge, token = self.challenge_token("login", rp_id)
                # discoverable/usernameless login: empty
                # allowCredentials; rpId is this host, so the
                # platform offers only this surface's passkey.
                # server verifies against this rp's store records;
                # unknown gets enroll guidance, never a session.
                return 200, {"ok": True, "token": token, "options": {
                    "challenge": challenge, "rpId": rp_id, "timeout": 60000,
                    "userVerification": "preferred", "allowCredentials": []}}
            if action == "login":
                cred = body.get("credential") or {}
                resp = cred.get("response") or {}
                client_data = unb64u(resp.get("clientDataJSON"))
                auth_data = unb64u(resp.get("authenticatorData"))
                _cd, rp_id = self.check_client_data(
                    client_data, "webauthn.get", body.get("token"), "login")
                parsed = parse_auth_data(auth_data, False)
                self.check_rp_flags(parsed, rp_id)
                creds = self.load_creds()
                stored = next((c for c in creds if c["id"] == cred.get("id")
                               and c.get("rp_id") == rp_id), None)
                if not stored:
                    return 401, {"ok": False, "error":
                                 f"unknown passkey for {rp_id} — log in with "
                                 "passcode, then enroll passkey on this device"}
                signed = auth_data + hashlib.sha256(client_data).digest()
                if not verify_signature(stored, signed,
                                        unb64u(resp.get("signature"))):
                    return 401, {"ok": False,
                                 "error": "passkey verification failed"}
                if parsed["counter"] > 0 and stored.get("counter", 0) > 0 \
                        and parsed["counter"] <= stored["counter"]:
                    return 401, {"ok": False,
                                 "error": "passkey counter regression"}
                stored["counter"] = parsed["counter"]
                stored["lastUsed"] = _now_iso()
                self.save_creds(creds)
                return 200, {"ok": True, "login": True}
            if not authed:
                return 401, {"ok": False, "error": "unauthorized"}
            if action == "register-options":
                challenge, token = self.challenge_token("register", rp_id)
                return 200, {"ok": True, "token": token, "options": {
                    "challenge": challenge,
                    "rp": {"id": rp_id, "name": rp_id},
                    "user": {"id": b64u(hashlib.sha256(
                        ("oz:" + rp_id).encode()).digest()[:16]),
                        "name": "oz@" + rp_id,
                        "displayName": "oz@" + rp_id},
                    "pubKeyCredParams": [{"type": "public-key", "alg": a}
                                         for a in PASSKEY_ALGS],
                    "timeout": 60000, "attestation": "none",
                    # discoverable (resident) required: one synced
                    # passkey must be findable on any device signed
                    # into the same passkey provider.
                    "authenticatorSelection": {"residentKey": "required",
                                               "requireResidentKey": True,
                                               "userVerification": "preferred"},
                    "excludeCredentials": [{
                        "type": "public-key", "id": c["id"],
                        "transports": sorted(
                            set(c.get("transports") or [])
                            | {"internal", "hybrid"})}
                        for c in self.creds_for(rp_id)]}}
            if action == "register":
                cred = body.get("credential") or {}
                resp = cred.get("response") or {}
                client_data = unb64u(resp.get("clientDataJSON"))
                _cd, rp_id = self.check_client_data(
                    client_data, "webauthn.create", body.get("token"),
                    "register")
                att, _ = cbor_read(unb64u(resp.get("attestationObject")), 0)
                if att.get("fmt") != "none":
                    raise ValueError("attestation format unsupported")
                parsed = parse_auth_data(att["authData"], True)
                self.check_rp_flags(parsed, rp_id)
                key = cose_key(parsed["cose"])
                if key["alg"] not in PASSKEY_ALGS:
                    raise ValueError("unsupported alg")
                cid = b64u(parsed["cred_id"])
                creds = self.load_creds()
                if any(c["id"] == cid and c.get("rp_id") == rp_id
                       for c in creds):
                    return 200, {"ok": True, "id": cid, "already": True,
                                 "count": len(self.creds_for(rp_id))}
                transports = [t for t in (body.get("transports") or [])
                              if t in ("internal", "hybrid", "usb", "nfc", "ble")]
                creds.append({"id": cid, **key, "rp_id": rp_id,
                              "counter": parsed["counter"],
                              "created": _now_iso(), "transports": transports,
                              "label": str(body.get("label") or "")[:80]})
                self.save_creds(creds)
                return 200, {"ok": True, "id": cid,
                             "count": len(self.creds_for(rp_id))}
            if action == "list":
                return 200, {"ok": True, "rp_id": rp_id, "credentials": [
                    {"id": c["id"], "alg": c["alg"], "rp_id": c.get("rp_id"),
                     "created": c.get("created"),
                     "transports": c.get("transports", []),
                     "label": c.get("label", ""),
                     "lastUsed": c.get("lastUsed")}
                    for c in self.creds_for(rp_id)]}
            if action == "remove":
                creds = [c for c in self.load_creds()
                         if not (c["id"] == body.get("id")
                                 and c.get("rp_id") == rp_id)]
                self.save_creds(creds)
                return 200, {"ok": True, "count": len(self.creds_for(rp_id))}
            return 400, {"ok": False, "error": "unknown action"}
        except AuthStoreError:
            return 503, {"ok": False, "error": "auth not configured"}
        except Exception as e:
            return 400, {"ok": False, "error": str(e) or "passkey error"}


# minimal cbor reader: attestation object + cose keys (casu port).
def cbor_read(buf, off):
    if off >= len(buf):
        raise ValueError("cbor: truncated")
    head = buf[off]
    major, arg = head >> 5, head & 0x1F
    off += 1
    if arg == 24:
        arg, off = buf[off], off + 1
    elif arg == 25:
        arg, off = int.from_bytes(buf[off:off + 2], "big"), off + 2
    elif arg == 26:
        arg, off = int.from_bytes(buf[off:off + 4], "big"), off + 4
    elif arg == 27:
        arg, off = int.from_bytes(buf[off:off + 8], "big"), off + 8
    elif arg > 27:
        raise ValueError("cbor: indefinite/reserved")
    if major == 0:
        return arg, off
    if major == 1:
        return -1 - arg, off
    if major == 2:
        if off + arg > len(buf):
            raise ValueError("cbor: truncated")
        return bytes(buf[off:off + arg]), off + arg
    if major == 3:
        if off + arg > len(buf):
            raise ValueError("cbor: truncated")
        return buf[off:off + arg].decode(), off + arg
    if major == 4:
        arr = []
        for _ in range(arg):
            v, off = cbor_read(buf, off)
            arr.append(v)
        return arr, off
    if major == 5:
        m = {}
        for _ in range(arg):
            k, off = cbor_read(buf, off)
            v, off = cbor_read(buf, off)
            m[k] = v
        return m, off
    if major == 7:
        if arg == 20:
            return False, off
        if arg == 21:
            return True, off
        if arg == 22:
            return None, off
        raise ValueError("cbor: simple/float unsupported")
    raise ValueError("cbor: bad major")


def parse_auth_data(buf, with_credential):
    if len(buf) < 37:
        raise ValueError("authdata too short")
    out = {"rp_id_hash": bytes(buf[:32]), "flags": buf[32],
           "counter": int.from_bytes(buf[33:37], "big")}
    if with_credential:
        if not out["flags"] & 0x40:
            raise ValueError("no attested credential data")
        if len(buf) < 55:
            raise ValueError("authdata too short")
        cred_len = int.from_bytes(buf[53:55], "big")
        if 55 + cred_len > len(buf):
            raise ValueError("authdata too short")
        out["cred_id"] = bytes(buf[55:55 + cred_len])
        out["cose"], _ = cbor_read(buf, 55 + cred_len)
    return out


def cose_key(cose):
    """public key material from cose map, stored as base64url fields.
    alg must match key type; a mismatched pair is refused, never
    stored to fail (or worse, pass) later."""
    if not isinstance(cose, dict):
        raise ValueError("bad cose key")
    kty, alg = cose.get(1), cose.get(3)
    if kty == 2:  # EC2
        if alg != -7 or cose.get(-1) != 1:
            raise ValueError("unsupported curve (es256 p-256 only)")
        x, y = cose.get(-2), cose.get(-3)
        if not (isinstance(x, bytes) and len(x) == 32
                and isinstance(y, bytes) and len(y) == 32):
            raise ValueError("bad es256 key")
        return {"alg": alg, "kty": "EC", "crv": "P-256",
                "x": b64u(x), "y": b64u(y)}
    if kty == 1:  # OKP ed25519
        if alg != -8 or cose.get(-1) != 6:
            raise ValueError("unsupported okp key (eddsa ed25519 only)")
        x = cose.get(-2)
        if not (isinstance(x, bytes) and len(x) == 32):
            raise ValueError("bad eddsa key")
        return {"alg": alg, "kty": "OKP", "crv": "Ed25519", "x": b64u(x)}
    if kty == 3:  # RSA
        if alg != -257:
            raise ValueError("unsupported rsa alg (rs256 only)")
        n, e = cose.get(-1), cose.get(-2)
        if not (isinstance(n, bytes) and n and isinstance(e, bytes) and e):
            raise ValueError("bad rs256 key")
        return {"alg": alg, "kty": "RSA", "n": b64u(n), "e": b64u(e)}
    raise ValueError("unsupported key type")


# signature verification, stdlib only (casu port) ---------------------------
_P256 = (0xFFFFFFFF00000001000000000000000000000000FFFFFFFFFFFFFFFFFFFFFFFF,
         0xFFFFFFFF00000001000000000000000000000000FFFFFFFFFFFFFFFFFFFFFFFC,
         0x5AC635D8AA3A93E7B3EBBD55769886BC651D06B0CC53B0F63BCE3C3E27D2604B,
         0x6B17D1F2E12C4247F8BCE6E563A440F277037D812DEB33A0F4A13945D898C296,
         0x4FE342E2FE1A7F9B8EE7EB4A7C0F9E162BCE33576B315ECECBB6406837BF51F5,
         0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551)


def _ec_add(p, q, prime, a):
    if p is None:
        return q
    if q is None:
        return p
    x1, y1 = p
    x2, y2 = q
    if x1 == x2 and (y1 + y2) % prime == 0:
        return None
    if p == q:
        m = (3 * x1 * x1 + a) * pow(2 * y1, -1, prime) % prime
    else:
        m = (y2 - y1) * pow(x2 - x1, -1, prime) % prime
    x3 = (m * m - x1 - x2) % prime
    return x3, (m * (x1 - x3) - y1) % prime


def _ec_mul(k, point, prime, a):
    result = None
    addend = point
    while k:
        if k & 1:
            result = _ec_add(result, addend, prime, a)
        addend = _ec_add(addend, addend, prime, a)
        k >>= 1
    return result


def verify_es256(x_bytes, y_bytes, signed, sig_der):
    prime, a, _b, gx, gy, n = _P256
    # DER: 30 len 02 rlen r 02 slen s
    try:
        if sig_der[0] != 0x30:
            return False
        off = 2
        if sig_der[1] & 0x80:
            off += sig_der[1] & 0x7F
        if sig_der[off] != 0x02:
            return False
        rlen = sig_der[off + 1]
        r = int.from_bytes(sig_der[off + 2:off + 2 + rlen], "big")
        off += 2 + rlen
        if sig_der[off] != 0x02:
            return False
        slen = sig_der[off + 1]
        s = int.from_bytes(sig_der[off + 2:off + 2 + slen], "big")
    except (IndexError, ValueError):
        return False
    if not (1 <= r < n and 1 <= s < n):
        return False
    q = (int.from_bytes(x_bytes, "big"), int.from_bytes(y_bytes, "big"))
    z = int.from_bytes(hashlib.sha256(signed).digest(), "big")
    w = pow(s, -1, n)
    point = _ec_add(_ec_mul(z * w % n, (gx, gy), prime, a),
                    _ec_mul(r * w % n, q, prime, a), prime, a)
    return point is not None and point[0] % n == r


def verify_rs256(n_bytes, e_bytes, signed, sig):
    n = int.from_bytes(n_bytes, "big")
    e = int.from_bytes(e_bytes, "big")
    k = (n.bit_length() + 7) // 8
    if len(sig) != k:
        return False
    em = pow(int.from_bytes(sig, "big"), e, n).to_bytes(k, "big")
    digest_info = bytes.fromhex("3031300d060960864801650304020105000420") \
        + hashlib.sha256(signed).digest()
    expected = b"\x00\x01" + b"\xff" * (k - len(digest_info) - 3) \
        + b"\x00" + digest_info
    return hmac.compare_digest(em, expected)


_ED_Q = 2 ** 255 - 19
_ED_L = 2 ** 252 + 27742317777372353535851937790883648493
_ED_D = (-121665 * pow(121666, -1, _ED_Q)) % _ED_Q
_ED_I = pow(2, (_ED_Q - 1) // 4, _ED_Q)


def _ed_xrecover(y):
    xx = (y * y - 1) * pow(_ED_D * y * y + 1, -1, _ED_Q) % _ED_Q
    x = pow(xx, (_ED_Q + 3) // 8, _ED_Q)
    if (x * x - xx) % _ED_Q != 0:
        x = x * _ED_I % _ED_Q
    if x % 2 != 0:
        x = _ED_Q - x
    return x


_ED_BY = 4 * pow(5, -1, _ED_Q) % _ED_Q
_ED_B = (_ed_xrecover(_ED_BY), _ED_BY)


def _ed_add(p, q):
    x1, y1 = p
    x2, y2 = q
    denom = pow(1 + _ED_D * x1 * x2 * y1 * y2, -1, _ED_Q)
    x3 = (x1 * y2 + x2 * y1) * denom % _ED_Q
    denom2 = pow(1 - _ED_D * x1 * x2 * y1 * y2, -1, _ED_Q)
    y3 = (y1 * y2 + x1 * x2) * denom2 % _ED_Q
    return x3, y3


def _ed_mul(k, point):
    result = (0, 1)
    addend = point
    while k:
        if k & 1:
            result = _ed_add(result, addend)
        addend = _ed_add(addend, addend)
        k >>= 1
    return result


def _ed_decode_point(data):
    if len(data) != 32:
        raise ValueError("bad ed25519 point")
    y = int.from_bytes(data, "little") & ((1 << 255) - 1)
    sign = data[31] >> 7
    x = _ed_xrecover(y)
    if x & 1 != sign:
        x = _ED_Q - x
    return x, y


def verify_eddsa(pub, signed, sig):
    if len(pub) != 32 or len(sig) != 64:
        return False
    try:
        a_point = _ed_decode_point(pub)
        r_point = _ed_decode_point(sig[:32])
    except Exception:
        return False
    s = int.from_bytes(sig[32:], "little")
    if s >= _ED_L:
        return False
    h = int.from_bytes(hashlib.sha512(sig[:32] + pub + signed).digest(),
                       "little")
    return _ed_mul(s, _ED_B) == _ed_add(r_point, _ed_mul(h, a_point))


def verify_signature(stored, signed, sig):
    try:
        if stored.get("alg") == -7:
            return verify_es256(unb64u(stored["x"]), unb64u(stored["y"]),
                                signed, sig)
        if stored.get("alg") == -8:
            return verify_eddsa(unb64u(stored["x"]), signed, sig)
        if stored.get("alg") == -257:
            return verify_rs256(unb64u(stored["n"]), unb64u(stored["e"]),
                                signed, sig)
    except Exception:
        return False
    return False
