// static fallback: same renderer, same data shape, standalone snapshot.
//
// renders the four panes from the synthetic demo store into static/ with a
// build stamp, plus style/app/assets copies. verified locally, not
// deployed: if the service is down, this snapshot is what the surface
// looked like, honestly stamped.
//
// javascript (bun) port of build-static.py (oz 2026-12-31).

import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { openDb } from "../server/wanderlust/db.js";
import { seedDemo } from "../server/wanderlust/demo.js";
import { dayDetail, days, journeys, patterns } from "../server/wanderlust/queries.js";
import {
  renderDay, renderDays, renderImport, renderPatterns, renderTrips,
} from "../server/wanderlust/render.js";

const ROOT = path.dirname(path.dirname(fileURLToPath(import.meta.url)));

export function standalone(body) {
  // make a rendered pane standalone: relative links, no external refs,
  // no api calls. the selector script and export links are live-service
  // features; the fallback keeps the read panes and the stamp.
  return body
    .replace(/<script src="https:\/\/themes\.casuconsulto\.click[^>]*><\/script>\n?/g, "")
    .replace(/href="\/day\/(\d{4}-\d{2}-\d{2})"/g, 'href="day/$1.html"')
    .replaceAll('href="/trips"', 'href="trips.html"')
    .replaceAll('href="/patterns"', 'href="patterns.html"')
    .replaceAll('href="/import"', 'href="import.html"')
    .replaceAll('href="/"', 'href="index.html"')
    .replace(/<a href="\/api\/export\/[^"]*">[^<]*<\/a> ·\n?/g, "")
    .replaceAll('href="/', 'href="')
    .replaceAll('src="/', 'src="');
}

export function main() {
  const out = path.join(ROOT, "static");
  fs.mkdirSync(path.join(out, "assets"), { recursive: true });
  const db = openDb(":memory:");
  seedDemo(db);
  const stamp =
    "static snapshot of the synthetic demo, built " +
    new Date().toISOString().slice(0, 16).replace("T", " ") + " utc" +
    " · live service renders the same panes from the same store shape";
  const pages = {
    "index.html": renderDays(days(db), true, stamp),
    "trips.html": renderTrips(journeys(db), true, stamp),
    "patterns.html": renderPatterns(patterns(db), true, stamp),
    "import.html": renderImport(true, stamp),
  };
  const dayOut = path.join(out, "day");
  fs.mkdirSync(dayOut, { recursive: true });
  for (const row of days(db)) {
    let body = standalone(renderDay(dayDetail(db, row.date), true, stamp));
    // day pages sit one level down: re-root relative refs
    body = body.replaceAll('href="day/', 'href="')
      .replaceAll('href="', 'href="../').replaceAll('src="', 'src="../')
      .replaceAll('href="../day/', 'href="')
      .replaceAll('href="../http', 'href="http')
      .replaceAll('src="../http', 'src="http');
    fs.writeFileSync(path.join(dayOut, row.date + ".html"), body);
  }
  for (const [name, body] of Object.entries(pages))
    fs.writeFileSync(path.join(out, name), body);
  // committed rendered-home snapshot for the embed gate; a repo test pins
  // its head metadata against a fresh render so it cannot go stale silently
  const previewDist = path.join(ROOT, "preview-dist");
  fs.mkdirSync(previewDist, { recursive: true });
  fs.writeFileSync(path.join(previewDist, "index.html"), pages["index.html"]);
  for (const rel of ["public/style.css", "public/themes.css",
                     "public/material.css", "public/app.js"])
    fs.copyFileSync(path.join(ROOT, rel), path.join(out, path.basename(rel)));
  const fontsCss = fs.readFileSync(path.join(ROOT, "public", "fonts.css"), "utf8")
    .replaceAll('url("/fonts/', 'url("fonts/');
  fs.writeFileSync(path.join(out, "fonts.css"), fontsCss);
  const fontsOut = path.join(out, "fonts");
  fs.mkdirSync(fontsOut, { recursive: true });
  for (const name of fs.readdirSync(path.join(ROOT, "public", "fonts")))
    fs.copyFileSync(path.join(ROOT, "public", "fonts", name),
                    path.join(fontsOut, name));
  for (const name of fs.readdirSync(path.join(ROOT, "assets")))
    if (/\.(png|svg|webmanifest)$/.test(name))
      fs.copyFileSync(path.join(ROOT, "assets", name),
                      path.join(out, "assets", name));
  console.log("static fallback written to", out);
}

if (import.meta.main) main();
