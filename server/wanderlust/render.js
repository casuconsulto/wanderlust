// html renderer: one renderer for the live service and the static
// fallback, so both surfaces show the same shape from the same data.
//
// panes: days / trips / patterns / import. lowercase display typography.
// mode, conflict, and estimate states carry shape + label encodings, never
// color alone.
//
// auth_state: null for the open synthetic demo / static fallback (no
// auth controls at all), "private" for a logged-in private session
// (log out only; login is unified auth at the IdP).
//
// javascript (bun) port of render.py (oz 2026-12-31), byte-parity
// except one deliberate fix: hour rows without steps were missing
// their opening <tr> (python conditional-expression precedence).

import { BOOT_SNIPPET } from "./boot.js";
import { esc, fmtFixed, fmtIntComma, num, pyRoundInt } from "./py.js";

export const OFFERED_THEMES = "hub,phosphor,terminal,bbs,classic,midnight,paper,studio";
export const OFFERED_FONTS = "gohu,mononoki,bigblueterm,lekton,daddytimemono,hack,system";

export const MODE_GLYPHS = {
  walk: "●", run: "▲", cycle: "◐", bus: "▬", vehicle: "■",
  train: "▭", subway: "▭", tram: "▭", flight: "✈",
  boat: "≈", still: "○", unknown: "◌",
};

export const IDENTITY = {
  title: "wanderlust — walking telemetry",
  description: "a self-hostable walking-telemetry log: health samples and " +
               "timeline segments joined into legs and journeys.",
  canonical_url: "https://wanderlust.casuconsulto.click/",
  image: "https://wanderlust.casuconsulto.click/assets/og.png",
  image_alt: "wanderlust wordmark over a dotted walking route",
  theme_color: "#0b0f0c",
};

export { esc };

export function fmtM(m) {
  if (m === null || m === undefined) return "—";
  const v = num(m);
  if (v >= 1000) return `${fmtFixed(v / 1000, 2)} km`;
  return `${pyRoundInt(v)} m`;
}

export function fmtDuration(s) {
  s = Math.trunc(num(s));
  if (s >= 3600)
    return `${Math.trunc(s / 3600)}h ${String(Math.trunc((s % 3600) / 60)).padStart(2, "0")}m`;
  return s < 600
    ? `${Math.trunc(s / 60)}m ${String(s % 60).padStart(2, "0")}s`
    : `${Math.trunc(s / 60)} min`;
}

export function fmtSpeed(v) {
  return v === null || v === undefined ? "—" : `${fmtFixed(num(v), 2)} m/s`;
}

export function head(pane) {
  const i = IDENTITY;
  return `<!doctype html>
<html lang="en" data-theme="phosphor" data-palette="green" data-font="mono">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>${esc(i.title)}</title>
<meta name="description" content="${esc(i.description)}">
<link rel="canonical" href="${esc(i.canonical_url)}">
<meta property="og:type" content="website">
<meta property="og:site_name" content="wanderlust">
<meta property="og:title" content="${esc(i.title)}">
<meta property="og:description" content="${esc(i.description)}">
<meta property="og:url" content="${esc(i.canonical_url)}">
<meta property="og:image" content="${esc(i.image)}">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta property="og:image:alt" content="${esc(i.image_alt)}">
<meta name="twitter:card" content="summary_large_image">
<meta name="twitter:title" content="${esc(i.title)}">
<meta name="twitter:description" content="${esc(i.description)}">
<meta name="twitter:image" content="${esc(i.image)}">
<meta name="theme-color" content="${esc(i.theme_color)}">
<link rel="icon" href="/assets/favicon.svg" type="image/svg+xml">
<link rel="apple-touch-icon" href="/assets/icon-192.png">
<link rel="manifest" href="/assets/manifest.webmanifest">
<link rel="stylesheet" href="/themes.css">
<link rel="stylesheet" href="/material.css">
<link rel="stylesheet" href="/fonts.css">
<link rel="stylesheet" href="/style.css">
<script data-host="wanderlust" data-default-theme="phosphor" data-themes="${OFFERED_THEMES}" data-fonts="${OFFERED_FONTS}">${BOOT_SNIPPET}</script>
<script src="https://themes.casuconsulto.click/v1/selector.js" defer data-casu-selector data-host="wanderlust" data-default-theme="phosphor" data-themes="${OFFERED_THEMES}" data-fonts="${OFFERED_FONTS}"></script>
</head>
<body>
`;
}

export function chrome(pane, demo, body, stamp = null, authState = null) {
  const tabs = [["days", "/", "days"], ["trips", "/trips", "trips"],
                ["patterns", "/patterns", "patterns"], ["import", "/import", "import"]];
  const tabHtml = tabs.map(([key, href, label]) =>
    `<a class="tab${key === pane ? " tab-on" : ""}" href="${href}"` +
    `${key === pane ? ' aria-current="page"' : ""}>${label}</a>`).join("");
  const badge = demo
    ? '<span class="badge" title="this deployment shows synthetic data only">synthetic data</span>'
    : "";
  const stampHtml = stamp ? `<p class="stamp">${esc(stamp)}</p>` : "";
  let authHtml = "";
  if (authState === "private") {
    // logged in via unified auth: log out only.
    authHtml = `<section class="auth-controls" aria-label="auth">
<p class="auth-status" id="auth-status" role="status" aria-live="polite">● logged in</p>
<div class="auth-actions">
<button id="auth-logout" type="button">◆ log out</button>
</div>
</section>
`;
  }
  return `${head(pane)}
<div class="wrap">
<header class="top">
  <h1><span aria-hidden="true">●─●─◆</span> wanderlust</h1> ${badge}
</header>
<p class="tagline">walking telemetry, joined from health samples and timeline segments.</p>
${authHtml}<nav class="tabs" aria-label="wanderlust sections">${tabHtml}</nav>
<main>
${body}
</main>
<footer>
  <p><a href="/api/export/json">export json</a> ·
  <a href="/api/export/fhir">export fhir</a> ·
  <a href="/api/export/healthkit">export healthkit</a> ·
  <a href="https://github.com/casuconsulto/wanderlust">source</a></p>
  ${stampHtml}
</footer>
</div>
<script src="/app.js" defer></script>
</body>
</html>
`;
}

export function renderDays(dayRows, demo, stamp = null, authState = null) {
  if (!dayRows.length) {
    const body = '<p class="empty">no telemetry yet. <a href="/import">import a file</a> to begin.</p>';
    return chrome("days", demo, body, stamp, authState);
  }
  const rows = [];
  for (const d of dayRows) {
    const conflict = d.conflicts
      ? `<span class="conflict" title="${d.conflicts} leg(s) where mode and evidence disagree">◆ ${d.conflicts}</span>`
      : "";
    rows.push(
      "<tr>" +
      `<td class="date"><a href="/day/${esc(d.date)}">${esc(d.date)}</a></td>` +
      `<td class="num">${fmtIntComma(d.steps ?? 0)}</td>` +
      `<td class="num">${fmtM(d.distance_m)}</td>` +
      `<td class="num">${fmtM(d.walk_m)}</td>` +
      `<td class="num">${fmtSpeed(d.walking_speed_mps)}</td>` +
      `<td class="num">${Math.trunc(num(d.flights ?? 0))}</td>` +
      `<td>${conflict}</td>` +
      "</tr>");
  }
  const body = `<h1>days</h1>
<div class="table-wrap"><table>
<thead><tr><th>date</th><th class="num">steps</th><th class="num">distance</th>
<th class="num">walked legs</th><th class="num">avg speed</th><th class="num">flights</th><th></th></tr></thead>
<tbody>${rows.join("")}</tbody></table></div>
<p class="note">◆ marks days with a leg where the recorded mode and the health evidence disagree. the disagreement is kept, not resolved.</p>`;
  return chrome("days", demo, body, stamp, authState);
}

function legRow(leg) {
  const glyph = MODE_GLYPHS[leg.mode] || "◌";
  let moving = "";
  if (leg.moving_speed_mps !== null && leg.moving_speed_mps !== undefined)
    moving = ` <span class="estimate" title="${esc(leg.moving_basis || "")}">` +
             `≈ ${fmtSpeed(leg.moving_speed_mps)} moving est.</span>`;
  let conflict = "";
  if (leg.conflict)
    conflict = `<div class="conflict-line">◆ conflict — ${esc(leg.conflict)}</div>`;
  const cadence = leg.evidence.cadence_spm;
  const evidence = cadence ? ` · ${cadence} steps/min` : "";
  return `<li class="leg">
  <span class="glyph" aria-hidden="true">${glyph}</span>
  <span class="mode">${esc(leg.mode)}</span>
  <span class="when">${esc(leg.start)}–${esc(leg.end)}</span>
  <span class="nums">${fmtDuration(leg.duration_s)} · ${fmtM(leg.distance_m)} · ${fmtSpeed(leg.raw_speed_mps)} raw${moving}${evidence}</span>
  ${conflict}
</li>`;
}

export function renderDay(detail, demo, stamp = null, authState = null) {
  // one day at hour grain: hourly telemetry, every leg, places.
  const d = detail.summary;
  const hours = detail.hours;
  const maxSteps = Math.max(0, ...hours.map((h) => num(h.steps ?? 0))) || 1;
  const hourRows = [];
  for (const h of hours) {
    const steps = h.steps;
    let bar = "";
    if (steps && num(steps))
      bar = `<span class="bar-track"><span class="bar" ` +
            `style="width:${pyRoundInt(num(steps) / maxSteps * 100)}%"></span></span>`;
    const hh = String(h.hour).padStart(2, "0");
    hourRows.push(
      "<tr>" +
      (steps !== null && steps !== undefined
        ? `<td class="date">${hh}:00</td><td class="num">${fmtIntComma(steps)}</td>`
        : `<td class="date">${hh}:00</td><td class="num">—</td>`) +
      `<td class="hour-bar">${bar}</td>` +
      `<td class="num">${fmtM(h.distance_m)}</td>` +
      `<td class="num">${fmtSpeed(h.walking_speed_mps)}</td>` +
      `<td class="num">${h.flights != null ? Math.trunc(num(h.flights)) : "—"}</td>` +
      "</tr>");
  }
  const legs = detail.legs.map(legRow).join("");
  const places = detail.places.map((p) =>
    `<li class="place"><span class="glyph" aria-hidden="true">◎</span> ` +
    `${esc(p.label || "place")} <span class="when">${esc(p.start)}–${esc(p.end)}</span></li>`
  ).join("");
  const trips = legs || places
    ? `<h2>legs</h2><ul class="legs">${legs}${places}</ul>`
    : '<p class="empty">no legs recorded this day.</p>';
  const body = `<h1>${esc(detail.date)}</h1>
<section class="headlines">
  <div><strong>${fmtIntComma(d.steps ?? 0)}</strong> <span>steps</span></div>
  <div><strong>${fmtM(d.distance_m)}</strong> <span>distance</span></div>
  <div><strong>${fmtM(d.walk_m)}</strong> <span>walked in legs</span></div>
  <div><strong>${fmtSpeed(d.walking_speed_mps)}</strong> <span>avg speed</span></div>
  <div><strong>${Math.trunc(num(d.flights ?? 0))}</strong> <span>flights</span></div>
</section>
<h2>by hour</h2>
<div class="table-wrap"><table>
<thead><tr><th>hour</th><th class="num">steps</th><th></th><th class="num">distance</th>
<th class="num">avg speed</th><th class="num">flights</th></tr></thead>
<tbody>${hourRows.join("")}</tbody></table></div>
${trips}
<p class="note"><a href="/">← all days</a></p>`;
  return chrome("days", demo, body, stamp, authState);
}

export function renderTrips(journeyRows, demo, stamp = null, authState = null) {
  if (!journeyRows.length) {
    const body = '<p class="empty">no trips yet. <a href="/import">import a timeline file</a> to begin.</p>';
    return chrome("trips", demo, body, stamp, authState);
  }
  const blocks = [];
  for (const j of journeyRows) {
    const places = j.places.map((p) =>
      `<li class="place"><span class="glyph" aria-hidden="true">◎</span> ` +
      `${esc(p.label || "place")} <span class="when">${esc(p.start)}–${esc(p.end)}</span></li>`
    ).join("");
    const legs = j.legs.map(legRow).join("");
    blocks.push(`<section class="journey">
<h2>${esc(j.date)} <span class="when">${esc(j.start)}–${esc(j.end)}</span>
<span class="journey-meta">${j.leg_count} leg${j.leg_count !== 1 ? "s" : ""} · ${fmtM(j.distance_m)}</span></h2>
<ul class="legs">${legs}${places}</ul>
</section>`);
  }
  const body = "<h1>trips</h1>" + blocks.join("") + (
    '<p class="note">a leg is one continuous segment in one mode; legs chain into a ' +
    'journey across short gaps and brief stops. raw speed is distance over elapsed ' +
    'time; moving speed is an estimate from walking-speed samples, labeled as one.</p>');
  return chrome("trips", demo, body, stamp, authState);
}

export function renderPatterns(p, demo, stamp = null, authState = null) {
  const maxWalk = Math.max(0, ...p.by_hour.map((h) => num(h.walk_m))) || 1;
  const bars = p.by_hour.map((h) =>
    `<div class="bar-row"><span class="bar-label">${String(h.hour).padStart(2, "0")}:00</span> ` +
    `<span class="bar-track"><span class="bar" ` +
    `style="width:${pyRoundInt(num(h.walk_m) / maxWalk * 100)}%"></span></span> ` +
    `<span class="bar-value">${fmtM(h.walk_m)}</span></div>`).join("");
  const modes = Object.entries(p.by_mode)
    .sort((a, b) => b[1] - a[1])
    .map(([m, n]) =>
      `<li><span class="glyph" aria-hidden="true">${MODE_GLYPHS[m] || "◌"}</span> ` +
      `${esc(m)} — ${n} leg${n !== 1 ? "s" : ""}</li>`).join("");
  const speed = p.walk_speed_mps;
  const body = `<h1>patterns</h1>
<section class="headlines">
  <div><strong>${p.days_recorded}</strong> <span>days recorded</span></div>
  <div><strong>${fmtIntComma(p.steps_total)}</strong> <span>steps</span></div>
  <div><strong>${fmtM(p.walk_distance_m)}</strong> <span>walked in legs</span></div>
  <div><strong>${p.legs_total}</strong> <span>legs</span></div>
  <div><strong>${p.conflicts}</strong> <span>◆ conflicts kept</span></div>
</section>
<h2>walked distance by hour of leg start</h2>
<div class="bars">${bars}</div>
<h2>legs by mode</h2>
<ul class="modes">${modes}</ul>
<h2>walking raw speed</h2>
<p class="note">median ${fmtSpeed(speed.median)} · middle half ${fmtSpeed(speed.p25)}–${fmtSpeed(speed.p75)} · ${speed.n} walking legs. raw speed includes every red light; that is what it is for.</p>`;
  return chrome("patterns", demo, body, stamp, authState);
}

export function renderImport(demo, stamp = null, authState = null) {
  let body;
  if (demo) {
    body = `<h1>import</h1>
<p>this deployment runs on synthetic data, so importing is off here.
<a href="https://github.com/casuconsulto/wanderlust">run your own copy</a> and your
health and timeline files stay on your box.</p>
<h2>accepted files</h2>
<ul>
<li>apple health <code>export.xml</code> — walking quantity types</li>
<li>google takeout zip, semantic location history json, or device <code>Timeline.json</code> — activity segments and place visits; coordinates are never stored</li>
<li>wanderlust json — the export shape, re-importable</li>
</ul>
<p class="note">imports are idempotent: the same file twice changes nothing.
raw records are kept as imported; legs and journeys rebuild from them.</p>`;
  } else {
    body = `<h1>import</h1>
<div id="drop" class="drop" tabindex="0">
  <p>drop health or timeline files here, or</p>
  <label class="file-label">choose files
    <input id="file-input" type="file" multiple
      accept=".xml,.json,.zip,application/json,text/xml,application/zip">
  </label>
  <p id="import-status" class="note" role="status"></p>
</div>
<h2>accepted files</h2>
<ul>
<li>apple health <code>export.xml</code> — walking quantity types</li>
<li>google takeout zip, semantic location history json, or device <code>Timeline.json</code> — activity segments and place visits; coordinates are never stored</li>
<li>wanderlust json — the export shape, re-importable</li>
</ul>
<p class="note">imports are idempotent: the same file twice changes nothing.
raw records are kept as imported; legs and journeys rebuild from them.</p>`;
  }
  return chrome("import", demo, body, stamp, authState);
}

export const LOGIN_NEXT_PATHS = ["/", "/trips", "/patterns", "/import"];

export function safeNextPath(value) {
  // post-login destination: pane paths only, never an open redirect.
  if (LOGIN_NEXT_PATHS.includes(value)) return value;
  if (typeof value === "string" && value.length === 15 &&
      value.startsWith("/day/") &&
      [...value.slice(5)].every((c) => /\d/.test(c) || c === "-"))
    return value;
  return "/";
}
