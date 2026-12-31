// read queries: days, journeys, patterns.
//
// dates and hours are local to the configured timezone (WANDERLUST_TZ,
// default UTC). daily sums prefer the widest-span records for a kind, so a
// day carrying both a daily aggregate and intraday samples is not double
// counted.
//
// javascript (bun) port of queries.py (oz 2026-12-31), behavior-parity:
// float fields keep python float identity in json (see py.js).

import { F, pyRound, pySum } from "./py.js";

export const SUM_KINDS = ["steps", "distance_m", "flights", "active_energy_kcal", "basal_energy_kcal"];
export const AVG_KINDS = ["walking_speed_mps", "step_length_m", "asymmetry_pct",
                          "double_support_pct", "headphone_db"];

let _fmt = null, _fmtTz = null;
function formatter() {
  const tz = process.env.WANDERLUST_TZ || "UTC";
  if (_fmt && _fmtTz === tz) return _fmt;
  _fmt = new Intl.DateTimeFormat("en-GB", {
    timeZone: tz, year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", hourCycle: "h23",
  });
  _fmtTz = tz;
  return _fmt;
}

function localParts(ts) {
  const parts = {};
  for (const p of formatter().formatToParts(new Date(ts * 1000)))
    parts[p.type] = p.value;
  return parts;
}

export function localDay(ts) {
  const p = localParts(ts);
  return `${p.year}-${p.month}-${p.day}`;
}

export function localTime(ts) {
  const p = localParts(ts);
  return `${p.hour}:${p.minute}`;
}

export function localHour(ts) {
  return parseInt(localParts(ts).hour, 10);
}

export function days(db) {
  const rows = db.query(
    "SELECT kind, start_ts, end_ts, value FROM samples ORDER BY start_ts").all();
  const byDay = new Map();
  for (const r of rows) {
    const day = localDay(r.start_ts);
    if (!byDay.has(day)) byDay.set(day, { date: day, sums: new Map(), avgs: new Map() });
    const entry = byDay.get(day);
    if (SUM_KINDS.includes(r.kind)) {
      if (!entry.sums.has(r.kind)) entry.sums.set(r.kind, []);
      entry.sums.get(r.kind).push([r.end_ts - r.start_ts, r.value]);
    } else if (AVG_KINDS.includes(r.kind)) {
      if (!entry.avgs.has(r.kind)) entry.avgs.set(r.kind, []);
      entry.avgs.get(r.kind).push(r.value);
    }
  }

  const legsByDay = new Map();
  for (const leg of db.query(
      "SELECT start_ts, mode, distance_m, duration_s, conflict FROM legs").all()) {
    const day = localDay(leg.start_ts);
    if (!legsByDay.has(day))
      legsByDay.set(day, { legs: 0, walk_m: 0.0, walk_s: 0, conflicts: 0 });
    const cur = legsByDay.get(day);
    cur.legs += 1;
    if (leg.mode === "walk") {
      cur.walk_m += leg.distance_m || 0;
      cur.walk_s += leg.duration_s;
    }
    if (leg.conflict) cur.conflicts += 1;
  }
  const shapeAgg = (agg) => ({
    legs: agg.legs, walk_m: F(agg.walk_m), walk_s: agg.walk_s,
    conflicts: agg.conflicts,
  });

  const out = [];
  for (const entry of byDay.values()) {
    const row = { date: entry.date };
    for (const [kind, parts] of entry.sums) {
      const widest = Math.max(...parts.map(([span]) => span));
      row[kind] = F(pyRound(pySum(
        parts.filter(([span]) => span === widest).map(([, v]) => v)), 1));
    }
    for (const [kind, vals] of entry.avgs)
      row[kind] = F(pyRound(pySum(vals) / vals.length, 2));
    Object.assign(row, shapeAgg(legsByDay.get(entry.date) ||
      { legs: 0, walk_m: 0.0, walk_s: 0, conflicts: 0 }));
    out.push(row);
  }
  // days that have legs but no samples still show
  const seen = new Set(out.map((r) => r.date));
  for (const [day, agg] of legsByDay)
    if (!seen.has(day)) out.push({ date: day, ...shapeAgg(agg) });
  return out.sort((a, b) => (a.date < b.date ? 1 : a.date > b.date ? -1 : 0));
}

export function shapeLeg(leg) {
  return {
    id: leg.id,
    mode: leg.mode,
    date: localDay(leg.start_ts),
    start: localTime(leg.start_ts),
    end: localTime(leg.end_ts),
    start_ts: leg.start_ts,
    end_ts: leg.end_ts,
    duration_s: leg.duration_s,
    distance_m: F(leg.distance_m),
    raw_speed_mps: leg.raw_speed_mps === null
      ? null : F(pyRound(leg.raw_speed_mps, 2)),
    moving_speed_mps: leg.moving_speed_mps === null
      ? null : F(pyRound(leg.moving_speed_mps, 2)),
    moving_basis: leg.moving_basis,
    conflict: leg.conflict,
    evidence: JSON.parse(leg.evidence_json),
  };
}

export function journeys(db, limit = 60) {
  const rows = db.query(
    "SELECT * FROM journeys ORDER BY start_ts DESC LIMIT ?").all(limit);
  const result = [];
  for (const j of rows) {
    const legs = db.query(
      "SELECT * FROM legs WHERE journey_id = ? ORDER BY start_ts").all(j.id);
    const places = db.query(
      "SELECT place_label, start_ts, end_ts FROM segments" +
      " WHERE kind = 'place' AND start_ts >= ? AND end_ts <= ? ORDER BY start_ts")
      .all(j.start_ts - 3600, j.end_ts + 3600);
    result.push({
      id: j.id,
      date: localDay(j.start_ts),
      start: localTime(j.start_ts),
      end: localTime(j.end_ts),
      start_ts: j.start_ts,
      end_ts: j.end_ts,
      leg_count: j.leg_count,
      distance_m: F(j.distance_m),
      modes: JSON.parse(j.modes_json),
      legs: legs.map(shapeLeg),
      places: places.map((p) => ({
        label: p.place_label,
        start: localTime(p.start_ts),
        end: localTime(p.end_ts),
      })),
    });
  }
  return result;
}

export function patterns(db) {
  const legs = db.query("SELECT * FROM legs ORDER BY start_ts").all().map(shapeLeg);
  const byHour = Array.from({ length: 24 }, (_, h) => ({ hour: h, walk_m: 0.0, legs: 0 }));
  const byMode = {};
  const walkSpeeds = [];
  for (const leg of legs) {
    const bucket = byHour[localHour(leg.start_ts)];
    bucket.legs += 1;
    if (leg.mode === "walk") {
      bucket.walk_m += leg.distance_m ? Number(leg.distance_m) : 0;
      if (leg.raw_speed_mps !== null) walkSpeeds.push(Number(leg.raw_speed_mps));
    }
    byMode[leg.mode] = (byMode[leg.mode] || 0) + 1;
  }
  walkSpeeds.sort((a, b) => a - b);

  const pct = (p) => walkSpeeds.length
    ? F(walkSpeeds[Math.min(walkSpeeds.length - 1, Math.trunc(p * walkSpeeds.length))])
    : null;

  const dayRows = days(db);
  // python sum() float identity: steps values are floats, a nonzero
  // leg distance is a float; empty sums stay int 0.
  const stepsTotal = pySum(
    dayRows.map((d) => (d.steps ? Number(d.steps) : 0)));
  const walkDistance = pySum(legs
    .filter((l) => l.mode === "walk")
    .map((l) => (l.distance_m && Number(l.distance_m) !== 0
      ? Number(l.distance_m) : 0)));
  return {
    legs_total: legs.length,
    conflicts: legs.filter((l) => l.conflict).length,
    by_hour: byHour.map((h) => ({ hour: h.hour, walk_m: F(h.walk_m), legs: h.legs })),
    by_mode: byMode,
    walk_speed_mps: { p25: pct(0.25), median: pct(0.5), p75: pct(0.75),
                      n: walkSpeeds.length },
    days_recorded: dayRows.length,
    steps_total: dayRows.some((d) => d.steps) ? F(stepsTotal) : stepsTotal,
    walk_distance_m: walkDistance !== 0 ? F(walkDistance) : walkDistance,
  };
}

export function dayDetail(db, date) {
  // one local day at hour grain: hourly telemetry buckets, every leg
  // that starts that day, place visits. granular reporting surface.
  const hours = new Map(
    Array.from({ length: 24 }, (_, h) => [h, { hour: h }]));
  for (const r of db.query(
      "SELECT kind, start_ts, end_ts, value FROM samples ORDER BY start_ts").all()) {
    if (localDay(r.start_ts) !== date) continue;
    const span = r.end_ts - r.start_ts;
    if (span > 3600) continue;  // daily aggregate is not hour-grain data
    const bucket = hours.get(localHour(r.start_ts));
    // narrowest record wins per kind per hour: the finest grain
    // available is the hour's value, never a wider bucket's.
    const cur = bucket[r.kind];
    if (cur === undefined || span <= cur[0]) bucket[r.kind] = [span, r.value];
  }
  const hourRows = [];
  for (let h = 0; h < 24; h++) {
    const row = { hour: h };
    for (const [kind, packed] of Object.entries(hours.get(h)))
      if (kind !== "hour") row[kind] = F(pyRound(packed[1], 2));
    hourRows.push(row);
  }
  const legs = db.query("SELECT * FROM legs ORDER BY start_ts").all()
    .filter((l) => localDay(l.start_ts) === date).map(shapeLeg);
  const places = db.query(
      "SELECT place_label, start_ts, end_ts FROM segments" +
      " WHERE kind = 'place' ORDER BY start_ts").all()
    .filter((p) => localDay(p.start_ts) === date)
    .map((p) => ({
      label: p.place_label, start: localTime(p.start_ts),
      end: localTime(p.end_ts),
    }));
  const summary = days(db).find((d) => d.date === date) || { date };
  return { date, summary, hours: hourRows, legs, places };
}
