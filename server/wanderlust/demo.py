"""synthetic demo data: deterministic, fictional, no real person.

21 days of walking telemetry for a person who does not exist, in a place
that is not anywhere: place labels only, no coordinates. this is the only
data a public wanderlust surface ever shows. real data lives in a private
self-hosted store.
"""

import json
import random
from datetime import datetime, timedelta, timezone

from .db import import_batch
from .legs import rebuild_legs

PLACES = ["home", "bus stop", "market", "library", "park gate", "workshop"]


def _ts(dt):
    return int(dt.timestamp())


def generate():
    rng = random.Random(343)
    samples = []
    segments = []
    start_day = datetime(2026, 12, 5, tzinfo=timezone.utc)

    def walk_leg(day, hour, minute, minutes, speed, place_after=None):
        start = day + timedelta(hours=hour, minutes=minute)
        end = start + timedelta(minutes=minutes)
        distance = round(minutes * 60 * speed * rng.uniform(0.92, 1.05))
        segments.append({
            "kind": "activity", "mode": "walk",
            "start_ts": _ts(start), "end_ts": _ts(end),
            "distance_m": distance, "place_label": None,
            "source": "synthetic-demo", "raw": {"synthetic": True},
        })
        # step chunks + speed samples inside the leg
        cadence = rng.uniform(96, 118)
        chunk = 5
        t = start
        while t < end:
            chunk_end = min(end, t + timedelta(minutes=chunk))
            span_min = (chunk_end - t).total_seconds() / 60
            samples.append({
                "kind": "steps", "start_ts": _ts(t), "end_ts": _ts(chunk_end),
                "value": round(cadence * span_min * rng.uniform(0.9, 1.05)),
                "unit": "count", "source": "synthetic-demo",
            })
            samples.append({
                "kind": "walking_speed_mps", "start_ts": _ts(t), "end_ts": _ts(chunk_end),
                "value": round(speed * rng.uniform(0.88, 1.12), 2),
                "unit": "m/s", "source": "synthetic-demo",
            })
            t = chunk_end
        if place_after:
            segments.append({
                "kind": "place", "mode": None,
                "start_ts": _ts(end), "end_ts": _ts(end + timedelta(minutes=rng.randint(8, 35))),
                "distance_m": None, "place_label": place_after,
                "source": "synthetic-demo", "raw": {"synthetic": True},
            })
        return end

    def bus_leg(day, hour, minute, minutes):
        start = day + timedelta(hours=hour, minutes=minute)
        end = start + timedelta(minutes=minutes)
        segments.append({
            "kind": "activity", "mode": "bus",
            "start_ts": _ts(start), "end_ts": _ts(end),
            "distance_m": round(minutes * 60 * rng.uniform(5.5, 8.5)),
            "place_label": None, "source": "synthetic-demo",
            "raw": {"synthetic": True},
        })
        return end

    for offset in range(21):
        day = start_day + timedelta(days=offset)
        weekday = day.weekday()
        base_speed = rng.uniform(1.05, 1.35)
        if weekday < 5:
            # morning: walk, bus, walk
            end = walk_leg(day, 7, rng.randint(5, 25), rng.randint(8, 14), base_speed)
            end = bus_leg(day, end.hour, end.minute + rng.randint(2, 6), rng.randint(14, 24))
            walk_leg(day, end.hour, end.minute + rng.randint(1, 4), rng.randint(6, 11),
                     base_speed, place_after=rng.choice(PLACES[2:]))
            # evening walk home-ish
            walk_leg(day, rng.randint(17, 19), rng.randint(0, 50), rng.randint(18, 42),
                     base_speed * rng.uniform(0.9, 1.0), place_after="home")
        else:
            walk_leg(day, rng.randint(9, 11), rng.randint(0, 50), rng.randint(25, 70),
                     base_speed * 0.95, place_after=rng.choice(["market", "park gate"]))
            if rng.random() < 0.6:
                walk_leg(day, rng.randint(15, 18), rng.randint(0, 50), rng.randint(15, 40),
                         base_speed, place_after="home")

        # daily aggregates
        day_steps = sum(
            s["value"] for s in samples
            if s["kind"] == "steps" and day <= datetime.fromtimestamp(s["start_ts"], timezone.utc) < day + timedelta(days=1)
        )
        extra = rng.randint(400, 2200)
        samples.append({
            "kind": "steps", "start_ts": _ts(day), "end_ts": _ts(day + timedelta(days=1)),
            "value": day_steps + extra, "unit": "count", "source": "synthetic-demo",
        })
        samples.append({
            "kind": "distance_m", "start_ts": _ts(day), "end_ts": _ts(day + timedelta(days=1)),
            "value": round((day_steps + extra) * rng.uniform(0.68, 0.78)),
            "unit": "m", "source": "synthetic-demo",
        })
        samples.append({
            "kind": "flights", "start_ts": _ts(day), "end_ts": _ts(day + timedelta(days=1)),
            "value": rng.randint(0, 9), "unit": "count", "source": "synthetic-demo",
        })
        samples.append({
            "kind": "step_length_m", "start_ts": _ts(day + timedelta(hours=12)),
            "end_ts": _ts(day + timedelta(hours=12, minutes=30)),
            "value": round(rng.uniform(0.66, 0.78), 2), "unit": "m",
            "source": "synthetic-demo",
        })
        samples.append({
            "kind": "asymmetry_pct", "start_ts": _ts(day + timedelta(hours=12)),
            "end_ts": _ts(day + timedelta(hours=12, minutes=30)),
            "value": round(rng.uniform(1.5, 6.5), 1), "unit": "%",
            "source": "synthetic-demo",
        })
        samples.append({
            "kind": "double_support_pct", "start_ts": _ts(day + timedelta(hours=12)),
            "end_ts": _ts(day + timedelta(hours=12, minutes=30)),
            "value": round(rng.uniform(24, 33), 1), "unit": "%",
            "source": "synthetic-demo",
        })
        samples.append({
            "kind": "active_energy_kcal", "start_ts": _ts(day),
            "end_ts": _ts(day + timedelta(days=1)),
            "value": rng.randint(280, 720), "unit": "kcal", "source": "synthetic-demo",
        })

    # one conflict: timeline says walk, speed says vehicle (a bus ride
    # misclassified). evidence preserved, conflict shown.
    day = start_day + timedelta(days=9)
    start = day + timedelta(hours=13, minutes=10)
    segments.append({
        "kind": "activity", "mode": "walk",
        "start_ts": _ts(start), "end_ts": _ts(start + timedelta(minutes=16)),
        "distance_m": 6100, "place_label": None,
        "source": "synthetic-demo", "raw": {"synthetic": True},
    })

    samples.sort(key=lambda s: s["start_ts"])
    segments.sort(key=lambda g: g["start_ts"])
    return samples, segments


def seed_demo(db):
    samples, segments = generate()
    content = json.dumps({"synthetic": True, "samples": len(samples), "segments": len(segments)})
    result = import_batch(db, "synthetic-demo", "synthetic-demo.json", content,
                          samples=samples, segments=segments)
    rebuilt = rebuild_legs(db)
    return {**result, **rebuilt}
