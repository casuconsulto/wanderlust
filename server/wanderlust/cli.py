"""command line: import files, seed the synthetic demo, export, rebuild.

  python3 -m wanderlust.cli --db wanderlust.db import export.xml timeline.json
  python3 -m wanderlust.cli --db wanderlust.db seed-demo
  python3 -m wanderlust.cli --db wanderlust.db export fhir > bundle.json
  python3 -m wanderlust.cli --db wanderlust.db rebuild
"""

import argparse
import json
import os
import sys

from .db import counts, import_batch, open_db
from .demo import seed_demo
from .export import export_fhir, export_healthkit, export_json
from .importers import parse_import
from .legs import rebuild_legs


def main(argv=None):
    parser = argparse.ArgumentParser(prog="wanderlust")
    parser.add_argument("--db", default=os.environ.get("WANDERLUST_DB", "wanderlust.db"))
    sub = parser.add_subparsers(dest="command", required=True)
    imp = sub.add_parser("import", help="import health/timeline files")
    imp.add_argument("files", nargs="+")
    sub.add_parser("seed-demo", help="seed deterministic synthetic demo data")
    exp = sub.add_parser("export", help="export everything")
    exp.add_argument("shape", choices=["json", "fhir", "healthkit"])
    sub.add_parser("rebuild", help="rebuild legs/journeys from raw records")
    sub.add_parser("counts", help="record counts")
    args = parser.parse_args(argv)

    db = open_db(args.db)
    if args.command == "import":
        for path in args.files:
            with open(path, encoding="utf-8", errors="replace") as fh:
                text = fh.read()
            parsed = parse_import(os.path.basename(path), text)
            result = import_batch(
                db, parsed["source"], os.path.basename(path), text,
                samples=parsed["samples"], segments=parsed["segments"],
            )
            print(path, json.dumps(result))
        print("rebuild", json.dumps(rebuild_legs(db)))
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
