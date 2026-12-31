// private-mode auth: unified auth oidc-lite client.
//
// spec unified-auth slice 2: human login is authorization code +
// PKCE against auth.casuconsulto.click, client `wanderlust-private`,
// scope wanderlust:private:read. no passcode form, no per-host
// passkey ceremony (the old passkey store is retired unread).
// property session is opaque + server-side, 24h, __Host- cookie
// Secure HttpOnly SameSite=Lax; mutations need the session csrf
// token plus the same-origin brake. public/demo mode never touches
// this. private mode fails closed 503 when the client secret
// (AUTH_CLIENT_WANDERLUST_PRIVATE_SECRET) is unconfigured.
//
// session store: WANDERLUST_OIDC_SESSION_FILE, else
// oidc-sessions.json beside WANDERLUST_AUTH_STORE / WANDERLUST_DB.
// origins (WANDERLUST_ORIGINS) remain the csrf same-origin
// allowlist; default is the private host.
//
// javascript (bun) port of auth.py (oz 2026-12-31), behavior-parity.

import path from "node:path";
import { OIDCClient } from "./oidc_auth.js";

export const SESSION_COOKIE = "__Host-wanderlust_session";
export const OLD_COOKIE = "wanderlust_session";
export const SCOPE = "wanderlust:private:read";
export const DEFAULT_ORIGINS = ["https://wanderlust-private.casuconsulto.click"];

export function parseOrigins(raw) {
  // normalize an origins env value; default when unset, [] when the
  // value is present but holds nothing usable (fail closed).
  if (raw === null || raw === undefined) return [...DEFAULT_ORIGINS];
  const origins = [];
  for (const rawEntry of raw.split(",")) {
    const entry = rawEntry.trim().replace(/\/+$/, "");
    if (!entry) continue;
    let parts;
    try { parts = new URL(entry); } catch { return []; }
    const host = (parts.hostname || "").toLowerCase();
    if (!host || parts.username || parts.password) return [];
    if (!["", "/"].includes(parts.pathname) || parts.search || parts.hash)
      return [];
    if (parts.protocol === "https:") {
      // ok
    } else if (parts.protocol === "http:" &&
               ["localhost", "127.0.0.1", "::1", "[::1]"].includes(host)) {
      // loopback local dev only
    } else {
      return [];
    }
    const netloc = host.includes(":") && !host.startsWith("[")
      ? `[${host}]` : host;
    const origin = `${parts.protocol}//${netloc}` +
      (parts.port ? `:${parts.port}` : "");
    if (!origins.includes(origin)) origins.push(origin);
  }
  return origins;
}

function headerValue(headers, name) {
  if (!headers) return null;
  if (typeof headers.get === "function") return headers.get(name);
  if (headers[name] !== undefined) return headers[name];
  const lowered = name.toLowerCase();
  for (const [k, v] of Object.entries(headers))
    if (String(k).toLowerCase() === lowered) return v;
  return null;
}

export class Auth {
  // oidc gate for private mode. configured only when the client
  // secret is present and origins parse.
  constructor(env = null) {
    const e = env ?? process.env;
    this.env = e;
    this.private = (e.WANDERLUST_PRIVATE || "").trim() === "1";
    this.origins = parseOrigins(e.WANDERLUST_ORIGINS);
    const store = (e.WANDERLUST_AUTH_STORE || "").trim();
    const db = (e.WANDERLUST_DB || "").trim();
    let baseDir = "";
    for (const candidate of [store, db]) {
      if (candidate && candidate !== ":memory:") {
        baseDir = path.dirname(path.resolve(candidate));
        break;
      }
    }
    const sessionFile = (e.WANDERLUST_OIDC_SESSION_FILE || "").trim() ||
      (baseDir ? path.join(baseDir, "oidc-sessions.json") : null);
    this.oidc = new OIDCClient({
      clientId: e.WANDERLUST_OIDC_CLIENT_ID || "wanderlust-private",
      secretVar: e.WANDERLUST_OIDC_SECRET_VAR ||
        "AUTH_CLIENT_WANDERLUST_PRIVATE_SECRET",
      redirectUri: e.WANDERLUST_OIDC_REDIRECT_URI ||
        "https://wanderlust-private.casuconsulto.click/auth/callback",
      scopes: [SCOPE],
      cookie: SESSION_COOKIE,
      sessionFile,
      sessionFileVar: "WANDERLUST_OIDC_SESSION_FILE",
      oldCookies: [OLD_COOKIE],
      env: e,
    });
  }

  missing() {
    // env var names still needed (names only, never values).
    const out = [];
    if (!this.oidc.configured) out.push(this.oidc.secretVar);
    if (!this.origins.length) out.push("WANDERLUST_ORIGINS");
    return out;
  }

  get configured() { return this.missing().length === 0; }

  summary() {
    // doctor-probe shape: configured + enrolled_by_rp (kept
    // for the probe contract; passkey enrollment lives at the
    // IdP now, so counts are empty) + oidc client identity.
    return {
      configured: this.configured,
      enrolled: null,
      enrolled_by_rp: {},
      oidc_client: this.oidc.clientId,
      issuer: this.oidc.issuer,
      scope: SCOPE,
      session: `${SESSION_COOKIE} opaque server-side 24h`,
    };
  }

  async session(headers) {
    // live property session dict, or null. old cookie refused.
    return this.oidc.liveSession(headerValue(headers, "cookie") || "");
  }

  async authed(headers) {
    return OIDCClient.requireScope(await this.session(headers), SCOPE);
  }

  async csrfOk(headers, given = null) {
    const sess = await this.session(headers);
    return OIDCClient.csrfOk(
      sess, given || headerValue(headers, "x-csrf-token"));
  }
}
