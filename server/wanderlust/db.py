"""wanderlust store: per-service sqlite, typed tables, wal.

raw imported records are preserved as imported; legs and journeys are
derived tables, rebuildable from raw at any time. imports are idempotent:
the same file from the same source, or the same record twice, changes
nothing the second time.
"""

import hashlib
import os
import sqlite3
from datetime import datetime, timezone

SAMPLE_KINDS = [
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
]

SCHEMA = """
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
"""


def sha256(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sample_key(kind, start_ts, end_ts, source):
    return sha256("|".join(["sample", kind, str(start_ts), str(end_ts), source]))


def _migrate_sample_keys(db):
    """recompute sample dedupe keys without value; merge corrected
    duplicates keeping the newest batch's row."""
    rows = db.execute(
        "SELECT id, kind, start_ts, end_ts, source, dedupe_key, batch_id"
        " FROM samples ORDER BY batch_id, id"
    ).fetchall()
    seen = {}
    for row in rows:
        key = sample_key(row["kind"], row["start_ts"], row["end_ts"], row["source"])
        if key in seen:
            db.execute("DELETE FROM samples WHERE id = ?", (seen[key],))
        seen[key] = row["id"]
        if row["dedupe_key"] != key:
            db.execute("UPDATE samples SET dedupe_key = ? WHERE id = ?",
                       (key, row["id"]))


def open_db(path):
    if path != ":memory:":
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    db = sqlite3.connect(path, check_same_thread=False)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode = WAL")
    db.execute("PRAGMA foreign_keys = ON")
    db.executescript(SCHEMA)
    _migrate_sample_keys(db)
    db.commit()
    return db


def import_batch(db, source, filename, content, samples=(), segments=()):
    """insert one import batch. returns dict with duplicate/inserted/skipped."""
    digest = sha256(content)
    existing = db.execute(
        "SELECT id FROM import_batches WHERE source = ? AND sha256 = ?",
        (source, digest),
    ).fetchone()
    if existing:
        return {
            "duplicate": True,
            "batch_id": existing["id"],
            "inserted": 0,
            "skipped": len(samples) + len(segments),
        }
    inserted = skipped = 0
    with db:
        cur = db.execute(
            "INSERT INTO import_batches (source, filename, sha256, imported_at, record_count)"
            " VALUES (?, ?, ?, ?, ?)",
            (
                source,
                filename,
                digest,
                datetime.now(timezone.utc).isoformat(),
                len(samples) + len(segments),
            ),
        )
        batch_id = cur.lastrowid
        for s in samples:
            # identity is the bucket, not the value: a corrected bucket
            # from a late sync upserts instead of double-counting.
            key = sample_key(s["kind"], s["start_ts"], s["end_ts"], s["source"])
            existing_sample = db.execute(
                "SELECT id, value FROM samples WHERE dedupe_key = ?", (key,)
            ).fetchone()
            if existing_sample is None:
                db.execute(
                    "INSERT INTO samples"
                    " (batch_id, kind, start_ts, end_ts, value, unit, source, dedupe_key)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (batch_id, s["kind"], s["start_ts"], s["end_ts"], s["value"],
                     s["unit"], s["source"], key),
                )
                inserted += 1
            elif existing_sample["value"] != s["value"]:
                db.execute(
                    "UPDATE samples SET value = ?, unit = ?, batch_id = ? WHERE id = ?",
                    (s["value"], s["unit"], batch_id, existing_sample["id"]),
                )
                inserted += 1
            else:
                skipped += 1
        import json

        for g in segments:
            key = sha256(
                "|".join(
                    ["segment", g["kind"], g.get("mode") or "", str(g["start_ts"]),
                     str(g["end_ts"]), repr(g.get("distance_m")),
                     g.get("place_label") or "", g["source"]]
                )
            )
            cur = db.execute(
                "INSERT OR IGNORE INTO segments"
                " (batch_id, kind, mode, start_ts, end_ts, distance_m, place_label,"
                "  source, dedupe_key, raw_json)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (batch_id, g["kind"], g.get("mode"), g["start_ts"], g["end_ts"],
                 g.get("distance_m"), g.get("place_label"), g["source"], key,
                 json.dumps(g["raw"]) if g.get("raw") else None),
            )
            if cur.rowcount:
                inserted += 1
            else:
                skipped += 1
    return {"duplicate": False, "batch_id": batch_id, "inserted": inserted, "skipped": skipped}


def counts(db):
    def one(table):
        return db.execute(f"SELECT COUNT(*) AS n FROM {table}").fetchone()["n"]

    return {t: one(t) for t in ("import_batches", "samples", "segments", "legs", "journeys")}
