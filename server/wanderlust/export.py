"""export: everything out, in shapes other systems speak.

- fhir: a Bundle of Observation resources (telemetry samples + walking
  legs) with LOINC-ish codes where a standard code exists and a
  wanderlust code system where it does not.
- healthkit: quantity samples in HealthKit identifier form.
- json: the project's own complete form; re-importing it into a fresh
  store reproduces the data. this is the export-and-leave path.
"""

import json
from datetime import datetime, timezone

# kind -> (healthkit identifier, loinc code or None, loinc display)
KIND_CODES = {
    "steps": ("HKQuantityTypeIdentifierStepCount", "55423-8", "Number of steps"),
    "distance_m": ("HKQuantityTypeIdentifierDistanceWalkingRunning", "55430-3",
                   "Distance walked"),
    "flights": ("HKQuantityTypeIdentifierFlightsClimbed", None, "Flights climbed"),
    "walking_speed_mps": ("HKQuantityTypeIdentifierWalkingSpeed", "41950-7",
                          "Walking speed"),
    "step_length_m": ("HKQuantityTypeIdentifierWalkingStepLength", None, "Step length"),
    "asymmetry_pct": ("HKQuantityTypeIdentifierWalkingAsymmetryPercentage", None,
                      "Walking asymmetry"),
    "double_support_pct": ("HKQuantityTypeIdentifierWalkingDoubleSupportPercentage",
                           None, "Walking double support"),
    "active_energy_kcal": ("HKQuantityTypeIdentifierActiveEnergyBurned", "41981-2",
                           "Calories burned"),
    "basal_energy_kcal": ("HKQuantityTypeIdentifierBasalEnergyBurned", None,
                          "Basal energy burned"),
    "headphone_db": ("HKQuantityTypeIdentifierHeadphoneAudioExposure", None,
                     "Headphone audio exposure"),
}

UCUM = {"count": "{count}", "m": "m", "m/s": "m/s", "%": "%",
        "kcal": "kcal", "dBASPL": "dB"}


def _iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat().replace("+00:00", "Z")


def export_json(db):
    samples = db.execute(
        "SELECT kind, start_ts, end_ts, value, unit, source FROM samples ORDER BY start_ts"
    ).fetchall()
    segments = db.execute(
        "SELECT kind, mode, start_ts, end_ts, distance_m, place_label"
        " FROM segments ORDER BY start_ts"
    ).fetchall()
    return {
        "format": "wanderlust-export",
        "version": 1,
        "exported_at": _iso(int(datetime.now(timezone.utc).timestamp())),
        "samples": [
            {
                "kind": s["kind"],
                "start": _iso(s["start_ts"]),
                "end": _iso(s["end_ts"]),
                "value": s["value"],
                "unit": s["unit"],
                "source": s["source"],
            }
            for s in samples
        ],
        "segments": [
            {
                "kind": g["kind"],
                "mode": g["mode"] or "place",
                "start": _iso(g["start_ts"]),
                "end": _iso(g["end_ts"]),
                "distance_m": g["distance_m"],
                "place": g["place_label"],
            }
            for g in segments
        ],
    }


def export_healthkit(db):
    samples = db.execute(
        "SELECT kind, start_ts, end_ts, value, unit, source FROM samples ORDER BY start_ts"
    ).fetchall()
    return {
        "format": "healthkit-shaped",
        "version": 1,
        "samples": [
            {
                "type": KIND_CODES[s["kind"]][0],
                "startDate": _iso(s["start_ts"]),
                "endDate": _iso(s["end_ts"]),
                "value": s["value"],
                "unit": s["unit"],
                "source": s["source"],
            }
            for s in samples
            if s["kind"] in KIND_CODES
        ],
    }


def export_fhir(db):
    entries = []
    samples = db.execute(
        "SELECT id, kind, start_ts, end_ts, value, unit FROM samples ORDER BY start_ts"
    ).fetchall()
    for s in samples:
        if s["kind"] not in KIND_CODES:
            continue
        _, loinc, display = KIND_CODES[s["kind"]]
        coding = (
            [{"system": "http://loinc.org", "code": loinc, "display": display}]
            if loinc
            else [{"system": "https://wanderlust.casuconsulto.click/codes",
                   "code": s["kind"], "display": display}]
        )
        entries.append(
            {
                "resource": {
                    "resourceType": "Observation",
                    "id": f"sample-{s['id']}",
                    "status": "final",
                    "category": [
                        {"coding": [{"system": "http://terminology.hl7.org/CodeSystem/observation-category",
                                     "code": "activity", "display": "Activity"}]}
                    ],
                    "code": {"coding": coding, "text": display},
                    "effectivePeriod": {"start": _iso(s["start_ts"]), "end": _iso(s["end_ts"])},
                    "valueQuantity": {
                        "value": s["value"],
                        "unit": s["unit"],
                        "system": "http://unitsofmeasure.org",
                        "code": UCUM.get(s["unit"], s["unit"]),
                    },
                }
            }
        )
    legs = db.execute(
        "SELECT * FROM legs WHERE mode = 'walk' ORDER BY start_ts"
    ).fetchall()
    for leg in legs:
        components = []
        if leg["distance_m"] is not None:
            components.append(
                {
                    "code": {"text": "distance"},
                    "valueQuantity": {"value": leg["distance_m"], "unit": "m",
                                      "system": "http://unitsofmeasure.org", "code": "m"},
                }
            )
        if leg["raw_speed_mps"] is not None:
            components.append(
                {
                    "code": {"text": "raw speed"},
                    "valueQuantity": {"value": round(leg["raw_speed_mps"], 3), "unit": "m/s",
                                      "system": "http://unitsofmeasure.org", "code": "m/s"},
                }
            )
        if leg["moving_speed_mps"] is not None:
            components.append(
                {
                    "code": {"text": "moving speed (estimate)"},
                    "valueQuantity": {"value": round(leg["moving_speed_mps"], 3),
                                      "unit": "m/s",
                                      "system": "http://unitsofmeasure.org", "code": "m/s"},
                }
            )
        evidence = json.loads(leg["evidence_json"])
        entries.append(
            {
                "resource": {
                    "resourceType": "Observation",
                    "id": f"leg-{leg['id']}",
                    "status": "final",
                    "category": [
                        {"coding": [{"system": "http://terminology.hl7.org/CodeSystem/observation-category",
                                     "code": "activity", "display": "Activity"}]}
                    ],
                    "code": {
                        "coding": [{"system": "https://wanderlust.casuconsulto.click/codes",
                                    "code": "walking-leg", "display": "Walking leg"}],
                        "text": "Walking leg",
                    },
                    "effectivePeriod": {"start": _iso(leg["start_ts"]),
                                        "end": _iso(leg["end_ts"])},
                    "component": components,
                    "note": [{"text": leg["conflict"]}] if leg["conflict"] else [],
                    "extension": [
                        {
                            "url": "https://wanderlust.casuconsulto.click/evidence",
                            "valueString": json.dumps(evidence),
                        }
                    ],
                }
            }
        )
    return {"resourceType": "Bundle", "type": "collection", "entry": entries}
