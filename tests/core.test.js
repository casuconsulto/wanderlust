// core tests, javascript (bun) port of test_core.py + granular
// bucket/day-detail contracts (oz 2026-12-31 python->js port).
import { describe, expect, test } from "bun:test";
import { counts, importBatch, openDb } from "../server/wanderlust/db.js";
import { seedDemo } from "../server/wanderlust/demo.js";
import {
  exportFhir, exportHealthkit, exportJson,
} from "../server/wanderlust/export.js";
import { parseImport } from "../server/wanderlust/importers.js";
import { detectConflict, rebuildLegs } from "../server/wanderlust/legs.js";
import { pyJson } from "../server/wanderlust/py.js";
import { dayDetail, days, journeys, patterns } from "../server/wanderlust/queries.js";

const TAKEOUT = JSON.stringify({
  timelineObjects: [
    { activitySegment: {
        duration: { startTimestamp: "2026-12-01T07:10:00Z",
                    endTimestamp: "2026-12-01T07:22:00Z" },
        distance: 900, activityType: "WALKING" } },
    { activitySegment: {
        duration: { startTimestamp: "2026-12-01T07:25:00Z",
                    endTimestamp: "2026-12-01T07:45:00Z" },
        distance: 8200, activityType: "IN_BUS" } },
    { activitySegment: {
        duration: { startTimestamp: "2026-12-01T07:47:00Z",
                    endTimestamp: "2026-12-01T07:55:00Z" },
        distance: 560, activityType: "WALKING" } },
    { placeVisit: {
        duration: { startTimestamp: "2026-12-01T07:55:00Z",
                    endTimestamp: "2026-12-01T12:00:00Z" },
        location: { name: "library" } } },
    { activitySegment: {
        duration: { startTimestamp: "2026-12-01T18:00:00Z",
                    endTimestamp: "2026-12-01T18:30:00Z" },
        distance: 2100, activityType: "WALKING" } },
  ],
});

const APPLE_XML = `<?xml version="1.0" encoding="UTF-8"?>
<HealthData>
 <Record type="HKQuantityTypeIdentifierStepCount" unit="count" startDate="2026-12-01 07:10:00 +0000" endDate="2026-12-01 07:15:00 +0000" value="540"/>
 <Record type="HKQuantityTypeIdentifierStepCount" unit="count" startDate="2026-12-01 07:15:00 +0000" endDate="2026-12-01 07:20:00 +0000" value="560"/>
 <Record type="HKQuantityTypeIdentifierStepCount" unit="count" startDate="2026-12-01 07:20:00 +0000" endDate="2026-12-01 07:22:00 +0000" value="210"/>
 <Record type="HKQuantityTypeIdentifierWalkingSpeed" unit="m/s" startDate="2026-12-01 07:10:00 +0000" endDate="2026-12-01 07:14:00 +0000" value="1.2"/>
 <Record type="HKQuantityTypeIdentifierWalkingSpeed" unit="m/s" startDate="2026-12-01 07:14:00 +0000" endDate="2026-12-01 07:18:00 +0000" value="1.35"/>
 <Record type="HKQuantityTypeIdentifierWalkingSpeed" unit="m/s" startDate="2026-12-01 07:18:00 +0000" endDate="2026-12-01 07:22:00 +0000" value="1.1"/>
 <Record type="HKQuantityTypeIdentifierHeartRate" unit="count/min" startDate="2026-12-01 07:10:00 +0000" endDate="2026-12-01 07:11:00 +0000" value="88"/>
</HealthData>
`;

describe("import", () => {
  test("takeout and apple join into legs", () => {
    const db = openDb(":memory:");
    for (const [name, text] of [["timeline.json", TAKEOUT],
                                ["export.xml", APPLE_XML]]) {
      const parsed = parseImport(name, text);
      importBatch(db, parsed.source, name, text,
                  { samples: parsed.samples, segments: parsed.segments });
    }
    expect(rebuildLegs(db)).toEqual({ journeys: 2, legs: 4 });
    const morning = journeys(db).find((j) => j.leg_count === 3);
    expect(morning.legs.map((l) => l.mode)).toEqual(["walk", "bus", "walk"]);
    const first = morning.legs[0];
    expect(first.duration_s).toBe(720);
    expect(Number(first.raw_speed_mps)).toBeCloseTo(1.25, 2);
    expect(first.moving_speed_mps).not.toBeNull();
    expect(first.moving_basis).toContain("estimate");
    expect(first.evidence.cadence_spm).toBeGreaterThan(90);
    expect(first.conflict).toBeNull();
  });

  test("import is idempotent", () => {
    const db = openDb(":memory:");
    const parsed = parseImport("timeline.json", TAKEOUT);
    const first = importBatch(db, parsed.source, "timeline.json", TAKEOUT,
      { samples: parsed.samples, segments: parsed.segments });
    const second = importBatch(db, parsed.source, "timeline.json", TAKEOUT,
      { samples: parsed.samples, segments: parsed.segments });
    expect(first.duplicate).toBe(false);
    expect(second.duplicate).toBe(true);
    expect(counts(db).segments).toBe(5);
  });

  test("unknown shape raises", () => {
    expect(() => parseImport("nope.json", JSON.stringify({ hello: 1 })))
      .toThrow();
  });
});

describe("conflict", () => {
  test("walk mode vehicle speed", () => {
    expect(detectConflict("walk", 6.4, null)).toContain("vehicle");
  });
  test("bus mode walking cadence", () => {
    expect(detectConflict("bus", 7.0, 105)).toContain("walking");
  });
  test("agreement is quiet", () => {
    expect(detectConflict("walk", 1.25, 108)).toBeNull();
    expect(detectConflict("bus", 7.0, 4)).toBeNull();
  });
});

describe("demo and export", () => {
  test("demo has days trips patterns and one conflict", () => {
    const db = openDb(":memory:");
    seedDemo(db);
    // exact python-seed parity (random.Random(343) replicated)
    expect(counts(db)).toEqual({
      import_batches: 1, samples: 659, segments: 111, legs: 71, journeys: 41,
    });
    expect(days(db).length).toBe(21);
    expect(journeys(db).length).toBeGreaterThan(20);
    const p = patterns(db);
    expect(p.legs_total).toBeGreaterThan(60);
    expect(p.conflicts).toBe(1);
    expect(p.walk_speed_mps.median).not.toBeNull();
  });

  test("demo seed is idempotent", () => {
    const db = openDb(":memory:");
    seedDemo(db);
    const before = counts(db);
    seedDemo(db);
    expect(counts(db)).toEqual(before);
  });

  test("exports re-import into a fresh store", () => {
    const db = openDb(":memory:");
    seedDemo(db);
    const bundle = exportFhir(db);
    expect(bundle.resourceType).toBe("Bundle");
    const kinds = new Set(bundle.entry.map((e) => e.resource.code.text));
    expect(kinds.has("Walking leg")).toBe(true);
    expect(kinds.has("Number of steps")).toBe(true);
    const hk = exportHealthkit(db);
    expect(hk.samples.every(
      (s) => s.type.startsWith("HKQuantityTypeIdentifier"))).toBe(true);
    const full = exportJson(db);
    expect(full.format).toBe("wanderlust-export");
    const fresh = openDb(":memory:");
    const text = pyJson(full);
    const parsed = parseImport("wanderlust-export.json", text);
    importBatch(fresh, parsed.source, "wanderlust-export.json", text,
                { samples: parsed.samples, segments: parsed.segments });
    expect(counts(fresh).samples).toBe(counts(db).samples);
    expect(counts(fresh).segments).toBe(counts(db).segments);
  });
});

describe("granular", () => {
  const sample = (kind, start, end, value, source = "apple-health") =>
    ({ kind, start, end, value, unit: "count", source });
  const importSamples = (db, samples, name = "sync.json") => {
    const text = JSON.stringify({ samples, segments: [] });
    const parsed = parseImport(name, text);
    return importBatch(db, parsed.source, name, text,
                       { samples: parsed.samples, segments: [] });
  };

  test("corrected bucket upserts not double counts", () => {
    process.env.WANDERLUST_TZ = "America/Chicago";
    const db = openDb(":memory:");
    importSamples(db, [sample("steps", "2026-12-20T07:00:00-06:00",
                              "2026-12-20T08:00:00-06:00", 100)], "a.json");
    const result = importSamples(db,
      [sample("steps", "2026-12-20T07:00:00-06:00",
              "2026-12-20T08:00:00-06:00", 140)], "b.json");
    expect(result.inserted).toBe(1);
    expect(counts(db).samples).toBe(1);
    expect(Number(days(db)[0].steps)).toBe(140);
  });

  test("source preserved through export reimport", () => {
    const db = openDb(":memory:");
    importSamples(db, [sample("steps", "2026-12-20T07:00:00-06:00",
                              "2026-12-20T08:00:00-06:00", 100)]);
    const exported = exportJson(db);
    expect(exported.samples[0].source).toBe("apple-health");
    const db2 = openDb(":memory:");
    const text = pyJson(exported);
    const parsed = parseImport("export.json", text);
    importBatch(db2, parsed.source, "export.json", text,
                { samples: parsed.samples, segments: parsed.segments });
    expect(exportJson(db2).samples[0].source).toBe("apple-health");
  });

  test("hours are hour grain", () => {
    process.env.WANDERLUST_TZ = "America/Chicago";
    const db = openDb(":memory:");
    importSamples(db, [
      sample("steps", "2026-12-20T07:00:00-06:00",
             "2026-12-20T08:00:00-06:00", 300),
      sample("steps", "2026-12-20T08:00:00-06:00",
             "2026-12-20T09:00:00-06:00", 500),
      sample("steps", "2026-12-20T00:00:00-06:00",
             "2026-12-21T00:00:00-06:00", 9999),
    ]);
    const segText = JSON.stringify({ samples: [], segments: [
      { mode: "walk", start: "2026-12-20T07:10:00-06:00",
        end: "2026-12-20T07:22:00-06:00", distance_m: 900 }] });
    const parsed = parseImport("segs.json", segText);
    importBatch(db, parsed.source, "segs.json", segText,
                { segments: parsed.segments });
    rebuildLegs(db);
    const detail = dayDetail(db, "2026-12-20");
    expect(detail.hours.length).toBe(24);
    expect(Number(detail.hours[7].steps)).toBe(300);
    expect(Number(detail.hours[8].steps)).toBe(500);
    expect("steps" in detail.hours[0]).toBe(false);
    expect(detail.legs.length).toBe(1);
    expect(detail.legs[0].mode).toBe("walk");
    delete process.env.WANDERLUST_TZ;
  });
});
