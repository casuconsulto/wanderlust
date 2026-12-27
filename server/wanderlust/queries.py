"""read queries: days, journeys, patterns.

dates and hours are local to the configured timezone (WANDERLUST_TZ,
default UTC). daily sums prefer the widest-span records for a kind, so a
day carrying both a daily aggregate and intraday samples is not double
counted.
"""

import json
import os
from datetime import datetime
from zoneinfo import ZoneInfo

SUM_KINDS = ["steps", "distance_m", "flights", "active_energy_kcal", "basal_energy_kcal"]
AVG_KINDS = ["walking_speed_mps", "step_length_m", "asymmetry_pct",
             "double_support_pct", "headphone_db"]


def tz():
    return ZoneInfo(os.environ.get("WANDERLUST_TZ", "UTC"))


def local_day(ts):
    return datetime.fromtimestamp(ts, tz()).strftime("%Y-%m-%d")


def local_time(ts):
    return datetime.fromtimestamp(ts, tz()).strftime("%H:%M")


def local_hour(ts):
    return datetime.fromtimestamp(ts, tz()).hour


def days(db):
    rows = db.execute(
        "SELECT kind, start_ts, end_ts, value FROM samples ORDER BY start_ts"
    ).fetchall()
    by_day = {}
    for r in rows:
        day = local_day(r["start_ts"])
        entry = by_day.setdefault(day, {"date": day, "sums": {}, "avgs": {}})
        if r["kind"] in SUM_KINDS:
            entry["sums"].setdefault(r["kind"], []).append(
                (r["end_ts"] - r["start_ts"], r["value"])
            )
        elif r["kind"] in AVG_KINDS:
            entry["avgs"].setdefault(r["kind"], []).append(r["value"])

    legs_by_day = {}
    for leg in db.execute(
        "SELECT start_ts, mode, distance_m, duration_s, conflict FROM legs"
    ).fetchall():
        day = local_day(leg["start_ts"])
        cur = legs_by_day.setdefault(
            day, {"legs": 0, "walk_m": 0.0, "walk_s": 0, "conflicts": 0}
        )
        cur["legs"] += 1
        if leg["mode"] == "walk":
            cur["walk_m"] += leg["distance_m"] or 0
            cur["walk_s"] += leg["duration_s"]
        if leg["conflict"]:
            cur["conflicts"] += 1

    out = []
    for entry in by_day.values():
        row = {"date": entry["date"]}
        for kind, parts in entry["sums"].items():
            widest = max(span for span, _ in parts)
            row[kind] = round(sum(v for span, v in parts if span == widest), 1)
        for kind, vals in entry["avgs"].items():
            row[kind] = round(sum(vals) / len(vals), 2)
        row.update(legs_by_day.get(entry["date"],
                                   {"legs": 0, "walk_m": 0.0, "walk_s": 0, "conflicts": 0}))
        out.append(row)
    # days that have legs but no samples still show
    seen = {r["date"] for r in out}
    for day, agg in legs_by_day.items():
        if day not in seen:
            out.append({"date": day, **agg})
    return sorted(out, key=lambda r: r["date"], reverse=True)


def shape_leg(leg):
    return {
        "id": leg["id"],
        "mode": leg["mode"],
        "date": local_day(leg["start_ts"]),
        "start": local_time(leg["start_ts"]),
        "end": local_time(leg["end_ts"]),
        "start_ts": leg["start_ts"],
        "end_ts": leg["end_ts"],
        "duration_s": leg["duration_s"],
        "distance_m": leg["distance_m"],
        "raw_speed_mps": None if leg["raw_speed_mps"] is None else round(leg["raw_speed_mps"], 2),
        "moving_speed_mps": None
        if leg["moving_speed_mps"] is None
        else round(leg["moving_speed_mps"], 2),
        "moving_basis": leg["moving_basis"],
        "conflict": leg["conflict"],
        "evidence": json.loads(leg["evidence_json"]),
    }


def journeys(db, limit=60):
    rows = db.execute(
        "SELECT * FROM journeys ORDER BY start_ts DESC LIMIT ?", (limit,)
    ).fetchall()
    result = []
    for j in rows:
        legs = db.execute(
            "SELECT * FROM legs WHERE journey_id = ? ORDER BY start_ts", (j["id"],)
        ).fetchall()
        places = db.execute(
            "SELECT place_label, start_ts, end_ts FROM segments"
            " WHERE kind = 'place' AND start_ts >= ? AND end_ts <= ? ORDER BY start_ts",
            (j["start_ts"] - 3600, j["end_ts"] + 3600),
        ).fetchall()
        result.append(
            {
                "id": j["id"],
                "date": local_day(j["start_ts"]),
                "start": local_time(j["start_ts"]),
                "end": local_time(j["end_ts"]),
                "start_ts": j["start_ts"],
                "end_ts": j["end_ts"],
                "leg_count": j["leg_count"],
                "distance_m": j["distance_m"],
                "modes": json.loads(j["modes_json"]),
                "legs": [shape_leg(leg) for leg in legs],
                "places": [
                    {
                        "label": p["place_label"],
                        "start": local_time(p["start_ts"]),
                        "end": local_time(p["end_ts"]),
                    }
                    for p in places
                ],
            }
        )
    return result


def patterns(db):
    legs = [shape_leg(l) for l in db.execute("SELECT * FROM legs ORDER BY start_ts").fetchall()]
    by_hour = [{"hour": h, "walk_m": 0.0, "legs": 0} for h in range(24)]
    by_mode = {}
    walk_speeds = []
    for leg in legs:
        bucket = by_hour[local_hour(leg["start_ts"])]
        bucket["legs"] += 1
        if leg["mode"] == "walk":
            bucket["walk_m"] += leg["distance_m"] or 0
            if leg["raw_speed_mps"] is not None:
                walk_speeds.append(leg["raw_speed_mps"])
        by_mode[leg["mode"]] = by_mode.get(leg["mode"], 0) + 1
    walk_speeds.sort()

    def pct(p):
        if not walk_speeds:
            return None
        return walk_speeds[min(len(walk_speeds) - 1, int(p * len(walk_speeds)))]

    day_rows = days(db)
    return {
        "legs_total": len(legs),
        "conflicts": sum(1 for l in legs if l["conflict"]),
        "by_hour": by_hour,
        "by_mode": by_mode,
        "walk_speed_mps": {"p25": pct(0.25), "median": pct(0.5), "p75": pct(0.75),
                           "n": len(walk_speeds)},
        "days_recorded": len(day_rows),
        "steps_total": sum(d.get("steps", 0) for d in day_rows),
        "walk_distance_m": sum(
            l["distance_m"] or 0 for l in legs if l["mode"] == "walk"
        ),
    }


def day_detail(db, date):
    """one local day at hour grain: hourly telemetry buckets, every leg
    that starts that day, place visits. granular reporting surface."""
    hours = {h: {"hour": h} for h in range(24)}
    for r in db.execute(
        "SELECT kind, start_ts, end_ts, value FROM samples ORDER BY start_ts"
    ).fetchall():
        if local_day(r["start_ts"]) != date:
            continue
        span = r["end_ts"] - r["start_ts"]
        if span > 3600:
            continue  # daily aggregate is not hour-grain data
        bucket = hours[local_hour(r["start_ts"])]
        # narrowest record wins per kind per hour: the finest grain
        # available is the hour's value, never a wider bucket's.
        cur = bucket.get(r["kind"])
        if cur is None or span <= cur[0]:
            bucket[r["kind"]] = (span, r["value"])
    hour_rows = []
    for h in range(24):
        row = {"hour": h}
        for kind, packed in hours[h].items():
            if kind != "hour":
                row[kind] = round(packed[1], 2)
        hour_rows.append(row)
    legs = [shape_leg(l) for l in db.execute(
        "SELECT * FROM legs ORDER BY start_ts").fetchall()
        if local_day(l["start_ts"]) == date]
    places = [
        {"label": p["place_label"], "start": local_time(p["start_ts"]),
         "end": local_time(p["end_ts"])}
        for p in db.execute(
            "SELECT place_label, start_ts, end_ts FROM segments"
            " WHERE kind = 'place' ORDER BY start_ts").fetchall()
        if local_day(p["start_ts"]) == date
    ]
    summary = next((d for d in days(db) if d["date"] == date), {"date": date})
    return {"date": date, "summary": summary, "hours": hour_rows,
            "legs": legs, "places": places}
