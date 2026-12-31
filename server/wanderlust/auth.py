"""private-mode auth: unified auth oidc-lite client.

spec unified-auth slice 2: human login is authorization code +
PKCE against auth.casuconsulto.click, client `wanderlust-private`,
scope wanderlust:private:read. no passcode form, no per-host
passkey ceremony (the old passkey store is retired unread).
property session is opaque + server-side, 24h, __Host- cookie
Secure HttpOnly SameSite=Lax; mutations need the session csrf
token plus the same-origin brake. public/demo mode never touches
this. private mode fails closed 503 when the client secret
(AUTH_CLIENT_WANDERLUST_PRIVATE_SECRET) is unconfigured.

session store: WANDERLUST_OIDC_SESSION_FILE, else
oidc-sessions.json beside WANDERLUST_AUTH_STORE / WANDERLUST_DB.
origins (WANDERLUST_ORIGINS) remain the csrf same-origin
allowlist; default is the private host.
"""

import os
from urllib.parse import urlsplit

from . import oidc_auth

SESSION_COOKIE = "__Host-wanderlust_session"
OLD_COOKIE = "wanderlust_session"
SCOPE = "wanderlust:private:read"
DEFAULT_ORIGINS = ["https://wanderlust-private.casuconsulto.click"]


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
            pass  # loopback local dev only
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


def _header(headers, name):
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


class Auth:
    """oidc gate for private mode. configured only when the client
    secret is present and origins parse."""

    def __init__(self, env=None):
        e = os.environ if env is None else env
        self.env = e
        self.private = (e.get("WANDERLUST_PRIVATE") or "").strip() == "1"
        self.origins = _parse_origins(e.get("WANDERLUST_ORIGINS"))
        store = (e.get("WANDERLUST_AUTH_STORE") or "").strip()
        db = (e.get("WANDERLUST_DB") or "").strip()
        base_dir = ""
        for candidate in (store, db):
            if candidate and candidate != ":memory:":
                base_dir = os.path.dirname(os.path.abspath(candidate))
                break
        session_file = (e.get("WANDERLUST_OIDC_SESSION_FILE") or "").strip() \
            or (os.path.join(base_dir, "oidc-sessions.json")
                if base_dir else None)
        self.oidc = oidc_auth.OIDCClient(
            client_id=e.get("WANDERLUST_OIDC_CLIENT_ID")
            or "wanderlust-private",
            secret_var=e.get("WANDERLUST_OIDC_SECRET_VAR")
            or "AUTH_CLIENT_WANDERLUST_PRIVATE_SECRET",
            redirect_uri=e.get("WANDERLUST_OIDC_REDIRECT_URI")
            or "https://wanderlust-private.casuconsulto.click/auth/callback",
            scopes=[SCOPE],
            cookie=SESSION_COOKIE,
            session_file=session_file,
            session_file_var="WANDERLUST_OIDC_SESSION_FILE",
            old_cookies=(OLD_COOKIE,),
            env=e)

    def missing(self):
        """env var names still needed (names only, never values)."""
        out = []
        if not self.oidc.configured:
            out.append(self.oidc.secret_var)
        if not self.origins:
            out.append("WANDERLUST_ORIGINS")
        return out

    @property
    def configured(self):
        return not self.missing()

    def summary(self):
        """doctor-probe shape: configured + enrolled_by_rp (kept
        for the probe contract; passkey enrollment lives at the
        IdP now, so counts are empty) + oidc client identity."""
        return {"configured": self.configured,
                "enrolled": None,
                "enrolled_by_rp": {},
                "oidc_client": self.oidc.client_id,
                "issuer": self.oidc.issuer,
                "scope": SCOPE,
                "session": f"{SESSION_COOKIE} opaque server-side 24h"}

    def session(self, headers):
        """live property session dict, or None. old cookie refused."""
        return self.oidc.live_session(_header(headers, "cookie") or "")

    def authed(self, headers):
        return oidc_auth.OIDCClient.require_scope(
            self.session(headers), SCOPE)

    def csrf_ok(self, headers, given=None):
        sess = self.session(headers)
        return oidc_auth.OIDCClient.csrf_ok(
            sess, given or _header(headers, "x-csrf-token"))
