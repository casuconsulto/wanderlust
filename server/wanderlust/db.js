// wanderlust store: per-service sqlite, typed tables, wal.
//
// raw imported records are preserved as imported; legs and journeys are
// derived tables, rebuildable from raw at any time. imports are idempotent:
// the same file from the same source, or the same record twice, changes
// nothing the second time.
//
// javascript (bun) port of db.py (oz 2026-12-31): same schema, same
// dedupe keys (segment key keeps python repr(distance_m)), same wal
// store file — the python service can roll back onto this db.

import { Database } from "bun:sqlite";
import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { num, pyJson, pyRepr } from "./py.js";

export const SAMPLE_KINDS = [
  "steps",
  "distance_m",
  "flights",
  "walking_speed_mps",
  "step_length_m",
  "asymmetry_pct",
  "double_support_pct",
  "active_energy_kcal",
  "basal_energy_kcal",
  "headphone_db",
];

const SCHEMA = `
CREATE TABLE IF NOT EXISTS import_batches (
  id INTEGER PRIMARY KEY,
  source TEXT NOT NULL,
  filename TEXT NOT NULL,
  sha256 TEXT NOT NULL,
  imported_at TEXT NOT NULL,
  record_count INTEGER NOT NULL DEFAULT 0,
  UNIQUE(source, sha256)
);
CREATE TABLE IF NOT EXISTS samples (
  id INTEGER PRIMARY KEY,
  batch_id INTEGER NOT NULL REFERENCES import_batches(id),
  kind TEXT NOT NULL,
  start_ts INTEGER NOT NULL,
  end_ts INTEGER NOT NULL,
  value REAL NOT NULL,
  unit TEXT NOT NULL,
  source TEXT NOT NULL,
  dedupe_key TEXT NOT NULL UNIQUE
);
CREATE INDEX IF NOT EXISTS samples_kind_time ON samples(kind, start_ts);
CREATE TABLE IF NOT EXISTS segments (
  id INTEGER PRIMARY KEY,
  batch_id INTEGER NOT NULL REFERENCES import_batches(id),
  kind TEXT NOT NULL CHECK(kind IN ('activity','place')),
  mode TEXT,
  start_ts INTEGER NOT NULL,
  end_ts INTEGER NOT NULL,
  distance_m REAL,
  place_label TEXT,
  source TEXT NOT NULL,
  dedupe_key TEXT NOT NULL UNIQUE,
  raw_json TEXT
);
CREATE INDEX IF NOT EXISTS segments_time ON segments(start_ts);
CREATE TABLE IF NOT EXISTS journeys (
  id INTEGER PRIMARY KEY,
  start_ts INTEGER NOT NULL,
  end_ts INTEGER NOT NULL,
  leg_count INTEGER NOT NULL,
  distance_m REAL NOT NULL DEFAULT 0,
  modes_json TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS legs (
  id INTEGER PRIMARY KEY,
  segment_id INTEGER NOT NULL UNIQUE REFERENCES segments(id),
  journey_id INTEGER REFERENCES journeys(id),
  mode TEXT NOT NULL,
  start_ts INTEGER NOT NULL,
  end_ts INTEGER NOT NULL,
  duration_s INTEGER NOT NULL,
  distance_m REAL,
  raw_speed_mps REAL,
  moving_speed_mps REAL,
  moving_basis TEXT,
  conflict TEXT,
  evidence_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS legs_time ON legs(start_ts);
`;

export function sha256(text) {
  return crypto.createHash("sha256").update(text, "utf8").digest("hex");
}

export function sampleKey(kind, startTs, endTs, source) {
  return sha256(["sample", kind, String(startTs), String(endTs), source].join("|"));
}

function migrateSampleKeys(db) {
  // recompute sample dedupe keys without value; merge corrected
  // duplicates keeping the newest batch's row.
  const rows = db.query(
    "SELECT id, kind, start_ts, end_ts, source, dedupe_key, batch_id" +
    " FROM samples ORDER BY batch_id, id").all();
  const seen = {};
  for (const row of rows) {
    const key = sampleKey(row.kind, row.start_ts, row.end_ts, row.source);
    if (key in seen) db.query("DELETE FROM samples WHERE id = ?").run(seen[key]);
    seen[key] = row.id;
    if (row.dedupe_key !== key)
      db.query("UPDATE samples SET dedupe_key = ? WHERE id = ?").run(key, row.id);
  }
}

export function openDb(dbPath) {
  if (dbPath !== ":memory:")
    fs.mkdirSync(path.dirname(path.resolve(dbPath)), { recursive: true });
  const db = new Database(dbPath);
  db.exec("PRAGMA journal_mode = WAL");
  db.exec("PRAGMA foreign_keys = ON");
  db.exec(SCHEMA);
  migrateSampleKeys(db);
  return db;
}

export function importBatch(db, source, filename, content,
                            { samples = [], segments = [] } = {}) {
  // insert one import batch. returns dict with duplicate/inserted/skipped.
  const digest = sha256(content);
  const existing = db.query(
    "SELECT id FROM import_batches WHERE source = ? AND sha256 = ?")
    .get(source, digest);
  if (existing) {
    return {
      duplicate: true,
      batch_id: existing.id,
      inserted: 0,
      skipped: samples.length + segments.length,
    };
  }
  let inserted = 0, skipped = 0, batchId;
  db.transaction(() => {
    const cur = db.query(
      "INSERT INTO import_batches (source, filename, sha256, imported_at, record_count)" +
      " VALUES (?, ?, ?, ?, ?)")
      .run(source, filename, digest,
           new Date().toISOString().replace("Z", "+00:00"),
           samples.length + segments.length);
    batchId = Number(cur.lastInsertRowid);
    for (const s of samples) {
      // identity is the bucket, not the value: a corrected bucket
      // from a late sync upserts instead of double-counting.
      const key = sampleKey(s.kind, s.start_ts, s.end_ts, s.source);
      const existingSample = db.query(
        "SELECT id, value FROM samples WHERE dedupe_key = ?").get(key);
      if (!existingSample) {
        db.query(
          "INSERT INTO samples" +
          " (batch_id, kind, start_ts, end_ts, value, unit, source, dedupe_key)" +
          " VALUES (?, ?, ?, ?, ?, ?, ?, ?)")
          .run(batchId, s.kind, s.start_ts, s.end_ts, num(s.value),
               s.unit, s.source, key);
        inserted += 1;
      } else if (existingSample.value !== num(s.value)) {
        db.query(
          "UPDATE samples SET value = ?, unit = ?, batch_id = ? WHERE id = ?")
          .run(num(s.value), s.unit, batchId, existingSample.id);
        inserted += 1;
      } else {
        skipped += 1;
      }
    }
    for (const g of segments) {
      const key = sha256(
        ["segment", g.kind, g.mode || "", String(g.start_ts),
         String(g.end_ts), pyRepr(g.distance_m ?? null),
         g.place_label || "", g.source].join("|"));
      const cur2 = db.query(
        "INSERT OR IGNORE INTO segments" +
        " (batch_id, kind, mode, start_ts, end_ts, distance_m, place_label," +
        "  source, dedupe_key, raw_json)" +
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)")
        .run(batchId, g.kind, g.mode ?? null, g.start_ts, g.end_ts,
             g.distance_m == null ? null : num(g.distance_m),
             g.place_label ?? null, g.source, key,
             g.raw ? pyJson(g.raw) : null);
      if (cur2.changes) inserted += 1;
      else skipped += 1;
    }
  })();
  return { duplicate: false, batch_id: batchId, inserted, skipped };
}

export function counts(db) {
  const out = {};
  for (const t of ["import_batches", "samples", "segments", "legs", "journeys"])
    out[t] = db.query(`SELECT COUNT(*) AS n FROM ${t}`).get().n;
  return out;
}
