// synthetic demo data: deterministic, fictional, no real person.
//
// 21 days of walking telemetry for a person who does not exist, in a place
// that is not anywhere: place labels only, no coordinates. this is the only
// data a public wanderlust surface ever shows. real data lives in a private
// self-hosted store.
//
// javascript (bun) port of demo.py (oz 2026-12-31): python's
// random.Random(343) is mersenne twister with init_by_array seeding;
// replicated exactly so a fresh seed produces the identical dataset
// (counts, legs, the one conflict) as the python service.

import { importBatch } from "./db.js";
import { rebuildLegs } from "./legs.js";
import { pyJson, pyRound, pyRoundInt } from "./py.js";

export const PLACES = ["home", "bus stop", "market", "library", "park gate", "workshop"];

// ---- python random.Random (MT19937, init_by_array) -------------------
export class PyRandom {
  constructor(seed) {
    const N = 624;
    this.mt = new Uint32Array(N);
    // init_genrand(19650218), then init_by_array([seed])
    this.mt[0] = 19650218;
    for (let i = 1; i < N; i++)
      this.mt[i] = (Math.imul(1812433253,
        this.mt[i - 1] ^ (this.mt[i - 1] >>> 30)) + i) >>> 0;
    const key = [seed >>> 0];
    let i = 1, j = 0;
    for (let k = Math.max(N, key.length); k > 0; k--) {
      this.mt[i] = (this.mt[i] ^
        Math.imul(this.mt[i - 1] ^ (this.mt[i - 1] >>> 30), 1664525)) >>> 0;
      this.mt[i] = (this.mt[i] + key[j] + j) >>> 0;
      i++; j++;
      if (i >= N) { this.mt[0] = this.mt[N - 1]; i = 1; }
      if (j >= key.length) j = 0;
    }
    for (let k = N - 1; k > 0; k--) {
      this.mt[i] = (this.mt[i] ^
        Math.imul(this.mt[i - 1] ^ (this.mt[i - 1] >>> 30), 1566083941)) >>> 0;
      this.mt[i] = (this.mt[i] - i) >>> 0;
      i++;
      if (i >= N) { this.mt[0] = this.mt[N - 1]; i = 1; }
    }
    this.mt[0] = 0x80000000;
    this.index = N;
  }
  uint32() {
    const N = 624, M = 397;
    if (this.index >= N) {
      for (let i = 0; i < N; i++) {
        const y = (this.mt[i] & 0x80000000) | (this.mt[(i + 1) % N] & 0x7fffffff);
        this.mt[i] = this.mt[(i + M) % N] ^ (y >>> 1);
        if (y & 1) this.mt[i] ^= 0x9908b0df;
        this.mt[i] >>>= 0;
      }
      this.index = 0;
    }
    let y = this.mt[this.index++];
    y ^= y >>> 11;
    y ^= (y << 7) & 0x9d2c5680;
    y ^= (y << 15) & 0xefc60000;
    y ^= y >>> 18;
    return y >>> 0;
  }
  random() {
    const a = this.uint32() >>> 5, b = this.uint32() >>> 6;
    return (a * 67108864.0 + b) * (1.0 / 9007199254740992.0);
  }
  uniform(a, b) { return a + (b - a) * this.random(); }
  randbelow(n) {
    const k = n.toString(2).length;
    let r = this.uint32() >>> (32 - k);
    while (r >= n) r = this.uint32() >>> (32 - k);
    return r;
  }
  randint(a, b) { return a + this.randbelow(b - a + 1); }
  choice(seq) { return seq[this.randbelow(seq.length)]; }
}

export function generate() {
  const rng = new PyRandom(343);
  const samples = [];
  const segments = [];
  const startDay = Date.UTC(2026, 11, 5) / 1000;

  function walkLeg(day, hour, minute, minutes, speed, placeAfter = null) {
    const start = day + hour * 3600 + minute * 60;
    const end = start + minutes * 60;
    const distance = pyRoundInt(minutes * 60 * speed * rng.uniform(0.92, 1.05));
    segments.push({
      kind: "activity", mode: "walk",
      start_ts: start, end_ts: end,
      distance_m: distance, place_label: null,
      source: "synthetic-demo", raw: { synthetic: true },
    });
    // step chunks + speed samples inside the leg
    const cadence = rng.uniform(96, 118);
    const chunk = 5;
    let t = start;
    while (t < end) {
      const chunkEnd = Math.min(end, t + chunk * 60);
      const spanMin = (chunkEnd - t) / 60;
      samples.push({
        kind: "steps", start_ts: t, end_ts: chunkEnd,
        value: pyRoundInt(cadence * spanMin * rng.uniform(0.9, 1.05)),
        unit: "count", source: "synthetic-demo",
      });
      samples.push({
        kind: "walking_speed_mps", start_ts: t, end_ts: chunkEnd,
        value: pyRound(speed * rng.uniform(0.88, 1.12), 2),
        unit: "m/s", source: "synthetic-demo",
      });
      t = chunkEnd;
    }
    if (placeAfter) {
      segments.push({
        kind: "place", mode: null,
        start_ts: end, end_ts: end + rng.randint(8, 35) * 60,
        distance_m: null, place_label: placeAfter,
        source: "synthetic-demo", raw: { synthetic: true },
      });
    }
    return end;
  }

  function busLeg(day, hour, minute, minutes) {
    const start = day + hour * 3600 + minute * 60;
    const end = start + minutes * 60;
    segments.push({
      kind: "activity", mode: "bus",
      start_ts: start, end_ts: end,
      distance_m: pyRoundInt(minutes * 60 * rng.uniform(5.5, 8.5)),
      place_label: null, source: "synthetic-demo",
      raw: { synthetic: true },
    });
    return end;
  }

  const hourOf = (ts) => new Date(ts * 1000).getUTCHours();
  const minuteOf = (ts) => new Date(ts * 1000).getUTCMinutes();

  for (let offset = 0; offset < 21; offset++) {
    const day = startDay + offset * 86400;
    const weekday = (new Date(day * 1000).getUTCDay() + 6) % 7;
    const baseSpeed = rng.uniform(1.05, 1.35);
    if (weekday < 5) {
      // morning: walk, bus, walk
      let end = walkLeg(day, 7, rng.randint(5, 25), rng.randint(8, 14), baseSpeed);
      end = busLeg(day, hourOf(end), minuteOf(end) + rng.randint(2, 6), rng.randint(14, 24));
      walkLeg(day, hourOf(end), minuteOf(end) + rng.randint(1, 4), rng.randint(6, 11),
              baseSpeed, rng.choice(PLACES.slice(2)));
      // evening walk home-ish
      walkLeg(day, rng.randint(17, 19), rng.randint(0, 50), rng.randint(18, 42),
              baseSpeed * rng.uniform(0.9, 1.0), "home");
    } else {
      walkLeg(day, rng.randint(9, 11), rng.randint(0, 50), rng.randint(25, 70),
              baseSpeed * 0.95, rng.choice(["market", "park gate"]));
      if (rng.random() < 0.6)
        walkLeg(day, rng.randint(15, 18), rng.randint(0, 50), rng.randint(15, 40),
                baseSpeed, "home");
    }

    // daily aggregates
    const daySteps = samples
      .filter((s) => s.kind === "steps" && day <= s.start_ts && s.start_ts < day + 86400)
      .reduce((a, s) => a + s.value, 0);
    const extra = rng.randint(400, 2200);
    samples.push({
      kind: "steps", start_ts: day, end_ts: day + 86400,
      value: daySteps + extra, unit: "count", source: "synthetic-demo",
    });
    samples.push({
      kind: "distance_m", start_ts: day, end_ts: day + 86400,
      value: pyRoundInt((daySteps + extra) * rng.uniform(0.68, 0.78)),
      unit: "m", source: "synthetic-demo",
    });
    samples.push({
      kind: "flights", start_ts: day, end_ts: day + 86400,
      value: rng.randint(0, 9), unit: "count", source: "synthetic-demo",
    });
    samples.push({
      kind: "step_length_m", start_ts: day + 12 * 3600,
      end_ts: day + 12 * 3600 + 1800,
      value: pyRound(rng.uniform(0.66, 0.78), 2), unit: "m",
      source: "synthetic-demo",
    });
    samples.push({
      kind: "asymmetry_pct", start_ts: day + 12 * 3600,
      end_ts: day + 12 * 3600 + 1800,
      value: pyRound(rng.uniform(1.5, 6.5), 1), unit: "%",
      source: "synthetic-demo",
    });
    samples.push({
      kind: "double_support_pct", start_ts: day + 12 * 3600,
      end_ts: day + 12 * 3600 + 1800,
      value: pyRound(rng.uniform(24, 33), 1), unit: "%",
      source: "synthetic-demo",
    });
    samples.push({
      kind: "active_energy_kcal", start_ts: day, end_ts: day + 86400,
      value: rng.randint(280, 720), unit: "kcal", source: "synthetic-demo",
    });
  }

  // one conflict: timeline says walk, speed says vehicle (a bus ride
  // misclassified). evidence preserved, conflict shown.
  const day = startDay + 9 * 86400;
  const start = day + 13 * 3600 + 10 * 60;
  segments.push({
    kind: "activity", mode: "walk",
    start_ts: start, end_ts: start + 16 * 60,
    distance_m: 6100, place_label: null,
    source: "synthetic-demo", raw: { synthetic: true },
  });

  samples.sort((a, b) => a.start_ts - b.start_ts);
  segments.sort((a, b) => a.start_ts - b.start_ts);
  return [samples, segments];
}

export function seedDemo(db) {
  const [samples, segments] = generate();
  const content = pyJson({ synthetic: true, samples: samples.length, segments: segments.length });
  const result = importBatch(db, "synthetic-demo", "synthetic-demo.json", content,
                             { samples, segments });
  const rebuilt = rebuildLegs(db);
  return { ...result, ...rebuilt };
}
