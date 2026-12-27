"""command line: import files, seed the synthetic demo, export, rebuild.

  python3 -m wanderlust.cli --db wanderlust.db import export.xml timeline.json
  python3 -m wanderlust.cli --db wanderlust.db import takeout-20261226.zip
  python3 -m wanderlust.cli --db wanderlust.db seed-demo
  python3 -m wanderlust.cli --db wanderlust.db export fhir > bundle.json
  python3 -m wanderlust.cli --db wanderlust.db rebuild

import accepts .zip archives (google takeout / device timeline bundles)
alongside plain files; each timeline member of a zip imports as its own
batch. one line per batch on stdout: "<path>[!<member>] {json}" with
duplicate/inserted/skipped/deduped counts, then a final "rebuild {json}"
line. a file that fails prints "error: <path>: <reason>" to stderr, the
remaining files still import, and the exit code is 1.
"""

import argparse
import json
import os
import sys

from .db import counts, import_batch, open_db
from .demo import seed_demo
from .export import export_fhir, export_healthkit, export_json
from .importers import (
    MAX_IMPORT_BYTES,
    MAX_ZIP_BYTES,
    filter_existing_segments,
    parse_import_bytes,
)
from .legs import rebuild_legs


def _stored_google_segments(db):
    rows = db.execute(
        "SELECT kind, mode, start_ts, end_ts, distance_m, place_label"
        " FROM segments WHERE source = 'google-timeline'"
    ).fetchall()
    return [dict(row) for row in rows]


def _import_files(db, paths):
    """import every path; returns the number of files that failed."""
    failures = 0
    stored = _stored_google_segments(db)
    for path in paths:
        try:
            cap = MAX_ZIP_BYTES if path.lower().endswith(".zip") else MAX_IMPORT_BYTES
            size = os.path.getsize(path)
            if size > cap:
                raise ValueError(f"file too large: {size} bytes (cap {cap})")
            with open(path, "rb") as fh:
                data = fh.read()
            batches = parse_import_bytes(os.path.basename(path), data)
        except (OSError, ValueError) as exc:
            print(f"error: {path}: {exc}", file=sys.stderr)
            failures += 1
            continue
        for batch in batches:
            segments = batch["segments"]
            deduped = 0
            if batch["source"] == "google-timeline":
                # overlapping monthly/device exports of the same trip or
                # visit must not duplicate even when one copy carries a
                # place label or distance the other lacks.
                segments, deduped = filter_existing_segments(segments, stored)
            result = import_batch(
                db, batch["source"], batch["filename"], batch["content"],
                samples=batch["samples"], segments=segments,
            )
            if not result["duplicate"]:
                stored.extend(segments)
            result["deduped"] = deduped
            if batch.get("skipped"):
                result["skipped_segments"] = batch["skipped"]
            if batch.get("skipped_members"):
                result["skipped_members"] = batch["skipped_members"]
            label = path if batch["member"] is None else f"{path}!{batch['member']}"
            print(label, json.dumps(result))
    return failures


def main(argv=None):
    parser = argparse.ArgumentParser(prog="wanderlust")
    parser.add_argument("--db", default=os.environ.get("WANDERLUST_DB", "wanderlust.db"))
    sub = parser.add_subparsers(dest="command", required=True)
    imp = sub.add_parser("import", help="import health/timeline files or takeout zips")
    imp.add_argument("files", nargs="+")
    sub.add_parser("seed-demo", help="seed deterministic synthetic demo data")
    exp = sub.add_parser("export", help="export everything")
    exp.add_argument("shape", choices=["json", "fhir", "healthkit"])
    sub.add_parser("rebuild", help="rebuild legs/journeys from raw records")
    sub.add_parser("counts", help="record counts")
    args = parser.parse_args(argv)

    db = open_db(args.db)
    if args.command == "import":
        failures = _import_files(db, args.files)
        print("rebuild", json.dumps(rebuild_legs(db)))
        return 1 if failures else 0
    elif args.command == "seed-demo":
        print(json.dumps(seed_demo(db)))
    elif args.command == "export":
        shape = {"json": export_json, "fhir": export_fhir,
                 "healthkit": export_healthkit}[args.shape]
        json.dump(shape(db), sys.stdout, indent=1)
        print()
    elif args.command == "rebuild":
        print(json.dumps(rebuild_legs(db)))
    elif args.command == "counts":
        print(json.dumps(counts(db)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
