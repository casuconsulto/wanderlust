// timeline ingest tests, javascript (bun) port of test_importers.py
// (oz 2026-12-31): device Timeline.json (android + ios shapes), legacy
// takeout semantic monthly files, takeout zips, dedupe, coordinate
// stripping. all fixtures synthetic; coordinates are 0,0.
import { describe, expect, test } from "bun:test";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import zlib from "node:zlib";
import { counts, importBatch, openDb } from "../server/wanderlust/db.js";
import {
  dedupeBatches, parseImport, parseImportBytes,
} from "../server/wanderlust/importers.js";
import { pyJson } from "../server/wanderlust/py.js";
import { importFiles } from "../server/wanderlust/cli.js";

const ROOT = path.join(import.meta.dirname, "..");
const COORDINATE_MARKERS = ["latLng", "LatLng", "placeLocation", "placeId",
  "placeID", "geo:", "latitudeE7", "longitudeE7", "timelinePath",
  "rawSignals", "synthetic-place-id", "°"];

const fixture = (name) =>
  fs.readFileSync(path.join(ROOT, "fixtures", name), "utf8");

// minimal zip writer (deflate) for takeout fixtures
const CRC_TABLE = Array.from({ length: 256 }, (_, n) => {
  let c = n;
  for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
  return c >>> 0;
});
function crc32(buf) {
  let c = 0xffffffff;
  for (const b of buf) c = CRC_TABLE[(c ^ b) & 0xff] ^ (c >>> 8);
  return (c ^ 0xffffffff) >>> 0;
}
function makeZip(members, { externalAttr = 0 } = {}) {
  const locals = [], centrals = [];
  let offset = 0;
  for (const [name, text] of Object.entries(members)) {
    const nameBuf = Buffer.from(name);
    const data = Buffer.from(text);
    const compressed = zlib.deflateRawSync(data);
    const crc = crc32(data);
    const local = Buffer.alloc(30);
    local.writeUInt32LE(0x04034b50, 0);
    local.writeUInt16LE(20, 4);
    local.writeUInt16LE(8, 8);
    local.writeUInt32LE(crc, 14);
    local.writeUInt32LE(compressed.length, 18);
    local.writeUInt32LE(data.length, 22);
    local.writeUInt16LE(nameBuf.length, 26);
    locals.push(local, nameBuf, compressed);
    const central = Buffer.alloc(46);
    central.writeUInt32LE(0x02014b50, 0);
    central.writeUInt16LE(20, 4);
    central.writeUInt16LE(20, 6);
    central.writeUInt16LE(8, 10);
    central.writeUInt32LE(crc, 16);
    central.writeUInt32LE(compressed.length, 20);
    central.writeUInt32LE(data.length, 24);
    central.writeUInt16LE(nameBuf.length, 28);
    central.writeUInt32LE(externalAttr, 38);
    central.writeUInt32LE(offset, 42);
    centrals.push(central, nameBuf);
    offset += 30 + nameBuf.length + compressed.length;
  }
  const centralSize = centrals.reduce((a, b) => a + b.length, 0);
  const eocd = Buffer.alloc(22);
  eocd.writeUInt32LE(0x06054b50, 0);
  const count = Object.keys(members).length;
  eocd.writeUInt16LE(count, 8);
  eocd.writeUInt16LE(count, 10);
  eocd.writeUInt32LE(centralSize, 12);
  eocd.writeUInt32LE(offset, 16);
  return Buffer.concat([...locals, ...centrals, eocd]);
}

const LEGACY_MONTH = JSON.stringify({ timelineObjects: [
  { activitySegment: {
      duration: { startTimestamp: "2026-12-02T13:10:00Z",
                  endTimestamp: "2026-12-02T13:22:00Z" },
      startLocation: { latitudeE7: 0, longitudeE7: 0 },
      endLocation: { latitudeE7: 0, longitudeE7: 0 },
      distance: 900, activityType: "WALKING" } },
  { placeVisit: {
      duration: { startTimestamp: "2026-12-02T13:55:00Z",
                  endTimestamp: "2026-12-02T18:00:00Z" },
      location: { latitudeE7: 0, longitudeE7: 0,
                  placeId: "synthetic-place-id", name: "library" },
      placeConfidence: "HIGH_CONFIDENCE" } },
] });

const DEVICE_OVERLAP = JSON.stringify({ semanticSegments: [
  { startTime: "2026-12-02T07:10:00.000-06:00",
    endTime: "2026-12-02T07:22:00.000-06:00",
    activity: { start: { latLng: "0.0000000°, 0.0000000°" },
                end: { latLng: "0.0000000°, 0.0000000°" },
                distanceMeters: 900.4,
                topCandidate: { type: "WALKING", probability: 0.92 } } },
  { startTime: "2026-12-02T07:55:00.000-06:00",
    endTime: "2026-12-02T12:00:00.000-06:00",
    visit: { hierarchyLevel: 0, probability: 0.95,
             topCandidate: { placeId: "synthetic-place-id",
                             semanticType: "UNKNOWN", probability: 0.9,
                             placeLocation: { latLng: "0.0000000°, 0.0000000°" } } } },
  { startTime: "2026-12-02T18:00:00.000-06:00",
    endTime: "2026-12-02T18:30:00.000-06:00",
    activity: { distanceMeters: 2100,
                topCandidate: { type: "WALKING", probability: 0.9 } } },
], rawSignals: [], userLocationProfile: { frequentPlaces: [] } });

describe("device timeline", () => {
  test("android activity visit and path skip", () => {
    const parsed = parseImport("Timeline.json",
                               fixture("timeline-device-android.json"));
    expect(parsed.source).toBe("google-timeline");
    expect(parsed.segments.map((s) => s.mode)).toEqual(["walk", "bus", null]);
    expect(Number(parsed.segments[0].distance_m)).toBe(900.0);
    expect(parsed.segments[2].kind).toBe("place");
    expect(parsed.segments[2].place_label).toBeNull();
    expect(parsed.skipped).toEqual({ timelinePath: 1 });
  });

  test("ios bare array string numbers", () => {
    const parsed = parseImport("location-history.json",
                               fixture("timeline-device-ios.json"));
    const [place, activity] = parsed.segments;
    expect(place.place_label).toBe("home");
    expect(place.raw.semanticType).toBe("HOME");
    expect(place.raw.hierarchyLevel).toBe(0);
    expect(activity.mode).toBe("vehicle");
    expect(Number(activity.distance_m)).toBe(2140.0);
    expect(parsed.skipped).toEqual({ timelinePath: 1 });
  });

  test("coordinates never reach segments or db", () => {
    const db = openDb(":memory:");
    for (const name of ["timeline-device-android.json",
                        "timeline-device-ios.json", "takeout-semantic.json"]) {
      const text = fixture(name);
      const parsed = parseImport(name, text);
      const blob = pyJson(parsed.segments);
      for (const marker of COORDINATE_MARKERS)
        expect(blob).not.toContain(marker);
      importBatch(db, parsed.source, name, text,
                  { samples: parsed.samples, segments: parsed.segments });
    }
    const rawJson = db.query("SELECT raw_json FROM segments").all()
      .map((r) => r.raw_json || "").join(" ");
    for (const marker of COORDINATE_MARKERS)
      expect(rawJson).not.toContain(marker);
  });

  test("unknown shapes raise named errors", () => {
    const cases = [
      ["nope.json", JSON.stringify({ hello: 1 }), "unknown import shape"],
      ["Records.json", JSON.stringify({ locations: [] }), "Records.json shape"],
      ["Timeline.json", JSON.stringify({ semanticSegments: {} }),
       "no semanticSegments list"],
      ["location-history.json", JSON.stringify([{ a: 1 }]),
       "not an ios location-history"],
      ["Timeline.json", JSON.stringify({ semanticSegments: [
        { startTime: "2026-12-02T07:00:00Z",
          endTime: "2026-12-02T09:00:00Z",
          timelinePath: [{ point: "0.0000000°, 0.0000000°",
                           time: "2026-12-02T07:15:00Z" }] }] }),
       "no activity or visit segments"],
      ["broken.json", "{not json", "not valid json"],
    ];
    for (const [name, text, message] of cases)
      expect(() => parseImport(name, text)).toThrow(message);
  });

  test("zip text api directs to bytes", () => {
    expect(() => parseImport("takeout.zip", "PK...."))
      .toThrow("parse_import_bytes");
  });
});

describe("legacy semantic", () => {
  test("fixture regression", () => {
    const parsed = parseImport("2026_DECEMBER.json",
                               fixture("takeout-semantic.json"));
    expect(parsed.segments.map((s) => s.mode))
      .toEqual(["walk", "bus", "walk", null]);
    expect(parsed.segments.at(-1).place_label).toBe("library");
  });

  test("distance fallback fields", () => {
    const text = JSON.stringify({ timelineObjects: [
      { activitySegment: {
          duration: { startTimestamp: "2026-12-02T13:10:00Z",
                      endTimestamp: "2026-12-02T13:22:00Z" },
          activityType: "IN_PASSENGER_VEHICLE",
          waypointPath: { distanceMeters: 1234.6,
                          waypoints: [{ latE7: 0, lngE7: 0 }] } } },
    ] });
    const parsed = parseImport("2026_DECEMBER.json", text);
    expect(parsed.segments[0].mode).toBe("vehicle");
    expect(Number(parsed.segments[0].distance_m)).toBe(1235.0);
  });
});

describe("takeout zip", () => {
  test("nested semantic and timeline dedupe across members", () => {
    const zip = makeZip({
      "Takeout/Location History (Timeline)/Semantic Location History/2026/2026_DECEMBER.json": LEGACY_MONTH,
      "Takeout/Location History (Timeline)/Timeline.json": DEVICE_OVERLAP,
      "Takeout/Location History (Timeline)/Records.json": JSON.stringify({ locations: [] }),
    });
    const batches = parseImportBytes("takeout.zip", zip);
    expect(batches.length).toBe(2);
    const total = batches.reduce((a, b) => a + b.segments.length, 0);
    // walk + visit overlap collapse; evening walk survives: 3 unique
    expect(total).toBe(3);
    const labels = batches.flatMap((b) => b.segments.map((s) => s.place_label));
    expect(labels).toContain("library");
    expect(batches[0].skipped_members.length).toBe(1);
  });

  test("zip reimport and overlap do not duplicate", () => {
    const db = openDb(":memory:");
    const zip = makeZip({
      "Semantic Location History/2026/2026_DECEMBER.json": LEGACY_MONTH,
    });
    for (let i = 0; i < 2; i++)
      for (const batch of parseImportBytes("takeout.zip", zip))
        importBatch(db, batch.source, batch.filename, batch.content,
                    { samples: batch.samples, segments: batch.segments });
    expect(counts(db).segments).toBe(2);
  });

  test("traversal and absolute members refused", () => {
    for (const name of ["../Timeline.json", "/Timeline.json",
                        "a/../../Timeline.json"]) {
      const zip = makeZip({ [name]: DEVICE_OVERLAP });
      expect(() => parseImportBytes("takeout.zip", zip))
        .toThrow("unsafe path");
    }
  });

  test("zip without segments names what it found", () => {
    const zip = makeZip({
      "Takeout/Location History (Timeline)/Records.json": "{}",
      "Takeout/Location History (Timeline)/Settings.json": "{}",
    });
    expect(() => parseImportBytes("takeout.zip", zip))
      .toThrow("no timeline segments in zip");
  });

  test("empty month member skipped not fatal", () => {
    const zip = makeZip({
      "Semantic Location History/2026/2026_NOVEMBER.json":
        JSON.stringify({ timelineObjects: [] }),
      "Semantic Location History/2026/2026_DECEMBER.json": LEGACY_MONTH,
    });
    const batches = parseImportBytes("takeout.zip", zip);
    expect(batches.length).toBe(1);
    expect(batches[0].skipped_members.length).toBe(1);
  });

  test("bad zip and plain file bytes", () => {
    expect(() => parseImportBytes("takeout.zip", Buffer.from("not a zip")))
      .toThrow("not a readable zip");
    const batches = parseImportBytes("wanderlust.json",
                                     Buffer.from(fixture("wanderlust.json")));
    expect(batches.length).toBe(1);
    expect(batches[0].member).toBeNull();
  });

  test("dedupe batches keeps richer copy", () => {
    const a = parseImport("2026_DECEMBER.json", LEGACY_MONTH);
    const b = parseImport("Timeline.json", DEVICE_OVERLAP);
    const removed = dedupeBatches([a, b]);
    expect(removed).toBe(2);
    expect(b.segments.length).toBe(1);
  });
});

describe("cli import", () => {
  test("bad file reports error and others still import", () => {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), "wanderlust-test-"));
    const good = path.join(dir, "good.json");
    const bad = path.join(dir, "bad.json");
    fs.writeFileSync(good, fixture("wanderlust.json"));
    fs.writeFileSync(bad, "{broken");
    const db = openDb(":memory:");
    const lines = [], errors = [];
    const failures = importFiles(db, [bad, good],
      (...a) => lines.push(a.join(" ")),
      (...a) => errors.push(a.join(" ")));
    expect(failures).toBe(1);
    expect(errors[0]).toContain("error:");
    expect(lines.length).toBe(1);
    expect(counts(db).samples).toBe(1);
  });
});
