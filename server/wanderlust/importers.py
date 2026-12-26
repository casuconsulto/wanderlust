"""import parsers: wanderlust json, google takeout semantic location
history, apple health export.xml. each returns {source, samples, segments}
with unix-second timestamps. parsers never guess: unknown shapes raise
ValueError with the reason, and the import surface shows it.
"""

import json
import re
from datetime import datetime

from .db import SAMPLE_KINDS

DEFAULT_UNITS = {
    "steps": "count",
    "distance_m": "m",
    "flights": "count",
    "walking_speed_mps": "m/s",
    "step_length_m": "m",
    "asymmetry_pct": "%",
    "double_support_pct": "%",
    "active_energy_kcal": "kcal",
    "basal_energy_kcal": "kcal",
    "headphone_db": "dBASPL",
}


def _ts(value):
    if isinstance(value, (int, float)):
        return int(value / 1000) if value > 1e12 else int(value)
    text = str(value).strip()
    if text.isdigit():
        return _ts(int(text))
    dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError(f"timestamp has no timezone: {value}")
    return int(dt.timestamp())


def parse_wanderlust_json(text):
    data = json.loads(text)
    samples = []
    for s in data.get("samples", []):
        if s["kind"] not in SAMPLE_KINDS:
            raise ValueError(f"unknown sample kind: {s['kind']}")
        samples.append(
            {
                "kind": s["kind"],
                "start_ts": _ts(s["start"]),
                "end_ts": _ts(s.get("end", s["start"])),
                "value": float(s["value"]),
                "unit": s.get("unit") or DEFAULT_UNITS[s["kind"]],
                "source": "wanderlust-json",
            }
        )
    segments = []
    for g in data.get("segments", []):
        is_place = g.get("mode") == "place" or g.get("kind") == "place"
        segments.append(
            {
                "kind": "place" if is_place else "activity",
                "mode": None if is_place else (g.get("mode") or "unknown"),
                "start_ts": _ts(g["start"]),
                "end_ts": _ts(g["end"]),
                "distance_m": None if g.get("distance_m") is None else float(g["distance_m"]),
                "place_label": g.get("place") or g.get("place_label"),
                "source": "wanderlust-json",
                "raw": g,
            }
        )
    if not samples and not segments:
        raise ValueError("no samples or segments in file")
    return {"source": "wanderlust-json", "samples": samples, "segments": segments}


TAKEOUT_MODES = {
    "WALKING": "walk",
    "RUNNING": "run",
    "CYCLING": "cycle",
    "IN_BUS": "bus",
    "IN_VEHICLE": "vehicle",
    "IN_CAR": "vehicle",
    "IN_TRAIN": "train",
    "IN_SUBWAY": "subway",
    "IN_TRAM": "tram",
    "FLYING": "flight",
    "SAILING": "boat",
    "STILL": "still",
    "UNKNOWN_ACTIVITY_TYPE": "unknown",
}


def parse_takeout_semantic(text):
    data = json.loads(text)
    objects = data.get("timelineObjects")
    if not isinstance(objects, list):
        raise ValueError("not a takeout semantic location history file: no timelineObjects")
    segments = []
    for obj in objects:
        if "activitySegment" in obj:
            a = obj["activitySegment"]
            d = a.get("duration", {})
            segments.append(
                {
                    "kind": "activity",
                    "mode": TAKEOUT_MODES.get(a.get("activityType"), "unknown"),
                    "start_ts": _ts(d.get("startTimestamp") or d.get("startTimestampMs")),
                    "end_ts": _ts(d.get("endTimestamp") or d.get("endTimestampMs")),
                    "distance_m": None if a.get("distance") is None else float(a["distance"]),
                    "place_label": None,
                    "source": "google-timeline",
                    "raw": {"activityType": a.get("activityType"),
                            "confidence": a.get("confidence")},
                }
            )
        elif "placeVisit" in obj:
            p = obj["placeVisit"]
            d = p.get("duration", {})
            loc = p.get("location", {})
            segments.append(
                {
                    "kind": "place",
                    "mode": None,
                    "start_ts": _ts(d.get("startTimestamp") or d.get("startTimestampMs")),
                    "end_ts": _ts(d.get("endTimestamp") or d.get("endTimestampMs")),
                    "distance_m": None,
                    "place_label": loc.get("name") or loc.get("address"),
                    "source": "google-timeline",
                    "raw": {"placeConfidence": p.get("placeConfidence")},
                }
            )
    if not segments:
        raise ValueError("no activity segments or place visits in file")
    return {"source": "google-timeline", "samples": [], "segments": segments}


# apple health quantity type -> (kind, unit, scale)
APPLE_TYPES = {
    "HKQuantityTypeIdentifierStepCount": ("steps", "count", 1),
    "HKQuantityTypeIdentifierDistanceWalkingRunning": ("distance_m", "m", 1),
    "HKQuantityTypeIdentifierFlightsClimbed": ("flights", "count", 1),
    "HKQuantityTypeIdentifierWalkingSpeed": ("walking_speed_mps", "m/s", 1),
    "HKQuantityTypeIdentifierWalkingStepLength": ("step_length_m", "m", 1),
    "HKQuantityTypeIdentifierWalkingAsymmetryPercentage": ("asymmetry_pct", "%", 100),
    "HKQuantityTypeIdentifierWalkingDoubleSupportPercentage": ("double_support_pct", "%", 100),
    "HKQuantityTypeIdentifierActiveEnergyBurned": ("active_energy_kcal", "kcal", 1),
    "HKQuantityTypeIdentifierBasalEnergyBurned": ("basal_energy_kcal", "kcal", 1),
    "HKQuantityTypeIdentifierHeadphoneAudioExposure": ("headphone_db", "dBASPL", 1),
}

_RECORD_RE = re.compile(r"<Record\b([^>]*?)/>")
_ATTR_RE = {name: re.compile(rf'{name}="([^"]*)"') for name in
            ("type", "unit", "startDate", "endDate", "value")}


def _apple_date(value):
    # "2026-12-01 08:00:00 -0600"
    dt = datetime.strptime(value, "%Y-%m-%d %H:%M:%S %z")
    return int(dt.timestamp())


def parse_apple_health_xml(text):
    samples = []
    for match in _RECORD_RE.finditer(text):
        attrs = match.group(1)

        def attr(name):
            m = _ATTR_RE[name].search(attrs)
            return m.group(1) if m else None

        mapped = APPLE_TYPES.get(attr("type"))
        if not mapped:
            continue
        kind, unit, scale = mapped
        value = float(attr("value")) * scale
        raw_unit = attr("unit")
        if kind == "distance_m" and raw_unit == "km":
            value *= 1000
        elif kind == "distance_m" and raw_unit == "mi":
            value *= 1609.344
        elif kind == "step_length_m" and raw_unit == "cm":
            value /= 100
        samples.append(
            {
                "kind": kind,
                "start_ts": _apple_date(attr("startDate")),
                "end_ts": _apple_date(attr("endDate")),
                "value": value,
                "unit": unit,
                "source": "apple-health",
            }
        )
    if not samples:
        raise ValueError("no walking telemetry records found in apple health export")
    return {"source": "apple-health", "samples": samples, "segments": []}


def parse_import(filename, text):
    """dispatch by filename + content sniffing."""
    if filename.lower().endswith(".xml") or text.lstrip().startswith("<"):
        return parse_apple_health_xml(text)
    if "timelineObjects" in text[:4096]:
        return parse_takeout_semantic(text)
    return parse_wanderlust_json(text)
