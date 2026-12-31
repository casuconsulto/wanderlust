// export: everything out, in shapes other systems speak.
//
// - fhir: a Bundle of Observation resources (telemetry samples + walking
//   legs) with LOINC-ish codes where a standard code exists and a
//   wanderlust code system where it does not.
// - healthkit: quantity samples in HealthKit identifier form.
// - json: the project's own complete form; re-importing it into a fresh
//   store reproduces the data. this is the export-and-leave path.
//
// javascript (bun) port of export.py (oz 2026-12-31), behavior-parity.

import { F, pyJson, pyRound } from "./py.js";

// kind -> [healthkit identifier, loinc code or null, loinc display]
export const KIND_CODES = {
  steps: ["HKQuantityTypeIdentifierStepCount", "55423-8", "Number of steps"],
  distance_m: ["HKQuantityTypeIdentifierDistanceWalkingRunning", "55430-3",
               "Distance walked"],
  flights: ["HKQuantityTypeIdentifierFlightsClimbed", null, "Flights climbed"],
  walking_speed_mps: ["HKQuantityTypeIdentifierWalkingSpeed", "41950-7",
                      "Walking speed"],
  step_length_m: ["HKQuantityTypeIdentifierWalkingStepLength", null, "Step length"],
  asymmetry_pct: ["HKQuantityTypeIdentifierWalkingAsymmetryPercentage", null,
                  "Walking asymmetry"],
  double_support_pct: ["HKQuantityTypeIdentifierWalkingDoubleSupportPercentage",
                       null, "Walking double support"],
  active_energy_kcal: ["HKQuantityTypeIdentifierActiveEnergyBurned", "41981-2",
                       "Calories burned"],
  basal_energy_kcal: ["HKQuantityTypeIdentifierBasalEnergyBurned", null,
                      "Basal energy burned"],
  headphone_db: ["HKQuantityTypeIdentifierHeadphoneAudioExposure", null,
                 "Headphone audio exposure"],
};

const UCUM = { count: "{count}", m: "m", "m/s": "m/s", "%": "%",
               kcal: "kcal", dBASPL: "dB" };

function iso(ts) {
  return new Date(ts * 1000).toISOString().replace(/\.\d{3}Z$/, "Z");
}

export function exportJson(db) {
  const samples = db.query(
    "SELECT kind, start_ts, end_ts, value, unit, source FROM samples ORDER BY start_ts")
    .all();
  const segments = db.query(
    "SELECT kind, mode, start_ts, end_ts, distance_m, place_label" +
    " FROM segments ORDER BY start_ts").all();
  return {
    format: "wanderlust-export",
    version: 1,
    exported_at: iso(Math.trunc(Date.now() / 1000)),
    samples: samples.map((s) => ({
      kind: s.kind,
      start: iso(s.start_ts),
      end: iso(s.end_ts),
      value: F(s.value),
      unit: s.unit,
      source: s.source,
    })),
    segments: segments.map((g) => ({
      kind: g.kind,
      mode: g.mode || "place",
      start: iso(g.start_ts),
      end: iso(g.end_ts),
      distance_m: F(g.distance_m),
      place: g.place_label,
    })),
  };
}

export function exportHealthkit(db) {
  const samples = db.query(
    "SELECT kind, start_ts, end_ts, value, unit, source FROM samples ORDER BY start_ts")
    .all();
  return {
    format: "healthkit-shaped",
    version: 1,
    samples: samples.filter((s) => s.kind in KIND_CODES).map((s) => ({
      type: KIND_CODES[s.kind][0],
      startDate: iso(s.start_ts),
      endDate: iso(s.end_ts),
      value: F(s.value),
      unit: s.unit,
      source: s.source,
    })),
  };
}

export function exportFhir(db) {
  const entries = [];
  const samples = db.query(
    "SELECT id, kind, start_ts, end_ts, value, unit FROM samples ORDER BY start_ts")
    .all();
  for (const s of samples) {
    if (!(s.kind in KIND_CODES)) continue;
    const [, loinc, display] = KIND_CODES[s.kind];
    const coding = loinc
      ? [{ system: "http://loinc.org", code: loinc, display }]
      : [{ system: "https://wanderlust.casuconsulto.click/codes",
           code: s.kind, display }];
    entries.push({
      resource: {
        resourceType: "Observation",
        id: `sample-${s.id}`,
        status: "final",
        category: [
          { coding: [{ system: "http://terminology.hl7.org/CodeSystem/observation-category",
                       code: "activity", display: "Activity" }] },
        ],
        code: { coding, text: display },
        effectivePeriod: { start: iso(s.start_ts), end: iso(s.end_ts) },
        valueQuantity: {
          value: F(s.value),
          unit: s.unit,
          system: "http://unitsofmeasure.org",
          code: UCUM[s.unit] ?? s.unit,
        },
      },
    });
  }
  const legs = db.query(
    "SELECT * FROM legs WHERE mode = 'walk' ORDER BY start_ts").all();
  for (const leg of legs) {
    const components = [];
    if (leg.distance_m !== null)
      components.push({
        code: { text: "distance" },
        valueQuantity: { value: F(leg.distance_m), unit: "m",
                         system: "http://unitsofmeasure.org", code: "m" },
      });
    if (leg.raw_speed_mps !== null)
      components.push({
        code: { text: "raw speed" },
        valueQuantity: { value: F(pyRound(leg.raw_speed_mps, 3)), unit: "m/s",
                         system: "http://unitsofmeasure.org", code: "m/s" },
      });
    if (leg.moving_speed_mps !== null)
      components.push({
        code: { text: "moving speed (estimate)" },
        valueQuantity: { value: F(pyRound(leg.moving_speed_mps, 3)),
                         unit: "m/s",
                         system: "http://unitsofmeasure.org", code: "m/s" },
      });
    const evidence = JSON.parse(leg.evidence_json);
    entries.push({
      resource: {
        resourceType: "Observation",
        id: `leg-${leg.id}`,
        status: "final",
        category: [
          { coding: [{ system: "http://terminology.hl7.org/CodeSystem/observation-category",
                       code: "activity", display: "Activity" }] },
        ],
        code: {
          coding: [{ system: "https://wanderlust.casuconsulto.click/codes",
                     code: "walking-leg", display: "Walking leg" }],
          text: "Walking leg",
        },
        effectivePeriod: { start: iso(leg.start_ts), end: iso(leg.end_ts) },
        component: components,
        note: leg.conflict ? [{ text: leg.conflict }] : [],
        extension: [
          {
            url: "https://wanderlust.casuconsulto.click/evidence",
            valueString: pyJson(evidence),
          },
        ],
      },
    });
  }
  return { resourceType: "Bundle", type: "collection", entry: entries };
}
