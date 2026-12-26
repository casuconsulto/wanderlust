"""leg/journey builder.

a leg is the atomic trip unit: one continuous segment in one mode. legs
chain into a journey across short gaps and brief place visits. timeline
mode is primary for a leg; health evidence (step cadence, walking-speed
samples) is preserved beside it, and disagreement is recorded as a
conflict on the leg, never silently resolved.

raw speed (distance over elapsed time) is always reported when distance
is known. moving speed is a labeled estimate from walking-speed samples
inside the leg window, present only when that evidence exists.
"""

import json

JOURNEY_GAP_S = 30 * 60   # gap between legs that still chains one journey
PLACE_CHAIN_S = 45 * 60   # place-visit length that still chains one journey
VEHICLE_MODES = {"bus", "vehicle", "train", "subway", "tram"}


def _samples_in(db, kind, start, end):
    return db.execute(
        "SELECT start_ts, end_ts, value FROM samples"
        " WHERE kind = ? AND end_ts > ? AND start_ts < ? ORDER BY start_ts",
        (kind, start, end),
    ).fetchall()


def _overlap_fraction(s, e, start, end):
    lo, hi = max(s, start), min(e, end)
    if hi <= lo:
        return 0.0
    return (hi - lo) / max(1, e - s)


def leg_evidence(db, seg):
    duration = max(1, seg["end_ts"] - seg["start_ts"])
    steps = sum(
        s["value"] * _overlap_fraction(s["start_ts"], s["end_ts"], seg["start_ts"], seg["end_ts"])
        for s in _samples_in(db, "steps", seg["start_ts"], seg["end_ts"])
    )
    cadence = (steps / duration) * 60 if steps > 0 else None

    speed_samples = [
        s for s in _samples_in(db, "walking_speed_mps", seg["start_ts"], seg["end_ts"])
        if s["value"] > 0.2
    ]
    moving = moving_basis = None
    if len(speed_samples) >= 3:
        weighted = weight = 0.0
        for s in speed_samples:
            w = max(1, min(s["end_ts"], seg["end_ts"]) - max(s["start_ts"], seg["start_ts"]))
            weighted += s["value"] * w
            weight += w
        moving = weighted / weight
        moving_basis = (
            f"estimate from {len(speed_samples)} walking-speed samples in the leg window"
        )
    return {
        "steps": round(steps),
        "cadence_spm": cadence,
        "moving_speed_mps": moving,
        "moving_basis": moving_basis,
    }


def detect_conflict(mode, raw_speed, cadence):
    if mode == "walk":
        if raw_speed is not None and raw_speed > 3.5:
            return f"mode says walk, raw speed {raw_speed:.1f} m/s says vehicle"
        if cadence is not None and cadence < 40 and raw_speed is not None and raw_speed > 1.8:
            return (
                f"mode says walk, cadence {round(cadence)} steps/min"
                " is too low for the distance covered"
            )
    if mode in VEHICLE_MODES and cadence is not None and cadence >= 80:
        return f"mode says {mode}, cadence {round(cadence)} steps/min says walking"
    return None


def rebuild_legs(db):
    segments = db.execute("SELECT * FROM segments ORDER BY start_ts, end_ts").fetchall()
    groups = []
    current = None
    last_end = None
    pending_place = None
    for seg in segments:
        if seg["kind"] == "place":
            pending_place = seg
            continue
        gap = float("inf") if last_end is None else seg["start_ts"] - last_end
        place_chain = (
            pending_place is not None
            and pending_place["end_ts"] - pending_place["start_ts"] <= PLACE_CHAIN_S
            and gap <= JOURNEY_GAP_S + PLACE_CHAIN_S
        )
        if current is None or (gap > JOURNEY_GAP_S and not place_chain):
            current = []
            groups.append(current)
        current.append(seg)
        last_end = seg["end_ts"]
        pending_place = None

    leg_count = 0
    with db:
        db.execute("DELETE FROM legs")
        db.execute("DELETE FROM journeys")
        for group in groups:
            start, end = group[0]["start_ts"], group[-1]["end_ts"]
            distance = sum(g["distance_m"] or 0 for g in group)
            modes = list(dict.fromkeys(g["mode"] for g in group))
            cur = db.execute(
                "INSERT INTO journeys (start_ts, end_ts, leg_count, distance_m, modes_json)"
                " VALUES (?, ?, ?, ?, ?)",
                (start, end, len(group), distance, json.dumps(modes)),
            )
            journey_id = cur.lastrowid
            for seg in group:
                duration = max(1, seg["end_ts"] - seg["start_ts"])
                raw_speed = None if seg["distance_m"] is None else seg["distance_m"] / duration
                ev = leg_evidence(db, seg)
                conflict = detect_conflict(seg["mode"], raw_speed, ev["cadence_spm"])
                is_walk = seg["mode"] == "walk"
                db.execute(
                    "INSERT INTO legs (segment_id, journey_id, mode, start_ts, end_ts,"
                    " duration_s, distance_m, raw_speed_mps, moving_speed_mps,"
                    " moving_basis, conflict, evidence_json)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        seg["id"], journey_id, seg["mode"], seg["start_ts"], seg["end_ts"],
                        duration, seg["distance_m"], raw_speed,
                        ev["moving_speed_mps"] if is_walk else None,
                        ev["moving_basis"] if is_walk else None,
                        conflict,
                        json.dumps(
                            {
                                "steps": ev["steps"],
                                "cadence_spm": None
                                if ev["cadence_spm"] is None
                                else round(ev["cadence_spm"]),
                            }
                        ),
                    ),
                )
                leg_count += 1
    return {"journeys": len(groups), "legs": leg_count}
