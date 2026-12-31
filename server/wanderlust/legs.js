// leg/journey builder.
//
// a leg is the atomic trip unit: one continuous segment in one mode. legs
// chain into a journey across short gaps and brief place visits. timeline
// mode is primary for a leg; health evidence (step cadence, walking-speed
// samples) is preserved beside it, and disagreement is recorded as a
// conflict on the leg, never silently resolved.
//
// raw speed (distance over elapsed time) is always reported when distance
// is known. moving speed is a labeled estimate from walking-speed samples
// inside the leg window, present only when that evidence exists.
//
// javascript (bun) port of legs.py (oz 2026-12-31), behavior-parity.

import { fmtFixed, pyJson, pyRoundInt, pySum } from "./py.js";

export const JOURNEY_GAP_S = 30 * 60;   // gap between legs that still chains one journey
export const PLACE_CHAIN_S = 45 * 60;   // place-visit length that still chains one journey
export const VEHICLE_MODES = new Set(["bus", "vehicle", "train", "subway", "tram"]);

function samplesIn(db, kind, start, end) {
  return db.query(
    "SELECT start_ts, end_ts, value FROM samples" +
    " WHERE kind = ? AND end_ts > ? AND start_ts < ? ORDER BY start_ts")
    .all(kind, start, end);
}

function overlapFraction(s, e, start, end) {
  const lo = Math.max(s, start), hi = Math.min(e, end);
  if (hi <= lo) return 0.0;
  return (hi - lo) / Math.max(1, e - s);
}

export function legEvidence(db, seg) {
  const duration = Math.max(1, seg.end_ts - seg.start_ts);
  const steps = pySum(samplesIn(db, "steps", seg.start_ts, seg.end_ts)
    .map((s) => s.value *
      overlapFraction(s.start_ts, s.end_ts, seg.start_ts, seg.end_ts)));
  const cadence = steps > 0 ? (steps / duration) * 60 : null;

  const speedSamples = samplesIn(db, "walking_speed_mps", seg.start_ts, seg.end_ts)
    .filter((s) => s.value > 0.2);
  let moving = null, movingBasis = null;
  if (speedSamples.length >= 3) {
    let weighted = 0.0, weight = 0.0;
    for (const s of speedSamples) {
      const w = Math.max(1, Math.min(s.end_ts, seg.end_ts) -
                            Math.max(s.start_ts, seg.start_ts));
      weighted += s.value * w;
      weight += w;
    }
    moving = weighted / weight;
    movingBasis =
      `estimate from ${speedSamples.length} walking-speed samples in the leg window`;
  }
  return {
    steps: pyRoundInt(steps),
    cadence_spm: cadence,
    moving_speed_mps: moving,
    moving_basis: movingBasis,
  };
}

export function detectConflict(mode, rawSpeed, cadence) {
  if (mode === "walk") {
    if (rawSpeed !== null && rawSpeed > 3.5)
      return `mode says walk, raw speed ${fmtFixed(rawSpeed, 1)} m/s says vehicle`;
    if (cadence !== null && cadence < 40 && rawSpeed !== null && rawSpeed > 1.8)
      return `mode says walk, cadence ${pyRoundInt(cadence)} steps/min` +
             " is too low for the distance covered";
  }
  if (VEHICLE_MODES.has(mode) && cadence !== null && cadence >= 80)
    return `mode says ${mode}, cadence ${pyRoundInt(cadence)} steps/min says walking`;
  return null;
}

export function rebuildLegs(db) {
  const segments = db.query(
    "SELECT * FROM segments ORDER BY start_ts, end_ts").all();
  const groups = [];
  let current = null, lastEnd = null, pendingPlace = null;
  for (const seg of segments) {
    if (seg.kind === "place") {
      pendingPlace = seg;
      continue;
    }
    const gap = lastEnd === null ? Infinity : seg.start_ts - lastEnd;
    const placeChain =
      pendingPlace !== null &&
      pendingPlace.end_ts - pendingPlace.start_ts <= PLACE_CHAIN_S &&
      gap <= JOURNEY_GAP_S + PLACE_CHAIN_S;
    if (current === null || (gap > JOURNEY_GAP_S && !placeChain)) {
      current = [];
      groups.push(current);
    }
    current.push(seg);
    lastEnd = seg.end_ts;
    pendingPlace = null;
  }

  let legCount = 0;
  db.transaction(() => {
    db.exec("DELETE FROM legs");
    db.exec("DELETE FROM journeys");
    for (const group of groups) {
      const start = group[0].start_ts, end = group[group.length - 1].end_ts;
      const distance = pySum(group.map((g) => g.distance_m || 0));
      const modes = [...new Set(group.map((g) => g.mode))];
      const cur = db.query(
        "INSERT INTO journeys (start_ts, end_ts, leg_count, distance_m, modes_json)" +
        " VALUES (?, ?, ?, ?, ?)")
        .run(start, end, group.length, distance, pyJson(modes));
      const journeyId = Number(cur.lastInsertRowid);
      for (const seg of group) {
        const duration = Math.max(1, seg.end_ts - seg.start_ts);
        const rawSpeed = seg.distance_m === null ? null : seg.distance_m / duration;
        const ev = legEvidence(db, seg);
        const conflict = detectConflict(seg.mode, rawSpeed, ev.cadence_spm);
        const isWalk = seg.mode === "walk";
        db.query(
          "INSERT INTO legs (segment_id, journey_id, mode, start_ts, end_ts," +
          " duration_s, distance_m, raw_speed_mps, moving_speed_mps," +
          " moving_basis, conflict, evidence_json)" +
          " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)")
          .run(seg.id, journeyId, seg.mode, seg.start_ts, seg.end_ts,
               duration, seg.distance_m, rawSpeed,
               isWalk ? ev.moving_speed_mps : null,
               isWalk ? ev.moving_basis : null,
               conflict,
               pyJson({
                 steps: ev.steps,
                 cadence_spm: ev.cadence_spm === null
                   ? null : pyRoundInt(ev.cadence_spm),
               }));
        legCount += 1;
      }
    }
  })();
  return { journeys: groups.length, legs: legCount };
}
