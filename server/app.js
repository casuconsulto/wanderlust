// wanderlust service: walking telemetry ui + json api, javascript (bun).
//
// environment:
//   PORT                 listen port (default 8148)
//   HOST                 listen host (default 127.0.0.1)
//   WANDERLUST_DB        sqlite path (default ./wanderlust.db)
//   WANDERLUST_DEMO      "1" seeds synthetic data and disables import;
//                        the public preview demo stays open, no auth
//   WANDERLUST_TZ        timezone for day boundaries (default UTC)
//   WANDERLUST_TOKEN_FILE  deploy token file served at /.deploy-token
//
// private mode (WANDERLUST_PRIVATE=1) gates every pane/api/export/
// import behind unified auth (wanderlust/auth.js): oidc-lite
// code+PKCE against auth.casuconsulto.click, client
// wanderlust-private, scope wanderlust:private:read. no passcode,
// no per-host passkey. fails closed 503 when unconfigured. env:
//   AUTH_CLIENT_WANDERLUST_PRIVATE_SECRET  oidc client secret
//   WANDERLUST_OIDC_SESSION_FILE  session store (default beside
//                             WANDERLUST_AUTH_STORE / WANDERLUST_DB)
//   WANDERLUST_ORIGINS        comma list of allowlisted origins for
//                             the csrf same-origin brake
//                             (default https://wanderlust-private.casuconsulto.click)
//   WANDERLUST_IDLE_EXIT_SECONDS
//                             exit after this long with no request and
//                             none active (default 600 private, 0 =
//                             never for demo/preview/local; the preview
//                             unit sets 600 — preview/private are
//                             on-demand socket-activated tenants,
//                             oz 2026-12-31)
//
// laziness: with systemd socket activation (LISTEN_FDS>=1) the
// listening socket is fd 3 and no port is bound here, so the service
// only runs when a request arrives and exits when idle.
//
// javascript (bun) port of app.py (oz 2026-12-31 python->js),
// behavior-parity: routes, status, cookies, auth gate, db, env.
// python app.py stays in tree + on box as rollback.

import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { Auth, SCOPE } from "./wanderlust/auth.js";
import { counts, importBatch, openDb } from "./wanderlust/db.js";
import { seedDemo } from "./wanderlust/demo.js";
import { exportFhir, exportHealthkit, exportJson } from "./wanderlust/export.js";
import { dedupeBatches, parseImportBytes } from "./wanderlust/importers.js";
import { rebuildLegs } from "./wanderlust/legs.js";
import { OIDCClient } from "./wanderlust/oidc_auth.js";
import { pyJson } from "./wanderlust/py.js";
import { dayDetail, days, journeys, patterns } from "./wanderlust/queries.js";
import {
  renderDay, renderDays, renderImport, renderPatterns, renderTrips,
  safeNextPath,
} from "./wanderlust/render.js";

export const VERSION = "0.1.0";
const ROOT = path.dirname(path.dirname(fileURLToPath(import.meta.url)));
export const MAX_IMPORT_BYTES = 256 * 1024 * 1024;
export const PANE_PATHS = ["/", "/trips", "/patterns", "/import"];

const STATIC_FILES = {
  "/style.css": ["public/style.css", "text/css; charset=utf-8"],
  "/themes.css": ["public/themes.css", "text/css; charset=utf-8"],
  "/material.css": ["public/material.css", "text/css; charset=utf-8"],
  "/fonts.css": ["public/fonts.css", "text/css; charset=utf-8"],
  "/app.js": ["public/app.js", "text/javascript; charset=utf-8"],
  "/og.png": ["assets/og.png", "image/png"],
  "/assets/og.png": ["assets/og.png", "image/png"],
  "/assets/favicon.svg": ["assets/favicon.svg", "image/svg+xml"],
  "/assets/icon-192.png": ["assets/icon-192.png", "image/png"],
  "/assets/icon-512.png": ["assets/icon-512.png", "image/png"],
  "/assets/manifest.webmanifest": ["assets/manifest.webmanifest",
                                   "application/manifest+json"],
  "/favicon.ico": ["assets/favicon.svg", "image/svg+xml"],
};

export function resolveIdleExit(env, isPrivate) {
  const raw = env.WANDERLUST_IDLE_EXIT_SECONDS;
  if (raw === undefined || String(raw).trim() === "")
    return isPrivate ? 600.0 : 0.0;
  const value = Number(raw);
  if (!Number.isFinite(value) || value < 0)
    throw new Error("WANDERLUST_IDLE_EXIT_SECONDS must be a number >= 0");
  return value;
}

export class Config {
  constructor(env = null) {
    const e = env ?? process.env;
    this.env = e;
    this.demo = e.WANDERLUST_DEMO === "1";
    this.auth = new Auth(e);
    this.private = this.auth.private;
    this.dbPath = e.WANDERLUST_DB || path.join(ROOT, "wanderlust.db");
    this.tokenFile = e.WANDERLUST_TOKEN_FILE || "";
    this.host = e.HOST || "127.0.0.1";
    this.port = parseInt(e.PORT || "8148", 10);
    this.idleExitSeconds = resolveIdleExit(e, this.private);
  }
}

function originOf(url) {
  // scheme://host[:port] of an Origin/Referer value, normalized.
  if (!url) return null;
  let parts;
  try { parts = new URL(String(url).trim()); } catch { return null; }
  const host = (parts.hostname || "").toLowerCase();
  if (!["http:", "https:"].includes(parts.protocol) || !host) return null;
  const netloc = host.includes(":") && !host.startsWith("[")
    ? `[${host}]` : host;
  return `${parts.protocol}//${netloc}` +
    (parts.port ? `:${parts.port}` : "");
}

function pyInt(text) {
  if (!/^[+-]?\d+$/.test(String(text).trim()))
    throw new Error(`invalid literal for int() with base 10: '${text}'`);
  return parseInt(text, 10);
}

export function createApp(env = null) {
  const config = new Config(env);
  const conn = openDb(config.dbPath);
  if (config.demo) seedDemo(conn);

  // response helpers -------------------------------------------------
  const send = (status, body, contentType = "text/html; charset=utf-8",
                headers = []) => {
    const buf = Buffer.isBuffer(body) ? body : Buffer.from(String(body), "utf8");
    const hdrs = [
      ["Content-Type", contentType],
      ["Content-Length", String(buf.length)],
      ["X-Content-Type-Options", "nosniff"],
    ];
    if (config.private) hdrs.push(["Cache-Control", "no-store"]);
    hdrs.push(...headers);
    return { status, headers: hdrs, body: buf };
  };
  const json = (status, payload, headers = []) =>
    send(status, pyJson(payload), "application/json; charset=utf-8", headers);
  const redirect = (location) =>
    send(302, "", "text/plain; charset=utf-8", [["Location", location]]);

  async function handler(request) {
    const method = request.method;
    const headers = request.headers;
    const header = (name) =>
      typeof headers.get === "function" ? headers.get(name)
        : headers[name.toLowerCase()] ?? null;
    // memoized live session for this request (introspection cached)
    let sessPromise = null;
    const session = () => {
      if (!config.private) return Promise.resolve(null);
      sessPromise ??= config.auth.session(headers);
      return sessPromise;
    };
    const authed = async () =>
      config.private && config.auth.configured &&
      OIDCClient.requireScope(await session(), SCOPE);

    const csrfOriginOk = (require) => {
      // same-origin brake beside SameSite=Strict: an Origin or
      // Referer, when present, must be allowlisted; cookie-
      // authenticated posts must carry one of them.
      const origin = header("origin");
      if (origin) return config.auth.origins.includes(originOf(origin));
      const referer = header("referer");
      if (referer) return config.auth.origins.includes(originOf(referer));
      return !require;
    };

    const unconfigured = (p) => {
      // private mode fails closed: no pane, no api, no login
      // form until secret/origins are all in place.
      if (p.startsWith("/api/"))
        return json(503, { ok: false, error: "auth not configured" });
      return send(503,
        "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">" +
        "<meta name=\"viewport\" content=\"width=device-width, " +
        "initial-scale=1\"><title>wanderlust</title></head><body>" +
        "<main><h1>wanderlust</h1>" +
        "<p>▲ auth not configured</p></main></body></html>");
    };

    const healthz = () => {
      const payload = { ok: true, service: "wanderlust",
                        version: VERSION, demo: config.demo };
      if (config.private) {
        // minimal in private, authed or not: no counts.
        payload.auth_configured = config.auth.configured;
        return json(200, payload);
      }
      payload.counts = counts(conn);
      return json(200, payload);
    };

    const deployToken = () => {
      if (config.tokenFile && fs.existsSync(config.tokenFile))
        return send(200, fs.readFileSync(config.tokenFile, "utf8").trim(),
                    "text/plain; charset=utf-8");
      return json(404, { ok: false, error: "no deploy token" });
    };

    const staticFile = (p) => {
      // static assets needed for login/theme stay open in
      // private mode; everything else static-shaped is gated.
      if (p.startsWith("/fonts/") && p.endsWith(".woff2")) {
        const name = path.basename(p);
        const full = path.join(ROOT, "public", "fonts", name);
        if (!fs.existsSync(full))
          return json(404, { ok: false, error: "not found" });
        return send(200, fs.readFileSync(full), "font/woff2");
      }
      if (p in STATIC_FILES) {
        const [rel, contentType] = STATIC_FILES[p];
        const full = path.join(ROOT, rel);
        if (!fs.existsSync(full))
          return json(404, { ok: false, error: "not found" });
        return send(200, fs.readFileSync(full), contentType);
      }
      return null;
    };

    const loginPage = async (query) => {
      const nxt = safeNextPath(query.next?.[0] ?? "/");
      if (!config.private) return redirect(nxt);
      if (!config.auth.configured) return unconfigured("/login");
      if (await authed()) return redirect(nxt);
      const [status, hdrs, body] = config.auth.oidc.beginLogin(nxt);
      return send(status, body, "text/plain; charset=utf-8", hdrs);
    };

    const authCallback = async (query) => {
      if (!config.private)
        return json(404, { ok: false, error: "not found" });
      const flat = {};
      for (const [k, v] of Object.entries(query)) flat[k] = v[0];
      const [status, hdrs, body, sess] =
        await config.auth.oidc.handleCallback(flat, header("cookie") || "");
      if (sess)
        console.log(`oidc login wanderlust-private principal=${sess.principal_id}`);
      return send(status, body, "text/plain; charset=utf-8", hdrs);
    };

    const authLogout = async () => {
      if (!config.private)
        return json(404, { ok: false, error: "not found" });
      if (!config.auth.configured)
        return json(503, { ok: false, error: "auth not configured" });
      if (await authed() &&
          !OIDCClient.csrfOk(await session(), header("x-csrf-token")))
        return json(403, { ok: false, error: "csrf required" });
      const [status, hdrs, body] =
        config.auth.oidc.endSession(header("cookie") || "", "/login");
      return send(status, body, "text/plain; charset=utf-8", hdrs);
    };

    const authStatus = async () => {
      const sess = config.private ? await session() : null;
      return json(200, {
        ok: true, private: config.private, demo: config.demo,
        auth_configured: Boolean(config.private && config.auth.configured),
        authed: Boolean(sess && await authed()),
        principal_id: sess ? sess.principal_id : null,
        username: sess ? sess.username ?? null : null,
        scopes: sess ? sess.scopes : [],
        csrf: sess ? sess.csrf : null,
      });
    };

    const authSummary = async () => {
      // doctor probe contract: configured + enrolled_by_rp,
      // top-level and under auth (casu summary shape).
      const summary = config.private ? config.auth.summary()
        : { configured: false, enrolled: null, enrolled_by_rp: {} };
      return json(200, {
        ok: true, private: config.private, demo: config.demo,
        authed: await authed(),
        configured: summary.configured,
        enrolled_by_rp: summary.enrolled_by_rp,
        auth: summary,
      });
    };

    const routeGet = (p, query) => {
      const authState = config.private ? "private" : null;
      if (p === "/")
        return send(200, renderDays(days(conn), config.demo, null, authState));
      if (p === "/trips")
        return send(200, renderTrips(journeys(conn), config.demo, null, authState));
      if (p === "/patterns")
        return send(200, renderPatterns(patterns(conn), config.demo, null, authState));
      if (p === "/import")
        return send(200, renderImport(config.demo, null, authState));
      if (p.startsWith("/day/") || p.startsWith("/api/day/")) {
        const date = p.split("/").pop();
        if (date.length !== 10 || date[4] !== "-" || date[7] !== "-" ||
            !/^\d+$/.test(date.slice(0, 4) + date.slice(5, 7) + date.slice(8)))
          return json(404, { ok: false, error: "not found" });
        const detail = dayDetail(conn, date);
        if (p.startsWith("/api/")) return json(200, detail);
        return send(200, renderDay(detail, config.demo, null, authState));
      }
      if (p === "/api/days") return json(200, { days: days(conn) });
      if (p === "/api/journeys") {
        const limit = Math.min(200, pyInt(query.limit?.[0] ?? "60"));
        return json(200, { journeys: journeys(conn, limit) });
      }
      if (p === "/api/patterns") return json(200, patterns(conn));
      if (p === "/api/export/json") return json(200, exportJson(conn));
      if (p === "/api/export/fhir") return json(200, exportFhir(conn));
      if (p === "/api/export/healthkit") return json(200, exportHealthkit(conn));
      return json(404, { ok: false, error: "not found" });
    };

    const importData = async (query) => {
      // private import is cookie-authenticated: csrf token +
      // same-origin origin/referer, on top of the session
      // gate already applied in route().
      if (config.private &&
          !OIDCClient.csrfOk(await session(), header("x-csrf-token")))
        return json(403, { ok: false, error: "csrf required" });
      if (config.private && !csrfOriginOk(true))
        return json(403, { ok: false, error: "origin not allowed" });
      if (config.demo)
        return json(403, {
          ok: false,
          error: "this deployment runs on synthetic data; " +
                 "run your own copy to import yours",
        });
      const length = request.contentLength ?? request.body?.length ?? 0;
      if (length <= 0 || length > MAX_IMPORT_BYTES)
        return json(413, {
          ok: false,
          error: `import size must be 1..${MAX_IMPORT_BYTES} bytes` });
      const filename = query.filename?.[0] ?? "import.json";
      let batches, deduped;
      try {
        batches = parseImportBytes(filename, request.body);
        deduped = dedupeBatches(batches);
      } catch (exc) {
        return json(400, { ok: false, error: exc.message });
      }
      const results = [];
      for (const batch of batches) {
        const name = batch.filename + (batch.member ? "!" + batch.member : "");
        results.push({ file: name, ...importBatch(
          conn, batch.source, name, batch.content,
          { samples: batch.samples, segments: batch.segments }) });
      }
      const rebuilt = rebuildLegs(conn);
      const total = { inserted: 0, skipped: 0, deduped: 0 };
      for (const k of ["inserted", "skipped", "deduped"])
        total[k] = results.reduce((a, r) => a + (r[k] || 0), 0);
      total.deduped = deduped;
      return json(200, { ok: true, ...total, ...rebuilt, batches: results });
    };

    const route = async (p, query) => {
      if (method === "GET" || method === "HEAD") {
        if (p === "/healthz") return healthz();
        if (p === "/.deploy-token") return deployToken();
        if (p === "/login") return loginPage(query);
        if (p === "/auth/callback") return authCallback(query);
        if (p === "/api/auth/status") return authStatus();
        if (p === "/api/auth") return authSummary();
        const stat = staticFile(p);
        if (stat) return stat;
      }
      if (method === "POST" && p === "/api/auth/logout")
        return authLogout();

      // everything below is data: panes, api, export, import.
      if (config.private) {
        if (!config.auth.configured) return unconfigured(p);
        if (!await authed()) {
          if (p.startsWith("/api/"))
            return json(401, { ok: false, error: "unauthorized" });
          return send(303, "", "text/plain; charset=utf-8",
            [["Location", "/login?next=" +
              p.split("/").map(encodeURIComponent).join("/")]]);
        }
      }
      if (method === "GET" || method === "HEAD") return routeGet(p, query);
      if (method === "POST" && p === "/api/import") return importData(query);
      return json(404, { ok: false, error: "not found" });
    };

    // dispatch -------------------------------------------------------
    if (!["GET", "HEAD", "POST", "PUT", "DELETE", "PATCH"].includes(method))
      return send(501, `Unsupported method ('${method}')`,
                  "text/html; charset=utf-8");
    const qIndex = request.url.indexOf("?");
    const rawPath = qIndex >= 0 ? request.url.slice(0, qIndex) : request.url;
    const rawQuery = qIndex >= 0 ? request.url.slice(qIndex + 1) : "";
    const p = rawPath.replace(/\/+$/, "") || "/";
    const query = {};
    for (const [k, v] of new URLSearchParams(rawQuery))
      (query[k] ??= []).push(v);
    try {
      return await route(p, query);
    } catch (exc) {
      // keep the service up; name it
      return json(500, { ok: false, error: String(exc.message ?? exc) });
    }
  }

  return { config, db: conn, handler };
}

// http serving via node:http in both modes: raw request path preserved,
// multiple set-cookie headers preserved. socket-activated mode:
// systemd passes the listen socket as fd 3; bun node:http listen({fd})
// never accepts (verified bun 1.4.4 in elicit port), so accept via
// node:net and hand sockets to the http server.
export async function serveHttp(app, { fd = null } = {}) {
  const { createServer } = await import("node:http");
  const idleSeconds = app.config.idleExitSeconds;
  let active = 0;
  let lastActivity = Date.now();
  if (idleSeconds > 0) {
    const timer = setInterval(() => {
      if (active === 0 && Date.now() - lastActivity >= idleSeconds * 1000)
        process.exit(0);
    }, Math.min(500, Math.max(50, idleSeconds * 250)));
    timer.unref?.();
  }
  const server = createServer(async (req, res) => {
    active++;
    lastActivity = Date.now();
    try {
      const chunks = [];
      let stored = 0, total = 0;
      for await (const chunk of req) {
        total += chunk.length;
        if (stored <= MAX_IMPORT_BYTES) {
          chunks.push(chunk);
          stored += chunk.length;
        }
      }
      const declared = parseInt(req.headers["content-length"] || "", 10);
      const response = await app.handler({
        method: req.method,
        url: req.url,
        headers: new Headers(req.headers),
        body: Buffer.concat(chunks),
        contentLength: Number.isNaN(declared) ? total : declared,
      });
      const headers = [["Server", `wanderlust/${VERSION}`]];
      const cookies = [];
      for (const [k, v] of response.headers) {
        if (k.toLowerCase() === "set-cookie") cookies.push(v);
        else headers.push([k, v]);
      }
      if (cookies.length) headers.push(["Set-Cookie", cookies]);
      res.writeHead(response.status, headers);
      if (req.method !== "HEAD" && response.body.length)
        res.write(response.body);
      res.end();
      process.stderr.write(
        `${req.socket.remoteAddress} "${req.method} ${req.url} ` +
        `HTTP/${req.httpVersion}" ${response.status} -\n`);
    } catch {
      if (!res.headersSent) res.writeHead(500);
      res.end();
    } finally {
      active--;
      lastActivity = Date.now();
    }
  });
  if (fd !== null) {
    const { createServer: netServer } = await import("node:net");
    const ns = netServer((c) => server.emit("connection", c));
    ns.listen({ fd });
    return ns;
  }
  server.listen(app.config.port, app.config.host);
  return server;
}

function listenFds(env) {
  const n = parseInt(env.LISTEN_FDS || "0", 10);
  return Number.isNaN(n) ? 0 : n;
}

const pyBool = (b) => (b ? "True" : "False");
const fmtG = (v) => String(Number(v.toPrecision(6)));

if (import.meta.main) {
  const app = createApp();
  const { config } = app;
  const activated = listenFds(config.env) >= 1 &&
    String(config.env.LISTEN_PID || process.pid) === String(process.pid);
  const where = activated ? "socket-activated fd 3"
    : `${config.host}:${config.port}`;
  console.log(
    `wanderlust ${VERSION} listening on ${where} ` +
    `demo=${pyBool(config.demo)} private=${pyBool(config.private)} ` +
    `auth_configured=${pyBool(Boolean(config.private && config.auth.configured))} ` +
    `idle_exit=${fmtG(config.idleExitSeconds)}s`);
  if (config.private && !config.auth.configured)
    // names only, never values; gated surfaces answer 503.
    console.log("wanderlust private auth not configured; missing: " +
                config.auth.missing().join("; "));
  await serveHttp(app, { fd: activated ? 3 : null });
}
