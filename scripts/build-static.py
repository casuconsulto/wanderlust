#!/usr/bin/env python3
"""static fallback: same renderer, same data shape, standalone snapshot.

renders the four panes from the synthetic demo store into static/ with a
build stamp, plus style/app/assets copies. verified locally, not
deployed: if the service is down, this snapshot is what the surface
looked like, honestly stamped.
"""

import os
import shutil
import sys
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from wanderlust.db import open_db
from wanderlust.demo import seed_demo
from wanderlust.queries import days, journeys, patterns
from wanderlust.render import render_days, render_import, render_patterns, render_trips


def main():
    out = os.path.join(ROOT, "static")
    os.makedirs(os.path.join(out, "assets"), exist_ok=True)
    db = open_db(":memory:")
    seed_demo(db)
    stamp = (
        "static snapshot of the synthetic demo, built "
        + datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M utc")
        + " · live service renders the same panes from the same store shape"
    )
    pages = {
        "index.html": render_days(days(db), True, stamp),
        "trips.html": render_trips(journeys(db), True, stamp),
        "patterns.html": render_patterns(patterns(db), True, stamp),
        "import.html": render_import(True, stamp),
    }
    for name, body in pages.items():
        with open(os.path.join(out, name), "w", encoding="utf-8") as fh:
            fh.write(body)
    # committed rendered-home snapshot for the embed gate; a repo test pins
    # its head metadata against a fresh render so it cannot go stale silently
    preview_dist = os.path.join(ROOT, "preview-dist")
    os.makedirs(preview_dist, exist_ok=True)
    with open(os.path.join(preview_dist, "index.html"), "w", encoding="utf-8") as fh:
        fh.write(pages["index.html"])
    for rel in ("public/style.css", "public/themes.css", "public/material.css", "public/app.js"):
        shutil.copy(os.path.join(ROOT, rel), os.path.join(out, os.path.basename(rel)))
    for name in os.listdir(os.path.join(ROOT, "assets")):
        if name.endswith((".png", ".svg", ".webmanifest")):
            shutil.copy(os.path.join(ROOT, "assets", name), os.path.join(out, "assets", name))
    print("static fallback written to", out)


if __name__ == "__main__":
    main()
