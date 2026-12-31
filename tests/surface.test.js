// surface tests, javascript (bun) port of test_surface.py
// (oz 2026-12-31 python->js port).
import { describe, expect, test } from "bun:test";
import fs from "node:fs";
import path from "node:path";
import { openDb } from "../server/wanderlust/db.js";
import { seedDemo } from "../server/wanderlust/demo.js";
import { days, journeys, patterns } from "../server/wanderlust/queries.js";
import {
  IDENTITY, renderDays, renderImport, renderPatterns, renderTrips,
} from "../server/wanderlust/render.js";
import { standalone } from "../scripts/build-static.js";

const ROOT = path.join(import.meta.dirname, "..");
const BANNED = ["placeholder", "not wired", "not-wired", "proof of concept",
                "coming soon", "lorem", "mockup", "todo"];

const db = openDb(":memory:");
seedDemo(db);
const pages = {
  days: renderDays(days(db), true),
  trips: renderTrips(journeys(db), true),
  patterns: renderPatterns(patterns(db), true),
  import: renderImport(true),
};

describe("surface", () => {
  test("embed identity on every pane", () => {
    for (const page of Object.values(pages)) {
      expect(page).toContain('property="og:image"');
      expect(page).toContain(IDENTITY.image);
      expect(page).toContain('name="twitter:card"');
      expect(page).toContain('rel="manifest"');
      expect(page).toContain('rel="apple-touch-icon"');
      expect(page).toContain("<title>wanderlust");
    }
  });

  test("no process narration", () => {
    for (const [name, page] of Object.entries(pages)) {
      const lowered = page.toLowerCase();
      for (const word of BANNED)
        expect(lowered, `${word} in ${name}`).not.toContain(word);
    }
  });

  test("synthetic badge and conflict visible", () => {
    expect(pages.days).toContain("synthetic data");
    expect(pages.trips).toContain("◆ conflict");
    expect(pages.trips).toContain("moving est.");
  });

  test("manifest matches rendered identity", () => {
    const manifest = JSON.parse(
      fs.readFileSync(path.join(ROOT, "casu.json"), "utf8"));
    const identity = manifest.embed.identity;
    expect(manifest.embed.web).toBe(true);
    expect(identity.title).toBe(IDENTITY.title);
    expect(identity.canonical_url).toBe(IDENTITY.canonical_url);
    expect(identity.image).toBe(IDENTITY.image);
    expect(manifest.type).toBe("service");
    for (const sig of manifest.signature)
      expect(fs.existsSync(path.join(ROOT, sig)), sig).toBe(true);
  });

  test("og asset is 1200x630", () => {
    const header = fs.readFileSync(path.join(ROOT, "assets", "og.png"))
      .subarray(0, 24);
    expect([...header.subarray(0, 8)])
      .toEqual([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);
    expect(header.readUInt32BE(16)).toBe(1200);
    expect(header.readUInt32BE(20)).toBe(630);
  });

  test("rendered entry snapshot matches fresh render", () => {
    const snapshot = fs.readFileSync(
      path.join(ROOT, "preview-dist", "index.html"), "utf8");
    const freshHead = pages.days.split("</head>")[0];
    const snapshotHead = snapshot.split("</head>")[0];
    expect(snapshotHead).toBe(freshHead);
  });

  test("shared theme selector wired", () => {
    for (const page of Object.values(pages)) {
      expect(page).toContain("/themes.css");
      expect(page).toContain("/material.css");
      expect(page).toContain("themes.casuconsulto.click/v1/selector.js");
      expect(page).toContain('data-host="wanderlust"');
      expect(page).not.toContain("wanderlust.theme");
    }
  });

  test("fonts vendored and offered", () => {
    for (const page of Object.values(pages)) {
      expect(page).toContain("/fonts.css");
      expect(page).toContain('data-fonts="gohu,mononoki');
      expect(page).toContain('property="og:site_name"');
    }
    expect(fs.existsSync(path.join(
      ROOT, "public", "fonts", "gohufont-regular-14px-square.woff2")))
      .toBe(true);
  });

  test("static standalone shape", () => {
    const body = standalone(pages.days);
    expect(body).not.toContain("themes.casuconsulto.click/v1/selector.js");
    expect(body).not.toContain('href="/');
    expect(body).not.toContain('src="/');
    expect(body).not.toContain("/api/export/");
    expect(body).toContain('href="trips.html"');
  });

  test("patterns chart and headlines are styled and spaced", () => {
    const page = pages.patterns;
    expect(page).toContain('class="bar-label">07:00</span> ');
    expect(page).toContain('class="bar-track"><span class="bar"');
    expect(page).toMatch(/<strong>21<\/strong> <span>days recorded<\/span>/);
    const css = fs.readFileSync(path.join(ROOT, "public", "style.css"), "utf8");
    for (const selector of [".headlines", ".bar-row", ".bar-track", ".bar-value"])
      expect(css).toContain(selector);
  });

  test("no autocomplete off", () => {
    for (const page of Object.values(pages))
      expect(page).not.toContain('autocomplete="off"');
  });

  test("hour rows all open with tr (python missing-tr fix)", async () => {
    const { renderDay } = await import("../server/wanderlust/render.js");
    const { dayDetail } = await import("../server/wanderlust/queries.js");
    const page = renderDay(dayDetail(db, "2026-12-10"), true);
    const tbody = page.split("<tbody>")[1].split("</tbody>")[0];
    expect(tbody.match(/<tr>/g).length).toBe(24);
    expect(tbody.match(/<\/tr>/g).length).toBe(24);
  });
});
