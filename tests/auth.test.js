// private-mode unified-auth tests, javascript (bun) port of
// test_auth.py (oz 2026-12-31): synthetic IdP stub, oidc
// redirect/callback, scope guard, csrf import, old cookie refused,
// public demo untouched.
import { afterAll, beforeAll, describe, expect, test } from "bun:test";
import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { createApp } from "../server/app.js";

const HOST = "wanderlust-private.casuconsulto.click";
const ORIGIN = `https://${HOST}`;

// ---- synthetic IdP stub ----------------------------------------------
const { publicKey, privateKey } = crypto.generateKeyPairSync("ec", {
  namedCurve: "P-256",
});
const jwk = publicKey.export({ format: "jwk" });

function signIdToken(issuer, clientId, nonce, principalId, username) {
  const head = Buffer.from(JSON.stringify(
    { alg: "ES256", kid: "stub1", typ: "JWT" })).toString("base64url");
  const now = Math.floor(Date.now() / 1000);
  const pay = Buffer.from(JSON.stringify({
    iss: issuer, sub: principalId, aud: clientId, exp: now + 600,
    iat: now, nonce, preferred_username: username, name: username,
  })).toString("base64url");
  const sig = crypto.sign("sha256", Buffer.from(`${head}.${pay}`),
    { key: privateKey, dsaEncoding: "ieee-p1363" }).toString("base64url");
  return `${head}.${pay}.${sig}`;
}

class StubIdP {
  constructor(clientId, clientSecret) {
    this.clientId = clientId;
    this.clientSecret = clientSecret;
    this.principalId = "principal-test-1";
    this.username = "oz";
    this.grantScopes = null;
    this.codes = new Map();
    this.tokens = new Map();
    const stub = this;
    this.server = Bun.serve({
      port: 0, hostname: "127.0.0.1",
      async fetch(req) {
        const url = new URL(req.url);
        const json = (code, obj) => new Response(JSON.stringify(obj), {
          status: code, headers: { "content-type": "application/json" } });
        if (req.method === "GET" && url.pathname === "/authorize") {
          const q = Object.fromEntries(url.searchParams);
          const code = crypto.randomBytes(24).toString("base64url");
          stub.codes.set(code, {
            challenge: q.code_challenge, nonce: q.nonce,
            scope: q.scope || "", redirect_uri: q.redirect_uri,
            client_id: q.client_id });
          const loc = q.redirect_uri + "?" + new URLSearchParams(
            { code, state: q.state || "" });
          return new Response(null, { status: 303, headers: { location: loc } });
        }
        if (req.method === "GET" && url.pathname === "/jwks.json")
          return json(200, { keys: [{
            kty: "EC", crv: "P-256", kid: "stub1", alg: "ES256",
            use: "sig", x: jwk.x, y: jwk.y }] });
        if (req.method === "GET" && url.pathname === "/userinfo") {
          const tok = (req.headers.get("authorization") || "").slice(7);
          if (!stub.tokens.has(tok))
            return json(401, { error: "invalid_token" });
          return json(200, {
            sub: stub.principalId, preferred_username: stub.username,
            name: stub.username, roles: ["admin"] });
        }
        if (req.method === "POST") {
          const form = Object.fromEntries(
            new URLSearchParams(await req.text()));
          if (url.pathname === "/token") {
            const row = stub.codes.get(form.code);
            stub.codes.delete(form.code);
            const challenge = crypto.createHash("sha256")
              .update(form.code_verifier || "").digest("base64url");
            if (!row || form.client_id !== stub.clientId ||
                form.client_secret !== stub.clientSecret ||
                form.redirect_uri !== row.redirect_uri ||
                challenge !== row.challenge)
              return json(400, { error: "invalid_grant" });
            const requested = row.scope.split(/\s+/).filter(Boolean);
            const granted = stub.grantScopes === null ? requested
              : requested.filter((s) => stub.grantScopes.includes(s) ||
                                        ["openid", "profile"].includes(s));
            const access = crypto.randomBytes(32).toString("base64url");
            stub.tokens.set(access,
              { scope: granted.join(" "), active: true });
            return json(200, {
              access_token: access, token_type: "Bearer", expires_in: 3600,
              scope: granted.join(" "),
              id_token: signIdToken(stub.issuer, stub.clientId, row.nonce,
                                    stub.principalId, stub.username) });
          }
          if (url.pathname === "/introspect") {
            if (form.client_secret !== stub.clientSecret)
              return json(401, { error: "invalid_client" });
            const row = stub.tokens.get(form.token);
            if (!row || !row.active) return json(200, { active: false });
            return json(200, {
              active: true, sub: stub.principalId,
              client_id: stub.clientId, scope: row.scope });
          }
        }
        return json(404, { error: "not found" });
      },
    });
    this.issuer = `http://127.0.0.1:${this.server.port}`;
  }
  revokeAll() { for (const row of this.tokens.values()) row.active = false; }
  stop() { this.server.stop(true); }
}

let stub;
beforeAll(() => { stub = new StubIdP("wanderlust-private", "test-client-secret"); });
afterAll(() => stub.stop());

function makeApp(overrides = {}) {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "wanderlust-auth-"));
  const env = {
    WANDERLUST_PRIVATE: "1",
    WANDERLUST_DB: path.join(tmp, "w.db"),
    AUTH_ISSUER: stub.issuer,
    AUTH_CLIENT_WANDERLUST_PRIVATE_SECRET: "test-client-secret",
    WANDERLUST_OIDC_REDIRECT_URI: `${ORIGIN}/auth/callback`,
    WANDERLUST_OIDC_SESSION_FILE: path.join(tmp, "oidc-sessions.json"),
    WANDERLUST_ORIGINS: ORIGIN,
    ...overrides,
  };
  for (const k of Object.keys(env)) if (env[k] === null) delete env[k];
  return createApp(env);
}

async function call(app, urlPath, { method = "GET", body = null,
                                    headers = {} } = {}) {
  const response = await app.handler({
    method, url: urlPath, headers: new Headers(headers),
    body: body === null ? Buffer.alloc(0)
      : Buffer.isBuffer(body) ? body : Buffer.from(body),
    contentLength: body === null ? 0
      : Buffer.isBuffer(body) ? body.length : Buffer.byteLength(body),
  });
  const hdrs = {};
  const cookies = [];
  for (const [k, v] of response.headers) {
    if (k.toLowerCase() === "set-cookie") cookies.push(v);
    else hdrs[k.toLowerCase()] = v;
  }
  hdrs["set-cookie"] = cookies;
  return [response.status, hdrs, response.body.toString("utf8")];
}
const callJson = async (app, urlPath, opts) => {
  const [code, headers, body] = await call(app, urlPath, opts);
  return [code, headers, JSON.parse(body || "{}")];
};

async function login(app, grantScopes = null) {
  stub.grantScopes = grantScopes;
  let [code, headers] = await call(app, "/login?next=/trips");
  expect(code).toBe(303);
  const pending = headers["set-cookie"][0].split(";")[0];
  expect(pending.startsWith("__Host-wanderlust_session_pending=")).toBe(true);
  const loc = headers.location;
  const q = new URL(loc).searchParams;
  expect(q.get("client_id")).toBe("wanderlust-private");
  expect(q.get("code_challenge_method")).toBe("S256");
  expect(q.get("scope")).toContain("wanderlust:private:read");
  const authResp = await fetch(loc, { redirect: "manual" });
  expect(authResp.status).toBe(303);
  const cb = authResp.headers.get("location");
  const cbPath = cb.slice(cb.indexOf("/auth/callback"));
  [code, headers] = await call(app, cbPath, { headers: { cookie: pending } });
  expect(code).toBe(303);
  expect(headers.location).toBe("/trips");
  const sess = headers["set-cookie"]
    .find((c) => c.startsWith("__Host-wanderlust_session="));
  expect(sess).toContain("HttpOnly");
  expect(sess).toContain("Secure");
  expect(sess).toContain("SameSite=Lax");
  expect(sess).toContain("Max-Age=86400");
  expect(headers["set-cookie"].some(
    (c) => c.startsWith("wanderlust_session=;"))).toBe(true);
  const cookie = sess.split(";")[0];
  const [, , out] = await callJson(app, "/api/auth/status",
                                   { headers: { cookie } });
  expect(out.principal_id).toBe("principal-test-1");
  return [cookie, out.csrf];
}

describe("private oidc", () => {
  test("unauth gates no data no counts", async () => {
    const app = makeApp();
    for (const pane of ["/", "/trips", "/patterns", "/import"]) {
      const [code, headers] = await call(app, pane);
      expect(code).toBe(303);
      expect(headers.location).toBe(
        `/login?next=${pane === "/" ? "/" : pane}`);
    }
    const [code, , out] = await callJson(app, "/api/days");
    expect(code).toBe(401);
    expect(out.error).toBe("unauthorized");
    const [, , health] = await callJson(app, "/healthz");
    expect(health.demo).toBe(false);
    expect(health.auth_configured).toBe(true);
    expect("counts" in health).toBe(false);
    // old cookie never accepted
    const [oldCode] = await call(app, "/",
      { headers: { cookie: "wanderlust_session=whatever" } });
    expect(oldCode).toBe(303);
  });

  test("doctor probe contract", async () => {
    const app = makeApp();
    const [code, , out] = await callJson(app, "/api/auth");
    expect(code).toBe(200);
    expect(out.private).toBe(true);
    expect(out.configured).toBe(true);
    expect(out.enrolled_by_rp).toEqual({});
    expect(out.auth.oidc_client).toBe("wanderlust-private");
    expect(out.auth.scope).toBe("wanderlust:private:read");
  });

  test("login chrome logout and csrf import", async () => {
    const app = makeApp();
    const [cookie, csrf] = await login(app);
    const [code, , body] = await call(app, "/", { headers: { cookie } });
    expect(code).toBe(200);
    expect(body).toContain("logged in");
    expect(body).toContain('id="auth-logout"');
    // import without csrf refused
    const payload = JSON.stringify({ samples: [
      { kind: "steps", start: "2026-12-20T07:00:00Z",
        end: "2026-12-20T08:00:00Z", value: 100 }] });
    let [icode] = await call(app, "/api/import?filename=x.json", {
      method: "POST", body: payload,
      headers: { cookie, origin: ORIGIN } });
    expect(icode).toBe(403);
    // csrf but no origin refused
    [icode] = await call(app, "/api/import?filename=x.json", {
      method: "POST", body: payload,
      headers: { cookie, "x-csrf-token": csrf } });
    expect(icode).toBe(403);
    // csrf + origin imports
    let out;
    [icode, , out] = await callJson(app, "/api/import?filename=x.json", {
      method: "POST", body: payload,
      headers: { cookie, "x-csrf-token": csrf, origin: ORIGIN } });
    expect(icode).toBe(200);
    expect(out.ok).toBe(true);
    expect(out.inserted).toBe(1);
    // logout needs csrf, then session is gone
    let [lcode] = await call(app, "/api/auth/logout",
      { method: "POST", body: "", headers: { cookie } });
    expect(lcode).toBe(403);
    [lcode] = await call(app, "/api/auth/logout", {
      method: "POST", body: "",
      headers: { cookie, "x-csrf-token": csrf } });
    expect(lcode).toBe(303);
    const [after] = await call(app, "/", { headers: { cookie } });
    expect(after).toBe(303);
  });

  test("no scope no read", async () => {
    const app = makeApp();
    const [cookie] = await login(app, []);
    const [code] = await call(app, "/", { headers: { cookie } });
    expect(code).toBe(303);
    const [acode] = await call(app, "/api/days", { headers: { cookie } });
    expect(acode).toBe(401);
  });

  test("unconfigured fails closed", async () => {
    const app = makeApp({ AUTH_CLIENT_WANDERLUST_PRIVATE_SECRET: null });
    const [code, , body] = await call(app, "/");
    expect(code).toBe(503);
    expect(body).toContain("auth not configured");
    const [acode, , out] = await callJson(app, "/api/days");
    expect(acode).toBe(503);
    expect(out.error).toBe("auth not configured");
    const [, , health] = await callJson(app, "/healthz");
    expect(health.auth_configured).toBe(false);
  });

  test("public demo untouched", async () => {
    const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "wanderlust-demo-"));
    const app = createApp({
      WANDERLUST_DEMO: "1", WANDERLUST_DB: path.join(tmp, "w.db"),
    });
    const [code, , body] = await call(app, "/");
    expect(code).toBe(200);
    expect(body).toContain("synthetic data");
    const [, , health] = await callJson(app, "/healthz");
    expect(health.demo).toBe(true);
    expect(health.counts.samples).toBe(659);
    const [icode, , out] = await callJson(
      app, "/api/import?filename=x.json",
      { method: "POST", body: "{}" });
    expect(icode).toBe(403);
    expect(out.error).toContain("synthetic data");
  });
});
