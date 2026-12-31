// import parsers: wanderlust json, google timeline (legacy takeout semantic
// monthly files, modern on-device Timeline.json / iOS location-history.json,
// and takeout .zip archives holding either), apple health export.xml. each
// returns {source, samples, segments} with unix-second timestamps. parsers
// never guess: unknown shapes raise an error naming the shape, and the
// import surface shows it.
//
// coordinates are never carried into a segment: activity/visit payloads are
// reduced to mode/distance/label plus minimal non-coordinate raw metadata, so
// nothing coordinate-shaped can land in segments.raw_json. timelinePath
// breadcrumbs and rawSignals positions are dropped outright (they retrace the
// activity segments; counting both would double every distance).
//
// javascript (bun) port of importers.py (oz 2026-12-31), behavior-parity:
// same caps, same dedupe identity, zip read in memory via node:zlib.

import zlib from "node:zlib";
import { SAMPLE_KINDS } from "./db.js";
import { F, pyRoundInt } from "./py.js";

export class EmptyImportError extends Error {
  // recognised shape, but it carries no segments/samples. inside a zip
  // this skips the member (an empty month) instead of failing the archive.
}

// size caps for parseImportBytes / zip members. a device Timeline.json is
// routinely tens of mb and can reach a few hundred; caps sit above that and
// exist to refuse zip bombs / wrong-file accidents, not real exports.
export const MAX_IMPORT_BYTES = 256 * 1024 * 1024;        // one non-zip file
export const MAX_ZIP_BYTES = 512 * 1024 * 1024;           // the .zip itself
export const MAX_ZIP_MEMBER_BYTES = 256 * 1024 * 1024;    // one member, uncompressed
export const MAX_ZIP_TOTAL_BYTES = 512 * 1024 * 1024;     // relevant members, uncompressed
export const MAX_ZIP_MEMBERS = 10000;                     // entries in the archive
export const MAX_ZIP_RELEVANT_MEMBERS = 2048;             // timeline members we will parse

export const DEFAULT_UNITS = {
  steps: "count",
  distance_m: "m",
  flights: "count",
  walking_speed_mps: "m/s",
  step_length_m: "m",
  asymmetry_pct: "%",
  double_support_pct: "%",
  active_energy_kcal: "kcal",
  basal_energy_kcal: "kcal",
  headphone_db: "dBASPL",
};

function ts(value) {
  if (value === null || value === undefined)
    throw new Error("missing timestamp");
  if (typeof value === "number")
    return Math.trunc(value > 1e12 ? value / 1000 : value);
  const text = String(value).trim();
  if (/^\d+$/.test(text)) return ts(parseInt(text, 10));
  if (!/(Z|[+-]\d{2}:?\d{2}(:?\d{2})?)$/i.test(text))
    throw new Error(`timestamp has no timezone: ${value}`);
  const ms = Date.parse(text);
  if (Number.isNaN(ms)) throw new Error(`Invalid isoformat string: '${text}'`);
  return Math.trunc(ms / 1000);
}

function numOrNull(value) {
  // float-or-None, coercing the iOS export's string numbers.
  if (value === null || value === undefined) return null;
  if (typeof value === "string" && value.trim() === "")
    throw new Error("could not convert string to float: ''");
  const n = Number(value);
  if (Number.isNaN(n) && typeof value !== "number")
    throw new Error(`could not convert string to float: '${value}'`);
  return n;
}

function distanceM(value) {
  // distance in whole metres. legacy semantic files carry ints, device
  // exports carry floats for the same trip; rounding both to whole metres
  // is what lets the db dedupe key recognise an overlapping segment.
  const metres = numOrNull(value);
  return metres === null ? null : F(pyRoundInt(metres));
}

const COORDINATE_KEYS = new Set([
  "lat", "lng", "lon", "latitude", "longitude", "latlng", "lat_lng",
  "latitudee7", "longitudee7", "late7", "lnge7", "centerlate7",
  "centerlnge7", "point", "points", "waypoints", "placeid", "place_id",
  "placelocation", "startlocation", "endlocation", "waypointpath",
  "simplifiedrawpath", "transitpath", "timelinepath", "rawsignals",
  "position", "location", "geo",
]);

function stripCoordinates(value) {
  // recursively drop coordinate-shaped keys from a raw payload.
  if (Array.isArray(value)) return value.map(stripCoordinates);
  if (value && typeof value === "object") {
    const out = {};
    for (const [k, v] of Object.entries(value))
      if (!COORDINATE_KEYS.has(k.toLowerCase().replaceAll("-", "_")))
        out[k] = stripCoordinates(v);
    return out;
  }
  return value;
}

const req = (obj, key) => {
  if (obj === null || typeof obj !== "object" || !(key in obj))
    throw new Error(`'${key}'`);
  return obj[key];
};

export function parseWanderlustJson(text) {
  return wanderlustFromData(JSON.parse(text));
}

function wanderlustFromData(data) {
  if (!data || typeof data !== "object" || Array.isArray(data))
    throw new Error("unknown import shape: expected a wanderlust json object");
  const samples = [];
  for (const s of data.samples || []) {
    if (!SAMPLE_KINDS.includes(req(s, "kind")))
      throw new Error(`unknown sample kind: ${s.kind}`);
    samples.push({
      kind: s.kind,
      start_ts: ts(req(s, "start")),
      end_ts: ts(s.end ?? s.start),
      value: numOrNull(req(s, "value")),
      unit: s.unit || DEFAULT_UNITS[s.kind],
      source: ["apple-health", "google-timeline", "wanderlust-json",
               "synthetic-demo"].includes(s.source)
        ? s.source : "wanderlust-json",
    });
  }
  const segments = [];
  for (const g of data.segments || []) {
    const isPlace = g.mode === "place" || g.kind === "place";
    segments.push({
      kind: isPlace ? "place" : "activity",
      mode: isPlace ? null : (g.mode || "unknown"),
      start_ts: ts(req(g, "start")),
      end_ts: ts(req(g, "end")),
      distance_m: g.distance_m == null ? null : F(numOrNull(g.distance_m)),
      place_label: g.place || g.place_label || null,
      source: "wanderlust-json",
      raw: stripCoordinates(g),
    });
  }
  if (!samples.length && !segments.length)
    throw new Error("no samples or segments in file");
  return { source: "wanderlust-json", samples, segments };
}

const TAKEOUT_MODES = {
  WALKING: "walk",
  RUNNING: "run",
  CYCLING: "cycle",
  IN_BUS: "bus",
  IN_VEHICLE: "vehicle",
  IN_CAR: "vehicle",
  IN_PASSENGER_VEHICLE: "vehicle",
  IN_TRAIN: "train",
  IN_SUBWAY: "subway",
  IN_TRAM: "tram",
  IN_FERRY: "boat",
  FLYING: "flight",
  SAILING: "boat",
  SKIING: "ski",
  STILL: "still",
  UNKNOWN: "unknown",
  UNKNOWN_ACTIVITY_TYPE: "unknown",
};

function modeOf(activityType) {
  if (!activityType) return "unknown";
  return TAKEOUT_MODES[String(activityType).trim().toUpperCase()] || "unknown";
}

export function parseTakeoutSemantic(text) {
  // legacy takeout semantic location history: {timelineObjects: [...]}.
  return takeoutSemanticFromData(JSON.parse(text));
}

function legacyDistance(a) {
  // the total hides in one of four fields depending on how the trip was
  // recorded; reading only `distance` loses trips silently.
  if (a.distance != null) return a.distance;
  for (const key of ["waypointPath", "simplifiedRawPath", "transitPath"]) {
    const p = a[key];
    if (p && typeof p === "object" && p.distanceMeters != null)
      return p.distanceMeters;
  }
  return null;
}

function takeoutSemanticFromData(data) {
  const objects = data && typeof data === "object" && !Array.isArray(data)
    ? data.timelineObjects : undefined;
  if (!Array.isArray(objects))
    throw new Error("not a takeout semantic location history file: no timelineObjects");
  const segments = [];
  for (const obj of objects) {
    if (!obj || typeof obj !== "object" || Array.isArray(obj)) continue;
    if ("activitySegment" in obj) {
      const a = obj.activitySegment;
      const d = a.duration || {};
      segments.push({
        kind: "activity",
        mode: modeOf(a.activityType),
        start_ts: ts(d.startTimestamp || d.startTimestampMs),
        end_ts: ts(d.endTimestamp || d.endTimestampMs),
        distance_m: distanceM(legacyDistance(a)),
        place_label: null,
        source: "google-timeline",
        raw: { format: "takeout-semantic",
               activityType: a.activityType ?? null,
               confidence: a.confidence ?? null },
      });
    } else if ("placeVisit" in obj) {
      const p = obj.placeVisit;
      const d = p.duration || {};
      const loc = p.location || {};
      segments.push({
        kind: "place",
        mode: null,
        start_ts: ts(d.startTimestamp || d.startTimestampMs),
        end_ts: ts(d.endTimestamp || d.endTimestampMs),
        distance_m: null,
        place_label: loc.name || loc.address || null,
        source: "google-timeline",
        raw: { format: "takeout-semantic",
               placeConfidence: p.placeConfidence ?? null },
      });
    }
  }
  if (!segments.length)
    throw new EmptyImportError("no activity segments or place visits in file");
  return { source: "google-timeline", samples: [], segments, skipped: {} };
}

// --- modern on-device export -------------------------------------------------
// android Timeline.json: {semanticSegments, rawSignals, userLocationProfile};
// ios location-history.json: a bare array of the same segments, numbers as
// strings, placeID capitalised, coordinates as "geo:lat,lng" strings. a
// segment carries startTime/endTime plus one of visit / activity /
// timelinePath (timelineMemory trip summaries also appear). visit and
// activity hold a topCandidate; the device export has no place names, only
// placeId + semanticType (HOME/WORK/UNKNOWN/...), so a label exists only
// when the file actually carries one.

const SEMANTIC_LABELS = {
  HOME: "home",
  INFERRED_HOME: "home",
  WORK: "work",
  INFERRED_WORK: "work",
};

export function parseGoogleTimelineDevice(text) {
  // modern on-device export, android object or ios bare array.
  return deviceTimelineFromData(JSON.parse(text));
}

function looksLikeDeviceSegments(data) {
  if (!Array.isArray(data) || !data.length) return false;
  for (const item of data.slice(0, 8))
    if (item && typeof item === "object" && typeof item.startTime === "string" &&
        ["visit", "activity", "timelinePath"].some((k) => k in item))
      return true;
  return false;
}

function segmentTs(seg, index, key) {
  if (seg[key] == null)
    throw new Error(`device timeline segment ${index} has no ${key}`);
  return ts(seg[key]);
}

function deviceTimelineFromData(data) {
  let segmentsIn;
  if (data && typeof data === "object" && !Array.isArray(data)) {
    segmentsIn = data.semanticSegments;
    if (!Array.isArray(segmentsIn))
      throw new Error("not a device timeline file: no semanticSegments list");
  } else if (Array.isArray(data)) {
    if (!looksLikeDeviceSegments(data))
      throw new Error(
        "unknown import shape: bare json array is not an ios " +
        "location-history segment list");
    segmentsIn = data;
  } else {
    throw new Error("unknown import shape: expected a timeline json object or array");
  }

  const segments = [];
  const skipped = {};
  segmentsIn.forEach((seg, index) => {
    if (!seg || typeof seg !== "object" || Array.isArray(seg))
      throw new Error(`device timeline segment ${index} is not an object`);
    if ("activity" in seg) {
      const payload = seg.activity || {};
      const candidate = payload.topCandidate || {};
      const activityType = candidate.type ?? null;
      segments.push({
        kind: "activity",
        mode: modeOf(activityType),
        start_ts: segmentTs(seg, index, "startTime"),
        end_ts: segmentTs(seg, index, "endTime"),
        distance_m: distanceM(payload.distanceMeters),
        place_label: null,
        source: "google-timeline",
        raw: { format: "device-timeline",
               activityType,
               probability: numOrNull(candidate.probability) },
      });
    } else if ("visit" in seg) {
      const payload = seg.visit || {};
      const candidate = payload.topCandidate || {};
      const semanticType = candidate.semanticType;
      const semanticKey = semanticType
        ? String(semanticType).trim().toUpperCase() : null;
      const label = candidate.name || candidate.label ||
        payload.name || payload.label || SEMANTIC_LABELS[semanticKey] || null;
      segments.push({
        kind: "place",
        mode: null,
        start_ts: segmentTs(seg, index, "startTime"),
        end_ts: segmentTs(seg, index, "endTime"),
        distance_m: null,
        place_label: label,
        source: "google-timeline",
        raw: { format: "device-timeline",
               semanticType: semanticKey,
               probability: numOrNull(
                 candidate.probability ?? payload.probability),
               hierarchyLevel: payload.hierarchyLevel == null ? null
                 : Math.trunc(numOrNull(payload.hierarchyLevel)) },
      });
    } else {
      // timelinePath breadcrumbs, timelineMemory summaries, and any
      // future payload: counted, never turned into segments.
      let counted = false;
      for (const key of ["timelinePath", "timelineMemory"])
        if (key in seg) {
          skipped[key] = (skipped[key] || 0) + 1;
          counted = true;
          break;
        }
      if (!counted) skipped.other = (skipped.other || 0) + 1;
    }
  });
  if (!segments.length)
    throw new EmptyImportError(
      "no activity or visit segments in device timeline file " +
      `(skipped: ${Object.keys(skipped).length
        ? "{" + Object.entries(skipped)
            .map(([k, v]) => `'${k}': ${v}`).join(", ") + "}"
        : "none"})`);
  return { source: "google-timeline", samples: [], segments, skipped };
}

// apple health quantity type -> [kind, unit, scale]
const APPLE_TYPES = {
  HKQuantityTypeIdentifierStepCount: ["steps", "count", 1],
  HKQuantityTypeIdentifierDistanceWalkingRunning: ["distance_m", "m", 1],
  HKQuantityTypeIdentifierFlightsClimbed: ["flights", "count", 1],
  HKQuantityTypeIdentifierWalkingSpeed: ["walking_speed_mps", "m/s", 1],
  HKQuantityTypeIdentifierWalkingStepLength: ["step_length_m", "m", 1],
  HKQuantityTypeIdentifierWalkingAsymmetryPercentage: ["asymmetry_pct", "%", 100],
  HKQuantityTypeIdentifierWalkingDoubleSupportPercentage: ["double_support_pct", "%", 100],
  HKQuantityTypeIdentifierActiveEnergyBurned: ["active_energy_kcal", "kcal", 1],
  HKQuantityTypeIdentifierBasalEnergyBurned: ["basal_energy_kcal", "kcal", 1],
  HKQuantityTypeIdentifierHeadphoneAudioExposure: ["headphone_db", "dBASPL", 1],
};

const RECORD_RE = /<Record\b([^>]*?)\/>/g;
const ATTR_RE = {};
for (const name of ["type", "unit", "startDate", "endDate", "value"])
  ATTR_RE[name] = new RegExp(`${name}="([^"]*)"`);

function appleDate(value) {
  // "2026-12-01 08:00:00 -0600"
  const m = /^(\d{4})-(\d{2})-(\d{2}) (\d{2}):(\d{2}):(\d{2}) ([+-])(\d{2})(\d{2})$/
    .exec(value || "");
  if (!m) throw new Error(`time data '${value}' does not match format`);
  const [, y, mo, d, h, mi, s, sign, oh, om] = m;
  const offset = (sign === "+" ? 1 : -1) * (parseInt(oh) * 60 + parseInt(om)) * 60;
  return Date.UTC(+y, +mo - 1, +d, +h, +mi, +s) / 1000 - offset;
}

export function parseAppleHealthXml(text) {
  const samples = [];
  for (const match of text.matchAll(RECORD_RE)) {
    const attrs = match[1];
    const attr = (name) => {
      const m = ATTR_RE[name].exec(attrs);
      return m ? m[1] : null;
    };
    const mapped = APPLE_TYPES[attr("type")];
    if (!mapped) continue;
    const [kind, unit, scale] = mapped;
    let value = numOrNull(attr("value")) * scale;
    const rawUnit = attr("unit");
    if (kind === "distance_m" && rawUnit === "km") value *= 1000;
    else if (kind === "distance_m" && rawUnit === "mi") value *= 1609.344;
    else if (kind === "step_length_m" && rawUnit === "cm") value /= 100;
    samples.push({
      kind,
      start_ts: appleDate(attr("startDate")),
      end_ts: appleDate(attr("endDate")),
      value,
      unit,
      source: "apple-health",
    });
  }
  if (!samples.length)
    throw new Error("no walking telemetry records found in apple health export");
  return { source: "apple-health", samples, segments: [] };
}

function pyTypeName(data) {
  if (Array.isArray(data)) return "list";
  if (data === null) return "NoneType";
  if (typeof data === "boolean") return "bool";
  if (typeof data === "number")
    return Number.isInteger(data) ? "int" : "float";
  return typeof data === "string" ? "str" : "dict";
}

function parseJsonText(filename, text) {
  let data;
  try {
    data = JSON.parse(text);
  } catch (exc) {
    throw new Error(`${filename}: not valid json (${exc.message})`);
  }
  if (Array.isArray(data)) return deviceTimelineFromData(data);
  if (data && typeof data === "object") {
    if ("timelineObjects" in data) return takeoutSemanticFromData(data);
    if ("semanticSegments" in data) return deviceTimelineFromData(data);
    if ("locations" in data)
      throw new Error(
        `${filename}: Records.json shape (raw location points only, ` +
        "no activity/visit segments); import the Semantic Location " +
        "History monthly files or a device Timeline.json instead");
    if ("samples" in data || "segments" in data)
      return wanderlustFromData(data);
    const keys = Object.keys(data).sort().slice(0, 8).join(", ") || "none";
    throw new Error(`unknown import shape in ${filename}: top-level keys [${keys}]`);
  }
  throw new Error(`unknown import shape in ${filename}: ${pyTypeName(data)}`);
}

export function parseImport(filename, text) {
  // dispatch by filename + content. text api: one file, one parsed import.
  // zip archives need parseImportBytes.
  if (filename.toLowerCase().endsWith(".zip"))
    throw new Error(
      `${filename}: zip archives are binary; use parse_import_bytes ` +
      "or the cli import command");
  if (filename.toLowerCase().endsWith(".xml") || text.trimStart().startsWith("<"))
    return parseAppleHealthXml(text);
  return parseJsonText(filename, text);
}

// --- segment dedupe across overlapping google exports ------------------------
// the same trip/visit arrives from a monthly semantic file and a device
// export with different label/distance detail, which the db dedupe key
// (label + distance included) cannot recognise as one record. identity here
// is kind+mode+start+end; two records collapse only when their labels and
// distances do not actually disagree, so nested labelled places and
// corrected distances survive.

export function segmentsOverlap(a, b) {
  if (a.kind !== b.kind || (a.mode ?? null) !== (b.mode ?? null) ||
      a.start_ts !== b.start_ts || a.end_ts !== b.end_ts)
    return false;
  const labelA = a.place_label, labelB = b.place_label;
  if (labelA && labelB && labelA !== labelB) return false;
  const distA = a.distance_m, distB = b.distance_m;
  if (distA != null && distB != null && Number(distA) !== Number(distB))
    return false;
  return true;
}

const richness = (segment) =>
  (segment.place_label ? 2 : 0) + (segment.distance_m != null ? 1 : 0);

const identity = (segment) =>
  [segment.kind, segment.mode ?? null, segment.start_ts, segment.end_ts].join("|");

export function dedupeBatches(batches) {
  // collapse overlapping google-timeline segments across parsed batches,
  // keeping the richer copy (label/distance present) in its own batch.
  // returns the number of segments removed. mutates batches in place.
  const kept = new Map();  // identity -> [[survivors, index, segment], ...]
  let removed = 0;
  for (const batch of batches) {
    if (batch.source !== "google-timeline") continue;
    const survivors = [];
    for (const segment of batch.segments) {
      const id = identity(segment);
      if (!kept.has(id)) kept.set(id, []);
      const entries = kept.get(id);
      const match = entries.find((entry) => segmentsOverlap(entry[2], segment));
      if (!match) {
        entries.push([survivors, survivors.length, segment]);
        survivors.push(segment);
        continue;
      }
      removed += 1;
      if (richness(segment) > richness(match[2])) {
        // richer copy wins, but stays in the earlier batch slot so
        // batch membership/counts remain stable for the caller.
        match[0][match[1]] = segment;
        match[2] = segment;
      }
    }
    batch.segments = survivors;
  }
  return removed;
}

export function filterExistingSegments(segments, existing) {
  // split google-timeline segments into [new, duplicateCount] against
  // already-stored segment dicts, using segmentsOverlap identity.
  const pool = new Map();
  for (const stored of existing) {
    const id = identity(stored);
    if (!pool.has(id)) pool.set(id, []);
    pool.get(id).push(stored);
  }
  const fresh = [];
  let duplicates = 0;
  for (const segment of segments) {
    const id = identity(segment);
    if (!pool.has(id)) pool.set(id, []);
    const entries = pool.get(id);
    if (entries.some((stored) => segmentsOverlap(stored, segment))) {
      duplicates += 1;
    } else {
      fresh.push(segment);
      entries.push(segment);
    }
  }
  return [fresh, duplicates];
}

// --- takeout zip --------------------------------------------------------------
// layout: Takeout/Location History (Timeline)/Semantic Location History/
// <year>/<year>_<MONTH>.json, plus Records.json / Settings.json /
// Timeline Edits.json (no segments; recognised and skipped by name), and
// possibly a device Timeline.json / location-history.json dropped in.
// folder names localise, so monthly filenames and content shape also match.
// members are read in memory only; nothing is extracted to disk.

const MONTHLY_RE =
  /^\d{4}_(january|february|march|april|may|june|july|august|september|october|november|december)\.json$/i;
const SKIPPED_MEMBER_NAMES = new Set(["records.json", "settings.json", "timeline edits.json"]);
const DEVICE_MEMBER_NAMES = new Set(["timeline.json", "location-history.json"]);

function memberKind(name) {
  // 'parse', 'skip' (recognised, carries no segments), or null.
  const normalized = name.replaceAll("\\", "/");
  const lowered = normalized.toLowerCase();
  const basename = lowered.split("/").pop();
  if (SKIPPED_MEMBER_NAMES.has(basename)) return "skip";
  if (!basename.endsWith(".json")) return null;
  if (DEVICE_MEMBER_NAMES.has(basename)) return "parse";
  if (lowered.includes("semantic location history")) return "parse";
  if (MONTHLY_RE.test(basename)) return "parse";
  if (lowered.includes("location history") || lowered.includes("/timeline/"))
    return "parse";
  return null;
}

function checkMemberName(name) {
  const normalized = name.replaceAll("\\", "/");
  const parts = normalized.split("/");
  if (normalized.startsWith("/") || /^[a-zA-Z]:/.test(normalized) ||
      parts.includes(".."))
    throw new Error(`refusing zip member with unsafe path: '${name}'`);
}

// minimal zip central-directory reader (stored + deflate members).
function readZipDirectory(filename, data) {
  const buf = Buffer.from(data.buffer, data.byteOffset, data.byteLength);
  // end of central directory: scan the tail for its signature.
  let eocd = -1;
  const scanFrom = Math.max(0, buf.length - (65536 + 22));
  for (let i = buf.length - 22; i >= scanFrom; i--) {
    if (buf.readUInt32LE(i) === 0x06054b50 &&
        i + 22 + buf.readUInt16LE(i + 20) === buf.length) {
      eocd = i;
      break;
    }
  }
  if (eocd < 0)
    throw new Error(
      `${filename}: not a readable zip archive (File is not a zip file)`);
  const total = buf.readUInt16LE(eocd + 10);
  let offset = buf.readUInt32LE(eocd + 16);
  const infos = [];
  for (let n = 0; n < total; n++) {
    if (offset + 46 > buf.length || buf.readUInt32LE(offset) !== 0x02014b50)
      throw new Error(
        `${filename}: not a readable zip archive (Bad magic number for central directory)`);
    const nameLen = buf.readUInt16LE(offset + 28);
    const extraLen = buf.readUInt16LE(offset + 30);
    const commentLen = buf.readUInt16LE(offset + 32);
    const nameBytes = buf.subarray(offset + 46, offset + 46 + nameLen);
    infos.push({
      filename: nameBytes.toString("utf8"),
      flagBits: buf.readUInt16LE(offset + 8),
      method: buf.readUInt16LE(offset + 10),
      compressSize: buf.readUInt32LE(offset + 20),
      fileSize: buf.readUInt32LE(offset + 24),
      externalAttr: buf.readUInt32LE(offset + 38),
      headerOffset: buf.readUInt32LE(offset + 42),
    });
    offset += 46 + nameLen + extraLen + commentLen;
  }
  return { buf, infos };
}

function readMember(buf, info, cap) {
  if (info.flagBits & 0x1)
    throw new Error(`zip member is encrypted: '${info.filename}'`);
  if (info.fileSize > cap)
    throw new Error(
      `zip member too large: '${info.filename}' is ${info.fileSize} ` +
      `bytes uncompressed (cap ${cap})`);
  const off = info.headerOffset;
  if (off + 30 > buf.length || buf.readUInt32LE(off) !== 0x04034b50)
    throw new Error(`zip member has a bad local header: '${info.filename}'`);
  const nameLen = buf.readUInt16LE(off + 26);
  const extraLen = buf.readUInt16LE(off + 28);
  const dataStart = off + 30 + nameLen + extraLen;
  const compressed = buf.subarray(dataStart, dataStart + info.compressSize);
  let out;
  if (info.method === 0) {
    out = Buffer.from(compressed);
  } else if (info.method === 8) {
    try {
      out = zlib.inflateRawSync(compressed, { maxOutputLength: cap + 1 });
    } catch (exc) {
      if (String(exc.message).includes("maxOutputLength") ||
          exc.code === "ERR_BUFFER_TOO_LARGE")
        throw new Error(
          `zip member too large: '${info.filename}' exceeds ` +
          `${cap} bytes uncompressed`);
      throw new Error(`zip member is corrupt: '${info.filename}' (${exc.message})`);
    }
  } else {
    throw new Error(
      `zip member uses unsupported compression ${info.method}: '${info.filename}'`);
  }
  if (out.length > cap)
    throw new Error(
      `zip member too large: '${info.filename}' exceeds ` +
      `${cap} bytes uncompressed`);
  return out;
}

function decodeUtf8Sig(bytes) {
  // python decode("utf-8-sig", errors="replace")
  let text = new TextDecoder("utf-8").decode(bytes);
  if (text.charCodeAt(0) === 0xfeff) text = text.slice(1);
  return text;
}

function parseZip(filename, data) {
  if (data.length > MAX_ZIP_BYTES)
    throw new Error(
      `${filename}: zip too large: ${data.length} bytes (cap ${MAX_ZIP_BYTES})`);
  const { buf, infos } = readZipDirectory(filename, data);
  if (infos.length > MAX_ZIP_MEMBERS)
    throw new Error(
      `${filename}: zip has ${infos.length} members (cap ${MAX_ZIP_MEMBERS})`);
  const relevant = [];
  const skippedMembers = [];
  for (const info of infos) {
    if (info.filename.endsWith("/")) continue;
    checkMemberName(info.filename);
    if (((info.externalAttr >>> 16) & 0o170000) === 0o120000)
      throw new Error(
        `refusing zip member that is a symlink: '${info.filename}'`);
    const kind = memberKind(info.filename);
    if (kind === "parse") relevant.push(info);
    else if (kind === "skip") skippedMembers.push(info.filename);
  }
  if (relevant.length > MAX_ZIP_RELEVANT_MEMBERS)
    throw new Error(
      `${filename}: ${relevant.length} timeline members ` +
      `(cap ${MAX_ZIP_RELEVANT_MEMBERS})`);
  if (!relevant.length) {
    const skippedNote = skippedMembers.length
      ? ` recognised but segment-free members: ${[...skippedMembers].sort().join(", ")}.`
      : "";
    throw new Error(
      `${filename}: no timeline segments in zip: no Semantic ` +
      "Location History monthly files and no Timeline.json / " +
      `location-history.json found.${skippedNote} a current ` +
      "takeout for a migrated account often holds only settings " +
      "and an encrypted backup; export Timeline data from the " +
      "phone instead");
  }
  const batches = [];
  let totalBytes = 0;
  for (const info of [...relevant].sort((a, b) =>
      a.filename < b.filename ? -1 : a.filename > b.filename ? 1 : 0)) {
    const memberBytes = readMember(buf, info, MAX_ZIP_MEMBER_BYTES);
    totalBytes += memberBytes.length;
    if (totalBytes > MAX_ZIP_TOTAL_BYTES)
      throw new Error(
        `${filename}: timeline members exceed ${MAX_ZIP_TOTAL_BYTES} ` +
        "bytes uncompressed in total");
    const text = decodeUtf8Sig(memberBytes);
    let parsed;
    try {
      parsed = parseJsonText(info.filename, text);
    } catch (exc) {
      if (exc instanceof EmptyImportError) {
        skippedMembers.push(info.filename);
        continue;
      }
      throw new Error(`${filename}!${info.filename}: ${exc.message}`);
    }
    parsed.filename = info.filename;
    parsed.member = info.filename;
    parsed.content = text;
    parsed.skipped_members = [];
    batches.push(parsed);
  }
  if (!batches.length)
    throw new Error(
      `${filename}: timeline members carry no activity or visit ` +
      `segments: ${[...skippedMembers].sort().join(", ")}`);
  for (const batch of batches)
    batch.skipped_members = [...skippedMembers].sort();
  dedupeBatches(batches);
  return batches;
}

export function parseImportBytes(filename, data) {
  // parse one file's bytes into a list of parsed imports (one per zip
  // member for archives, exactly one otherwise). each entry is the
  // parseImport dict plus filename, member (zip member path or null),
  // content (the text to hash for batch identity), and skipped_members.
  if (!(data instanceof Uint8Array))
    throw new Error("parseImportBytes expects bytes");
  const magic = data.length >= 4
    ? (data[0] << 24) | (data[1] << 16) | (data[2] << 8) | data[3] : 0;
  if (filename.toLowerCase().endsWith(".zip") ||
      [0x504b0304, 0x504b0506, 0x504b0708].includes(magic >>> 0))
    return parseZip(filename, data);
  if (data.length > MAX_IMPORT_BYTES)
    throw new Error(
      `${filename}: file too large: ${data.length} bytes (cap ${MAX_IMPORT_BYTES})`);
  const text = decodeUtf8Sig(data);
  const parsed = parseImport(filename, text);
  parsed.filename = filename;
  parsed.member = null;
  parsed.content = text;
  parsed.skipped_members = [];
  return [parsed];
}
