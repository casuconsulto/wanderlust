"""import parsers: wanderlust json, google timeline (legacy takeout semantic
monthly files, modern on-device Timeline.json / iOS location-history.json,
and takeout .zip archives holding either), apple health export.xml. each
returns {source, samples, segments} with unix-second timestamps. parsers
never guess: unknown shapes raise ValueError naming the shape, and the
import surface shows it.

coordinates are never carried into a segment: activity/visit payloads are
reduced to mode/distance/label plus minimal non-coordinate raw metadata, so
nothing coordinate-shaped can land in segments.raw_json. timelinePath
breadcrumbs and rawSignals positions are dropped outright (they retrace the
activity segments; counting both would double every distance).
"""

import io
import json
import re
import zipfile
from datetime import datetime

from .db import SAMPLE_KINDS


class EmptyImportError(ValueError):
    """recognised shape, but it carries no segments/samples. inside a zip
    this skips the member (an empty month) instead of failing the archive."""

# size caps for parse_import_bytes / zip members. a device Timeline.json is
# routinely tens of mb and can reach a few hundred; caps sit above that and
# exist to refuse zip bombs / wrong-file accidents, not real exports.
MAX_IMPORT_BYTES = 256 * 1024 * 1024        # one non-zip file
MAX_ZIP_BYTES = 512 * 1024 * 1024           # the .zip itself
MAX_ZIP_MEMBER_BYTES = 256 * 1024 * 1024    # one member, uncompressed
MAX_ZIP_TOTAL_BYTES = 512 * 1024 * 1024     # relevant members, uncompressed
MAX_ZIP_MEMBERS = 10000                     # entries in the archive
MAX_ZIP_RELEVANT_MEMBERS = 2048             # timeline members we will parse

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
    if value is None:
        raise ValueError("missing timestamp")
    if isinstance(value, (int, float)):
        return int(value / 1000) if value > 1e12 else int(value)
    text = str(value).strip()
    if text.isdigit():
        return _ts(int(text))
    dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError(f"timestamp has no timezone: {value}")
    return int(dt.timestamp())


def _num(value):
    """float-or-None, coercing the iOS export's string numbers."""
    if value is None:
        return None
    return float(value)


def _distance_m(value):
    """distance in whole metres. legacy semantic files carry ints, device
    exports carry floats for the same trip; rounding both to whole metres
    is what lets the db dedupe key recognise an overlapping segment."""
    metres = _num(value)
    return None if metres is None else float(round(metres))


_COORDINATE_KEYS = {
    "lat", "lng", "lon", "latitude", "longitude", "latlng", "lat_lng",
    "latitudee7", "longitudee7", "late7", "lnge7", "centerlate7",
    "centerlnge7", "point", "points", "waypoints", "placeid", "place_id",
    "placelocation", "startlocation", "endlocation", "waypointpath",
    "simplifiedrawpath", "transitpath", "timelinepath", "rawsignals",
    "position", "location", "geo",
}


def _strip_coordinates(value):
    """recursively drop coordinate-shaped keys from a raw payload."""
    if isinstance(value, dict):
        return {k: _strip_coordinates(v) for k, v in value.items()
                if k.lower().replace("-", "_") not in _COORDINATE_KEYS}
    if isinstance(value, list):
        return [_strip_coordinates(v) for v in value]
    return value


def parse_wanderlust_json(text):
    return _wanderlust_from_data(json.loads(text))


def _wanderlust_from_data(data):
    if not isinstance(data, dict):
        raise ValueError("unknown import shape: expected a wanderlust json object")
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
                "source": s.get("source") if s.get("source") in (
                    "apple-health", "google-timeline", "wanderlust-json",
                    "synthetic-demo") else "wanderlust-json",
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
                "raw": _strip_coordinates(g),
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
    "IN_PASSENGER_VEHICLE": "vehicle",
    "IN_TRAIN": "train",
    "IN_SUBWAY": "subway",
    "IN_TRAM": "tram",
    "IN_FERRY": "boat",
    "FLYING": "flight",
    "SAILING": "boat",
    "SKIING": "ski",
    "STILL": "still",
    "UNKNOWN": "unknown",
    "UNKNOWN_ACTIVITY_TYPE": "unknown",
}


def _mode(activity_type):
    if not activity_type:
        return "unknown"
    return TAKEOUT_MODES.get(str(activity_type).strip().upper(), "unknown")


def parse_takeout_semantic(text):
    """legacy takeout semantic location history: {timelineObjects: [...]}."""
    return _takeout_semantic_from_data(json.loads(text))


def _legacy_distance(a):
    # the total hides in one of four fields depending on how the trip was
    # recorded; reading only `distance` loses trips silently.
    if a.get("distance") is not None:
        return a["distance"]
    for key in ("waypointPath", "simplifiedRawPath", "transitPath"):
        path = a.get(key)
        if isinstance(path, dict) and path.get("distanceMeters") is not None:
            return path["distanceMeters"]
    return None


def _takeout_semantic_from_data(data):
    objects = data.get("timelineObjects") if isinstance(data, dict) else None
    if not isinstance(objects, list):
        raise ValueError("not a takeout semantic location history file: no timelineObjects")
    segments = []
    for obj in objects:
        if not isinstance(obj, dict):
            continue
        if "activitySegment" in obj:
            a = obj["activitySegment"]
            d = a.get("duration", {})
            segments.append(
                {
                    "kind": "activity",
                    "mode": _mode(a.get("activityType")),
                    "start_ts": _ts(d.get("startTimestamp") or d.get("startTimestampMs")),
                    "end_ts": _ts(d.get("endTimestamp") or d.get("endTimestampMs")),
                    "distance_m": _distance_m(_legacy_distance(a)),
                    "place_label": None,
                    "source": "google-timeline",
                    "raw": {"format": "takeout-semantic",
                            "activityType": a.get("activityType"),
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
                    "raw": {"format": "takeout-semantic",
                            "placeConfidence": p.get("placeConfidence")},
                }
            )
    if not segments:
        raise EmptyImportError("no activity segments or place visits in file")
    return {"source": "google-timeline", "samples": [], "segments": segments,
            "skipped": {}}


# --- modern on-device export -------------------------------------------------
# android Timeline.json: {semanticSegments, rawSignals, userLocationProfile};
# ios location-history.json: a bare array of the same segments, numbers as
# strings, placeID capitalised, coordinates as "geo:lat,lng" strings. a
# segment carries startTime/endTime plus one of visit / activity /
# timelinePath (timelineMemory trip summaries also appear). visit and
# activity hold a topCandidate; the device export has no place names, only
# placeId + semanticType (HOME/WORK/UNKNOWN/...), so a label exists only
# when the file actually carries one.

_SEMANTIC_LABELS = {
    "HOME": "home",
    "INFERRED_HOME": "home",
    "WORK": "work",
    "INFERRED_WORK": "work",
}


def parse_google_timeline_device(text):
    """modern on-device export, android object or ios bare array."""
    return _device_timeline_from_data(json.loads(text))


def _looks_like_device_segments(data):
    if not isinstance(data, list) or not data:
        return False
    for item in data[:8]:
        if (isinstance(item, dict) and isinstance(item.get("startTime"), str)
                and any(k in item for k in ("visit", "activity", "timelinePath"))):
            return True
    return False


def _device_timeline_from_data(data):
    if isinstance(data, dict):
        segments_in = data.get("semanticSegments")
        if not isinstance(segments_in, list):
            raise ValueError(
                "not a device timeline file: no semanticSegments list")
    elif isinstance(data, list):
        if not _looks_like_device_segments(data):
            raise ValueError(
                "unknown import shape: bare json array is not an ios "
                "location-history segment list")
        segments_in = data
    else:
        raise ValueError("unknown import shape: expected a timeline json object or array")

    segments = []
    skipped = {}
    for index, seg in enumerate(segments_in):
        if not isinstance(seg, dict):
            raise ValueError(f"device timeline segment {index} is not an object")
        if "activity" in seg:
            payload = seg["activity"] or {}
            candidate = payload.get("topCandidate") or {}
            activity_type = candidate.get("type")
            segments.append(
                {
                    "kind": "activity",
                    "mode": _mode(activity_type),
                    "start_ts": _segment_ts(seg, index, "startTime"),
                    "end_ts": _segment_ts(seg, index, "endTime"),
                    "distance_m": _distance_m(payload.get("distanceMeters")),
                    "place_label": None,
                    "source": "google-timeline",
                    "raw": {"format": "device-timeline",
                            "activityType": activity_type,
                            "probability": _num(candidate.get("probability"))},
                }
            )
        elif "visit" in seg:
            payload = seg["visit"] or {}
            candidate = payload.get("topCandidate") or {}
            semantic_type = candidate.get("semanticType")
            semantic_key = (str(semantic_type).strip().upper()
                            if semantic_type else None)
            label = (candidate.get("name") or candidate.get("label")
                     or payload.get("name") or payload.get("label")
                     or _SEMANTIC_LABELS.get(semantic_key))
            segments.append(
                {
                    "kind": "place",
                    "mode": None,
                    "start_ts": _segment_ts(seg, index, "startTime"),
                    "end_ts": _segment_ts(seg, index, "endTime"),
                    "distance_m": None,
                    "place_label": label,
                    "source": "google-timeline",
                    "raw": {"format": "device-timeline",
                            "semanticType": semantic_key,
                            "probability": _num(
                                candidate.get("probability",
                                              payload.get("probability"))),
                            "hierarchyLevel": (None if payload.get("hierarchyLevel") is None
                                               else int(float(payload["hierarchyLevel"])))},
                }
            )
        else:
            # timelinePath breadcrumbs, timelineMemory summaries, and any
            # future payload: counted, never turned into segments.
            for key in ("timelinePath", "timelineMemory"):
                if key in seg:
                    skipped[key] = skipped.get(key, 0) + 1
                    break
            else:
                skipped["other"] = skipped.get("other", 0) + 1
    if not segments:
        raise EmptyImportError(
            "no activity or visit segments in device timeline file "
            f"(skipped: {skipped or 'none'})")
    return {"source": "google-timeline", "samples": [], "segments": segments,
            "skipped": skipped}


def _segment_ts(seg, index, key):
    if seg.get(key) is None:
        raise ValueError(f"device timeline segment {index} has no {key}")
    return _ts(seg[key])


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


def _parse_json_text(filename, text):
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{filename}: not valid json ({exc.msg} at line {exc.lineno})") from exc
    if isinstance(data, list):
        return _device_timeline_from_data(data)
    if isinstance(data, dict):
        if "timelineObjects" in data:
            return _takeout_semantic_from_data(data)
        if "semanticSegments" in data:
            return _device_timeline_from_data(data)
        if "locations" in data:
            raise ValueError(
                f"{filename}: Records.json shape (raw location points only, "
                "no activity/visit segments); import the Semantic Location "
                "History monthly files or a device Timeline.json instead")
        if "samples" in data or "segments" in data:
            return _wanderlust_from_data(data)
        keys = ", ".join(sorted(data)[:8]) or "none"
        raise ValueError(f"unknown import shape in {filename}: top-level keys [{keys}]")
    raise ValueError(f"unknown import shape in {filename}: {type(data).__name__}")


def parse_import(filename, text):
    """dispatch by filename + content. text api: one file, one parsed import.
    zip archives need parse_import_bytes."""
    if filename.lower().endswith(".zip"):
        raise ValueError(
            f"{filename}: zip archives are binary; use parse_import_bytes "
            "or the cli import command")
    if filename.lower().endswith(".xml") or text.lstrip().startswith("<"):
        return parse_apple_health_xml(text)
    return _parse_json_text(filename, text)


# --- segment dedupe across overlapping google exports ------------------------
# the same trip/visit arrives from a monthly semantic file and a device
# export with different label/distance detail, which the db dedupe key
# (label + distance included) cannot recognise as one record. identity here
# is kind+mode+start+end; two records collapse only when their labels and
# distances do not actually disagree, so nested labelled places and
# corrected distances survive.

def segments_overlap(a, b):
    if (a["kind"], a.get("mode"), a["start_ts"], a["end_ts"]) != (
            b["kind"], b.get("mode"), b["start_ts"], b["end_ts"]):
        return False
    label_a, label_b = a.get("place_label"), b.get("place_label")
    if label_a and label_b and label_a != label_b:
        return False
    dist_a, dist_b = a.get("distance_m"), b.get("distance_m")
    if dist_a is not None and dist_b is not None and float(dist_a) != float(dist_b):
        return False
    return True


def _richness(segment):
    return (bool(segment.get("place_label")),
            segment.get("distance_m") is not None)


def _identity(segment):
    return (segment["kind"], segment.get("mode"),
            segment["start_ts"], segment["end_ts"])


def dedupe_batches(batches):
    """collapse overlapping google-timeline segments across parsed batches,
    keeping the richer copy (label/distance present) in its own batch.
    returns the number of segments removed. mutates batches in place."""
    kept = {}  # identity -> [[survivors_list, index_in_it, segment], ...]
    removed = 0
    for batch in batches:
        if batch.get("source") != "google-timeline":
            continue
        survivors = []
        for segment in batch["segments"]:
            entries = kept.setdefault(_identity(segment), [])
            match = next((entry for entry in entries
                          if segments_overlap(entry[2], segment)), None)
            if match is None:
                entries.append([survivors, len(survivors), segment])
                survivors.append(segment)
                continue
            removed += 1
            if _richness(segment) > _richness(match[2]):
                # richer copy wins, but stays in the earlier batch slot so
                # batch membership/counts remain stable for the caller.
                match[0][match[1]] = segment
                match[2] = segment
        batch["segments"] = survivors
    return removed


def filter_existing_segments(segments, existing):
    """split google-timeline segments into (new, duplicate_count) against
    already-stored segment dicts, using segments_overlap identity."""
    pool = {}
    for stored in existing:
        pool.setdefault(_identity(stored), []).append(stored)
    new = []
    duplicates = 0
    for segment in segments:
        entries = pool.setdefault(_identity(segment), [])
        if any(segments_overlap(stored, segment) for stored in entries):
            duplicates += 1
        else:
            new.append(segment)
            entries.append(segment)
    return new, duplicates


# --- takeout zip --------------------------------------------------------------
# layout: Takeout/Location History (Timeline)/Semantic Location History/
# <year>/<year>_<MONTH>.json, plus Records.json / Settings.json /
# Timeline Edits.json (no segments; recognised and skipped by name), and
# possibly a device Timeline.json / location-history.json dropped in.
# folder names localise, so monthly filenames and content shape also match.
# members are read in memory only; nothing is extracted to disk.

_MONTHLY_RE = re.compile(
    r"^\d{4}_(january|february|march|april|may|june|july|august|"
    r"september|october|november|december)\.json$", re.IGNORECASE)
_SKIPPED_MEMBER_NAMES = {"records.json", "settings.json", "timeline edits.json"}
_DEVICE_MEMBER_NAMES = {"timeline.json", "location-history.json"}


def _member_kind(name):
    """'parse', 'skip' (recognised, carries no segments), or None."""
    normalized = name.replace("\\", "/")
    lowered = normalized.lower()
    basename = lowered.rsplit("/", 1)[-1]
    if basename in _SKIPPED_MEMBER_NAMES:
        return "skip"
    if not basename.endswith(".json"):
        return None
    if basename in _DEVICE_MEMBER_NAMES:
        return "parse"
    if "semantic location history" in lowered:
        return "parse"
    if _MONTHLY_RE.match(basename):
        return "parse"
    if "location history" in lowered or "/timeline/" in lowered:
        return "parse"
    return None


def _check_member_name(name):
    normalized = name.replace("\\", "/")
    parts = normalized.split("/")
    if normalized.startswith("/") or re.match(r"^[a-zA-Z]:", normalized) \
            or ".." in parts:
        raise ValueError(f"refusing zip member with unsafe path: {name!r}")


def _read_member(archive, info, cap):
    if info.flag_bits & 0x1:
        raise ValueError(f"zip member is encrypted: {info.filename!r}")
    if info.file_size > cap:
        raise ValueError(
            f"zip member too large: {info.filename!r} is {info.file_size} "
            f"bytes uncompressed (cap {cap})")
    chunks = []
    total = 0
    with archive.open(info) as fh:
        while True:
            chunk = fh.read(min(1024 * 1024, cap + 1 - total))
            if not chunk:
                break
            total += len(chunk)
            if total > cap:
                raise ValueError(
                    f"zip member too large: {info.filename!r} exceeds "
                    f"{cap} bytes uncompressed")
            chunks.append(chunk)
    return b"".join(chunks)


def _parse_zip(filename, data):
    if len(data) > MAX_ZIP_BYTES:
        raise ValueError(
            f"{filename}: zip too large: {len(data)} bytes (cap {MAX_ZIP_BYTES})")
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise ValueError(f"{filename}: not a readable zip archive ({exc})") from exc
    with archive:
        infos = archive.infolist()
        if len(infos) > MAX_ZIP_MEMBERS:
            raise ValueError(
                f"{filename}: zip has {len(infos)} members (cap {MAX_ZIP_MEMBERS})")
        relevant = []
        skipped_members = []
        for info in infos:
            if info.is_dir():
                continue
            _check_member_name(info.filename)
            if (info.external_attr >> 16) & 0o170000 == 0o120000:
                raise ValueError(
                    f"refusing zip member that is a symlink: {info.filename!r}")
            kind = _member_kind(info.filename)
            if kind == "parse":
                relevant.append(info)
            elif kind == "skip":
                skipped_members.append(info.filename)
        if len(relevant) > MAX_ZIP_RELEVANT_MEMBERS:
            raise ValueError(
                f"{filename}: {len(relevant)} timeline members "
                f"(cap {MAX_ZIP_RELEVANT_MEMBERS})")
        if not relevant:
            skipped_note = (f" recognised but segment-free members: "
                            f"{', '.join(sorted(skipped_members))}."
                            if skipped_members else "")
            raise ValueError(
                f"{filename}: no timeline segments in zip: no Semantic "
                "Location History monthly files and no Timeline.json / "
                f"location-history.json found.{skipped_note} a current "
                "takeout for a migrated account often holds only settings "
                "and an encrypted backup; export Timeline data from the "
                "phone instead")
        batches = []
        total_bytes = 0
        for info in sorted(relevant, key=lambda i: i.filename):
            member_bytes = _read_member(archive, info, MAX_ZIP_MEMBER_BYTES)
            total_bytes += len(member_bytes)
            if total_bytes > MAX_ZIP_TOTAL_BYTES:
                raise ValueError(
                    f"{filename}: timeline members exceed {MAX_ZIP_TOTAL_BYTES} "
                    "bytes uncompressed in total")
            text = member_bytes.decode("utf-8-sig", errors="replace")
            try:
                parsed = _parse_json_text(info.filename, text)
            except EmptyImportError:
                skipped_members.append(info.filename)
                continue
            except ValueError as exc:
                raise ValueError(f"{filename}!{info.filename}: {exc}") from exc
            parsed["filename"] = info.filename
            parsed["member"] = info.filename
            parsed["content"] = text
            parsed["skipped_members"] = []
            batches.append(parsed)
    if not batches:
        raise ValueError(
            f"{filename}: timeline members carry no activity or visit "
            f"segments: {', '.join(sorted(skipped_members))}")
    for batch in batches:
        batch["skipped_members"] = sorted(skipped_members)
    dedupe_batches(batches)
    return batches


def parse_import_bytes(filename, data):
    """parse one file's bytes into a list of parsed imports (one per zip
    member for archives, exactly one otherwise). each entry is the
    parse_import dict plus filename, member (zip member path or None),
    content (the text to hash for batch identity), and skipped_members."""
    if not isinstance(data, (bytes, bytearray)):
        raise ValueError("parse_import_bytes expects bytes")
    data = bytes(data)
    if filename.lower().endswith(".zip") or data[:4] in (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08"):
        return _parse_zip(filename, data)
    if len(data) > MAX_IMPORT_BYTES:
        raise ValueError(
            f"{filename}: file too large: {len(data)} bytes (cap {MAX_IMPORT_BYTES})")
    text = data.decode("utf-8-sig", errors="replace")
    parsed = parse_import(filename, text)
    parsed["filename"] = filename
    parsed["member"] = None
    parsed["content"] = text
    parsed["skipped_members"] = []
    return [parsed]
