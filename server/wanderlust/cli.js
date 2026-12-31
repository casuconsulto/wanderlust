// command line: import files, seed the synthetic demo, export, rebuild.
//
//   bun server/wanderlust/cli.js --db wanderlust.db import export.xml timeline.json
//   bun server/wanderlust/cli.js --db wanderlust.db import takeout-20261226.zip
//   bun server/wanderlust/cli.js --db wanderlust.db seed-demo
//   bun server/wanderlust/cli.js --db wanderlust.db export fhir > bundle.json
//   bun server/wanderlust/cli.js --db wanderlust.db rebuild
//
// import accepts .zip archives (google takeout / device timeline bundles)
// alongside plain files; each timeline member of a zip imports as its own
// batch. one line per batch on stdout: "<path>[!<member>] {json}" with
// duplicate/inserted/skipped/deduped counts, then a final "rebuild {json}"
// line. a file that fails prints "error: <path>: <reason>" to stderr, the
// remaining files still import, and the exit code is 1.
//
// javascript (bun) port of cli.py (oz 2026-12-31), behavior-parity.

import fs from "node:fs";
import path from "node:path";
import { counts, importBatch, openDb } from "./db.js";
import { seedDemo } from "./demo.js";
import { exportFhir, exportHealthkit, exportJson } from "./export.js";
import {
  MAX_IMPORT_BYTES, MAX_ZIP_BYTES, filterExistingSegments, parseImportBytes,
} from "./importers.js";
import { rebuildLegs } from "./legs.js";
import { pyJson, pyJsonIndent } from "./py.js";

function storedGoogleSegments(db) {
  return db.query(
    "SELECT kind, mode, start_ts, end_ts, distance_m, place_label" +
    " FROM segments WHERE source = 'google-timeline'").all();
}

export function importFiles(db, paths, log = console.log, errLog = console.error) {
  // import every path; returns the number of files that failed.
  let failures = 0;
  const stored = storedGoogleSegments(db);
  for (const p of paths) {
    let batches;
    try {
      const cap = p.toLowerCase().endsWith(".zip")
        ? MAX_ZIP_BYTES : MAX_IMPORT_BYTES;
      const size = fs.statSync(p).size;
      if (size > cap)
        throw new Error(`file too large: ${size} bytes (cap ${cap})`);
      const data = fs.readFileSync(p);
      batches = parseImportBytes(path.basename(p), data);
    } catch (exc) {
      errLog(`error: ${p}: ${exc.message}`);
      failures += 1;
      continue;
    }
    for (const batch of batches) {
      let segments = batch.segments;
      let deduped = 0;
      if (batch.source === "google-timeline") {
        // overlapping monthly/device exports of the same trip or
        // visit must not duplicate even when one copy carries a
        // place label or distance the other lacks.
        [segments, deduped] = filterExistingSegments(segments, stored);
      }
      const result = importBatch(
        db, batch.source, batch.filename, batch.content,
        { samples: batch.samples, segments });
      if (!result.duplicate) stored.push(...segments);
      result.deduped = deduped;
      if (batch.skipped && Object.keys(batch.skipped).length)
        result.skipped_segments = batch.skipped;
      if (batch.skipped_members && batch.skipped_members.length)
        result.skipped_members = batch.skipped_members;
      const label = batch.member === null ? p : `${p}!${batch.member}`;
      log(label, pyJson(result));
    }
  }
  return failures;
}

const USAGE = `usage: wanderlust [--db DB] {import,seed-demo,export,rebuild,counts} ...`;

export function main(argv = process.argv.slice(2)) {
  let dbPath = process.env.WANDERLUST_DB || "wanderlust.db";
  const args = [...argv];
  while (args.length && args[0] === "--db") {
    args.shift();
    dbPath = args.shift();
  }
  const command = args.shift();
  if (!command) {
    console.error(USAGE);
    return 2;
  }
  const db = openDb(dbPath);
  if (command === "import") {
    if (!args.length) {
      console.error("usage: wanderlust import files...");
      return 2;
    }
    const failures = importFiles(db, args);
    console.log("rebuild", pyJson(rebuildLegs(db)));
    return failures ? 1 : 0;
  } else if (command === "seed-demo") {
    console.log(pyJson(seedDemo(db)));
  } else if (command === "export") {
    const shape = { json: exportJson, fhir: exportFhir,
                    healthkit: exportHealthkit }[args[0]];
    if (!shape) {
      console.error("usage: wanderlust export {json,fhir,healthkit}");
      return 2;
    }
    console.log(pyJsonIndent(shape(db), 1));
  } else if (command === "rebuild") {
    console.log(pyJson(rebuildLegs(db)));
  } else if (command === "counts") {
    console.log(pyJson(counts(db)));
  } else {
    console.error(USAGE);
    return 2;
  }
  return 0;
}

if (import.meta.main) process.exit(main());
